"""Disposable local backend for Playwright. Never connect to the configured business DB."""

import asyncio
import os
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import uvicorn
from alembic import command
from alembic.config import Config

from app.config import ModelConfig, Settings
from app.main import create_app
from scripts.gwctl import main_async
from tests.fake_upstream.app import FakeUpstreamState, create_fake_upstream
from tests.servers import ServerThread

if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        db = Path(os.environ["PORTAL_TEST_DIR"]) / "portal.sqlite3"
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
        upstream = ServerThread(create_fake_upstream(FakeUpstreamState())).start()
        settings = Settings(
            _env_file=None,
            database_url=url,
            web_origin="http://127.0.0.1:15173",
            settlement_journal_path=Path(folder) / "journal",
            mock_payment_enabled=False,
            upstream_api_key=secrets.token_hex(),
            upstream_api_keys={},
            models=[
                ModelConfig(
                    id=name,
                    upstream_url=f"{upstream.url}/ok/v1/chat/completions",
                    price_input="2",
                    price_cached="0.04",
                    price_output="8",
                    cost_input="2",
                    cost_cached="0.04",
                    cost_output="8",
                )
                for name in ("deepseek-v4.1-flash", "demo-local")
            ],
            alert_webhook_url=None,
        )
        try:
            uvicorn.run(create_app(settings), host="127.0.0.1", port=18088, access_log=False)
        finally:
            upstream.stop()
            db.unlink(missing_ok=True)
