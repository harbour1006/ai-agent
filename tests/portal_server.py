"""Disposable local backend for Playwright. Never connect to the configured business DB."""

import asyncio
import os
import secrets
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

import httpx
import uvicorn
import yaml
from alembic import command
from alembic.config import Config

from app.config import Settings
from app.core.payments import MockChannel
from app.db.session import create_engine, create_session_factory
from app.main import create_app
from scripts.gwctl import main_async
from tests.fake_upstream.app import FakeUpstreamState, create_fake_upstream
from tests.servers import ServerThread

ALTERNATE = os.environ.get("PORTAL_ALT_PORTS") == "1"
PORT = 18089 if ALTERNATE else 18088
BASE = f"http://127.0.0.1:{PORT}"


async def redeliver(db: Path, order: UUID) -> None:
    # Test driver only: recreate the platform's success message without exposing a
    # payment control endpoint, signing material, or raw notification in the UI.
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{db}",
        mock_payment_enabled=True,
        mock_payment_secret=os.environ["E2E_MOCK_SECRET"],
        mock_merchant_id="portal-test",
        mock_base_url=BASE,
        model_config_source="yaml",
        models=[],
    )
    channel = MockChannel(settings)
    engine = create_engine(settings.database_url.get_secret_value())
    try:
        async with create_session_factory(engine)() as session:
            tx = await channel.query(session, order)
            if tx.status != "paid":
                raise RuntimeError("expected simulated payment")
            raw, signature = channel.notification(tx)
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.post(
                BASE + "/payments/mock/notify",
                content=raw,
                headers={"X-Mock-Signature": signature, "Content-Type": "application/json"},
            )
            response.raise_for_status()
    finally:
        await engine.dispose()


def portal_upstream():
    fake = create_fake_upstream(FakeUpstreamState(slow_seconds=45))

    async def dispatch(scope, receive, send):
        # The exact 3-yuan hold test uses a 120-byte ASCII request. Route only that
        # request to the existing cancellable fake; no gateway settings change.
        if scope["type"] == "http" and dict(scope["headers"]).get(b"content-length") == b"120":
            scope = {**scope, "path": "/slow_response/v1/chat/completions"}
        await fake(scope, receive, send)

    return dispatch


if __name__ == "__main__":
    db = Path(os.environ["PORTAL_TEST_DIR"]) / "gateway_test.sqlite3"
    if len(sys.argv) == 3 and sys.argv[1] == "redeliver":
        if not db.is_file() or db.is_symlink():
            raise RuntimeError("missing test database")
        asyncio.run(redeliver(db, UUID(sys.argv[2])))
        sys.exit(0)
    with TemporaryDirectory() as folder:
        db.touch(exist_ok=False, mode=0o600)
        url = f"sqlite+aiosqlite:///{db}"
        config = Config("alembic.ini")
        config.attributes["configure_logging"] = False
        config.set_main_option("sqlalchemy.url", url)
        command.upgrade(config, "head")
        with patch("getpass.getpass", return_value=os.environ.pop("E2E_PASS")):
            for args in (
                "user bootstrap-admin --username admin --email admin@example.org",
                "customer create --name 演示企业",
            ):
                if asyncio.run(main_async(args.split() + ["--operator", "e2e"], url)):
                    raise RuntimeError("seed failed")
        upstream = ServerThread(portal_upstream()).start()
        fake = f"{upstream.url}/ok/v1/chat/completions"
        models = [
            dict(
                id=name,
                upstream_url=fake,
                upstream_model="deepseek-v4.1-flash",
                price_input="2",
                price_cached="0.04",
                price_output="8",
                cost_input="2",
                cost_cached="0.04",
                cost_output="8",
            )
            for name in ("deepseek-v4.1-flash", "demo-local")
        ]
        source = Path(folder) / "models.yaml"
        source.write_text(yaml.safe_dump({"models": models}))
        os.environ.update(
            APP_ENV="test",
            MODEL_CONFIG_SOURCE="database",
            MODEL_FAKE_URL=fake,
            MOCK_PAYMENT_ENABLED="true",
            MOCK_PAYMENT_SECRET=os.environ["E2E_MOCK_SECRET"],
            MOCK_MERCHANT_ID="portal-test",
            MOCK_BASE_URL=BASE,
            UPSTREAM_API_KEY=secrets.token_hex(),
            UPSTREAM_API_KEYS="{}",
            ALERT_WEBHOOK_URL="",
        )
        try:
            args = ["models", "import", "--file", str(source), "--apply", "--operator", "e2e"]
            if asyncio.run(main_async([*args, "--reason", "演示初始化"], url)):
                raise RuntimeError("catalog import failed")
            settings = Settings(
                _env_file=None,
                database_url=url,
                web_origin=f"http://127.0.0.1:{15174 if ALTERNATE else 15173}",
                settlement_journal_path=Path(folder) / "journal",
            )
            uvicorn.run(
                create_app(settings),
                host="127.0.0.1",
                port=PORT,
                proxy_headers=False,
                access_log=False,
            )
        finally:
            upstream.stop()
            db.unlink(missing_ok=True)
