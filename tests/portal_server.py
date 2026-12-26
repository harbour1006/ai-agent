"""Disposable local backend for Playwright. Never connect to the configured business DB."""

import asyncio
import json
import os
import secrets
import signal
import sys
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import uvicorn
import yaml
from alembic import command
from alembic.config import Config
from sqlalchemy import select

from app.config import Settings
from app.core.passwords import hash_password
from app.core.payments import MockChannel
from app.core.ratelimit import SlidingWindowRateLimiter
from app.db.models import (
    KEY_ACTIVE,
    LEDGER_CHARGE,
    LEDGER_CREDIT,
    ApiKey,
    AuditEvent,
    Customer,
    CustomerBalance,
    LedgerEntry,
    Tenant,
    UsageRecord,
    User,
)
from app.db.session import create_engine, create_session_factory
from app.main import create_app
from scripts.gwctl import main_async
from tests.fake_upstream.app import FakeUpstreamState, create_fake_upstream
from tests.mt_seed import SELF, seed_portal
from tests.servers import ServerThread

ALTERNATE = os.environ.get("PORTAL_ALT_PORTS") == "1"
PORT = 18089 if ALTERNATE else 18088
BASE = f"http://127.0.0.1:{PORT}"


async def seed_demo(database_url: str) -> None:
    """Insert a small deterministic day of usage/ledger data for the 8E screenshots and E2E."""
    fixture_path = Path(__file__).parent / "fixtures/upstream_detail/detail_2026-12-17.json"
    details = json.loads(fixture_path.read_text(encoding="utf-8"))["body"]["data"]
    beijing = ZoneInfo("Asia/Shanghai")
    started = datetime(2026, 12, 17, 14, 18, 26, tzinfo=beijing).astimezone(UTC)
    opening = datetime(2026, 12, 16, 16, 0, tzinfo=UTC)
    engine = create_engine(database_url)
    sessions = create_session_factory(engine)
    try:
        async with sessions.begin() as session:
            customer = await session.scalar(
                select(Customer)
                .where(Customer.name == "演示企业")
                .order_by(Customer.created_at)
                .limit(1)
            )
            if customer is None:
                raise RuntimeError("demo customer missing")
            existing = await session.scalar(
                select(UsageRecord.id).where(UsageRecord.request_id == "req_demo_a")
            )
            if existing is not None:
                return
            key = ApiKey(
                tenant_id=customer.tenant_id,
                customer_id=customer.id,
                name="演示 Key",
                key_prefix="demo",
                key_last4="demo",
                key_hash=secrets.token_hex(32),
                status=KEY_ACTIVE,
                allowed_models=[],
                rpm_limit=60,
                concurrency_limit=5,
                created_at=opening,
            )
            session.add(key)
            await session.flush()
            account = await session.get(CustomerBalance, customer.id)
            if account is None:
                raise RuntimeError("demo balance missing")
            account.balance_micro = 9_999_396
            account.reserved_micro = 0
            account.updated_at = opening
            credit_id = uuid4()
            session.add_all(
                [
                    LedgerEntry(
                        id=credit_id,
                        customer_id=customer.id,
                        entry_type=LEDGER_CREDIT,
                        amount_micro=10_000_000,
                        balance_after_micro=10_000_000,
                        reason="演示初始化",
                        operator="e2e",
                        created_at=opening,
                    ),
                    LedgerEntry(
                        customer_id=customer.id,
                        entry_type=LEDGER_CHARGE,
                        amount_micro=-302,
                        balance_after_micro=9_999_698,
                        request_id="req_demo_a",
                        created_at=started,
                    ),
                    LedgerEntry(
                        customer_id=customer.id,
                        entry_type=LEDGER_CHARGE,
                        amount_micro=-302,
                        balance_after_micro=9_999_396,
                        request_id="req_demo_b",
                        created_at=started + timedelta(seconds=1),
                    ),
                ]
            )
            common = dict(
                customer_id=customer.id,
                key_id=key.id,
                model="deepseek-v4.1-flash",
                sent_model="deepseek-v4.1-flash",
                stream=False,
                price_input=Decimal("2"),
                price_cached=Decimal("0.04"),
                price_output=Decimal("8"),
                cost_input=Decimal("2"),
                cost_cached=Decimal("0.04"),
                cost_output=Decimal("8"),
                channel_id="default",
                config_revision=1,
            )
            rows = []
            for index, detail in enumerate(details):
                request_id = f"req_demo_{'ab'[index]}"
                rows.append(
                    UsageRecord(
                        id=uuid4(),
                        request_id=request_id,
                        upstream_request_id=detail["requestId"],
                        upstream_model_reported=detail["inferenceName"],
                        started_at=started,
                        finished_at=started + timedelta(seconds=index + 1),
                        outcome="completed",
                        prompt_tokens=detail["promptTokens"],
                        cached_tokens=detail["implicitlyCacheTokens"]
                        + detail["explicitCacheTokens"],
                        completion_tokens=detail["completionTokens"],
                        reasoning_tokens=detail["thinkTokens"],
                        usage_source="upstream",
                        amount=Decimal("0.00030200"),
                        cost_amount=Decimal("0.00030200"),
                        needs_reconcile=False,
                        **common,
                    )
                )
            rows.append(
                UsageRecord(
                    id=uuid4(),
                    request_id="req_demo_c",
                    upstream_request_id=None,
                    upstream_model_reported=None,
                    started_at=started + timedelta(minutes=2),
                    finished_at=started + timedelta(minutes=2, seconds=2),
                    outcome="upstream_timeout",
                    prompt_tokens=0,
                    cached_tokens=0,
                    completion_tokens=0,
                    reasoning_tokens=None,
                    usage_source="none",
                    amount=Decimal("0"),
                    cost_amount=Decimal("0"),
                    needs_reconcile=True,
                    **common,
                )
            )
            session.add_all(rows)
            session.add(
                AuditEvent(
                    identity_scope=str(SELF),
                    operator="e2e",
                    action="balance.credit",
                    object_type="ledger_entry",
                    object_id=str(credit_id),
                    details={"amount_micro": 10_000_000, "source": "cli"},
                )
            )
    finally:
        await engine.dispose()


async def seed_exercises(url: str, password: str) -> None:
    """Dedicated synthetic first admins, no enterprises or live model configuration."""
    engine = create_engine(url)
    grants = {}
    try:
        async with create_session_factory(engine).begin() as db:
            for code, title in (("exercise-a", "甲方演练"), ("exercise-b", "乙方演练")):
                tenant, actor = uuid4(), uuid4()
                grants[str(tenant)] = [code + "-model"]
                db.add(
                    Tenant(
                        id=tenant,
                        code=code,
                        name=title,
                        status="active",
                        onboarded=True,
                        first_admin_id=actor,
                    )
                )
                await db.flush()
                db.add(
                    User(
                        id=actor,
                        tenant_id=tenant,
                        role="super_admin",
                        username=code,
                        username_normalized=code,
                        email=code + "@example.org",
                        email_normalized=code + "@example.org",
                        display_name=title,
                        password_hash=await hash_password(password),
                        status="active",
                    )
                )
        os.environ["MT_B_TENANTS"] = json.dumps(grants)
    finally:
        await engine.dispose()


async def seed_cd(url, password, folder):
    from app.core.catalog import FLASH
    from app.core.procurement import Registration, register
    from app.db.repo import Management
    from tests.exercise import Exercise

    await seed_exercises(url, password)
    engine = create_engine(url)
    credentials = []
    allowed = {}
    try:
        async with create_session_factory(engine).begin() as db:
            for t in await db.scalars(select(Tenant)):
                g = Registration(
                    tenant_id=t.id,
                    subject=uuid4(),
                    alias="local",
                    ceiling=10,
                    slots=[uuid4(), uuid4()],
                    model=FLASH,
                    purpose="inference",
                    endpoint="local-fake",
                )
                await register(db, g, "fixture")
                if t.self_operated:
                    continue
                for i, slot in enumerate(g.slots, 1):
                    credentials.append(
                        dict(
                            tenant=str(t.id),
                            subject=str(g.subject),
                            slot=str(slot),
                            version=i,
                            purpose="inference",
                            secret=secrets.token_hex(32),
                        )
                    )
                for name in ["甲方一企", "甲方二企"] if t.code == "exercise-a" else ["乙方一企"]:
                    customer = await Management(db, "fixture", owner=t.id).create_customer(name)
                    allowed[customer.id] = t.id
    finally:
        await engine.dispose()
    os.environ.pop("MT_B_TENANTS", None)
    os.environ.update(
        MT_C_EXERCISE="1", MT_C_INFERENCE=json.dumps(credentials), MOCK_PAYMENT_ENABLED="false"
    )
    return Exercise(allowed, folder, uuid4())


async def seed_ef(url, password, folder):
    from pydantic import SecretStr

    from app.core.operating import Operating
    from app.db.models import Merchant, OperatingScope, PurchasePermit

    await seed_cd(url, password, folder)
    signers = {}
    engine = create_engine(url)
    try:
        async with create_session_factory(engine).begin() as db:
            scopes = dict(
                (await db.execute(select(PurchasePermit.tenant_id, PurchasePermit.subject))).all()
            )
            for tid, subject in scopes.items():
                db.add(OperatingScope(tenant_id=tid, subject=subject))
                await db.flush()
                identity = uuid4().hex
                db.add(Merchant(tenant_id=tid, identity=identity, version=1))
                signers[tid, identity, 1] = SecretStr(secrets.token_hex(32))
    finally:
        await engine.dispose()
    os.environ["MOCK_PAYMENT_ENABLED"] = "true"
    return Operating(scopes, signers)


def enable_manual_grants(root: Path) -> None:
    """Opt-in Linux demo only. The local operator owns both the directory and process."""
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise RuntimeError("expected a private temporary directory")

    def reload_grants(*_):
        grants = root / "enterprise.json"
        try:
            if grants.is_symlink() or not grants.is_file() or grants.stat().st_size > 16384:
                raise ValueError
            raw = grants.read_text(encoding="utf-8")
            if not isinstance(json.loads(raw), dict):
                raise ValueError
            os.environ["MT_B_TENANTS"] = raw
        except (OSError, ValueError, RecursionError):
            os.environ.pop("MT_B_TENANTS", None)

    signal.signal(signal.SIGHUP, reload_grants)
    print(f"Manual exercise grants: SIGHUP PID {os.getpid()}", flush=True)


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
    if os.environ.get("PORTAL_EXERCISE") == "ef" and os.environ.get("PORTAL_8H") == "1":
        from fastapi import FastAPI

        from tests.fake_upstream.stage8h import export_sample

        sample = FastAPI()
        sample.post("/ok/v1/chat/completions")(export_sample)
        return sample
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
        os.environ["MT_ISOLATED_TENANT_ID"] = str(SELF)
        os.environ.pop("MT_B_TENANTS", None)
        os.environ.pop("MT_C_EXERCISE", None)
        os.environ.pop("MT_C_INFERENCE", None)
        password = os.environ.pop("E2E_PASS")
        asyncio.run(seed_portal(url, password))
        with patch("getpass.getpass", return_value=password):
            for args in (
                "user bootstrap-platform --username platform --email platform@example.org",
                "--tenant test-self customer create --name 演示企业",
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
            CONSOLE_API_BASE_URL=f"{BASE}/v1",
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
            args = [
                "--tenant",
                "test-self",
                "models",
                "import",
                "--file",
                str(source),
                "--apply",
                "--operator",
                "e2e",
            ]
            if asyncio.run(main_async([*args, "--reason", "演示初始化"], url)):
                raise RuntimeError("catalog import failed")
            asyncio.run(seed_demo(url))
            exercise = None
            ef = os.environ.get("PORTAL_EXERCISE") == "ef"
            if ef:
                exercise = asyncio.run(seed_ef(url, password, folder))
            elif os.environ.get("PORTAL_EXERCISE") == "cd":
                exercise = asyncio.run(seed_cd(url, password, folder))
            elif os.environ.get("PORTAL_EXERCISE") == "seed":
                asyncio.run(seed_exercises(url, password))
            elif os.environ.get("PORTAL_EXERCISE") == "manual":
                enable_manual_grants(db.parent)
            settings = Settings(
                _env_file=None,
                database_url=url,
                web_origin=f"http://127.0.0.1:{15174 if ALTERNATE else 15173}",
                settlement_journal_path=Path(folder) / ("ef-settlement.jsonl" if ef else "journal"),
            )

            # Advance only the in-memory admission window, never payments or session time.
            def admission_clock() -> float:
                return time.monotonic() + (61 if db.with_suffix(".advance").exists() else 0)

            uvicorn.run(
                create_app(
                    settings,
                    rate_limiter=SlidingWindowRateLimiter(clock=admission_clock),
                    exercise=exercise,
                ),
                host="127.0.0.1",
                port=PORT,
                proxy_headers=False,
                access_log=False,
            )
        finally:
            upstream.stop()
            db.unlink(missing_ok=True)
