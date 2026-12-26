import asyncio
import concurrent.futures
import json
import logging
import os
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import ModelConfig, Settings
from app.core.logging import JsonFormatter
from app.db.models import Base, LedgerEntry, UsageRecord
from app.db.repo import BalanceRepository, BalanceView, Repository
from app.db.session import create_engine, create_session_factory
from app.main import create_app
from tests.fake_upstream.app import SCENARIOS, FakeUpstreamState, create_fake_upstream
from tests.mt_seed import SELF, self_tenant
from tests.servers import ServerThread, unused_port

# Tests talk to servers on 127.0.0.1. Never route that through a developer's HTTP proxy: httpx
# does not understand NO_PROXY globs such as "127.*". Proxies stay in place for other hosts
# (live tests may need them to reach the real upstream).
for _var in ("NO_PROXY", "no_proxy"):
    os.environ[_var] = ",".join(filter(None, ["127.0.0.1,localhost", os.environ.get(_var)]))

# A prompt that must never show up in logs.
PROMPT_TEXT = "请记住这句提示词：蓝色海豚-7429"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get("RUN_LIVE_TESTS") == "1":
        return
    skip_live = pytest.mark.skip(reason="live upstream test; set RUN_LIVE_TESTS=1 to run")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


def chat_body(model: str = "deepseek-v4.1-flash", stream: bool = False, **extra: Any) -> dict:
    return {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT_TEXT}],
        "stream": stream,
        **extra,
    }


@dataclass
class FakeUpstream:
    url: str
    state: FakeUpstreamState

    def wait_before_read(self, event: str, info: dict) -> None:
        """HTTPX trace: start the read timeout only once the fake has received the POST."""
        if event == "http11.receive_response_headers.started":
            assert self.state.started.wait(5), "request did not reach the slow upstream"


@pytest.fixture(scope="session")
def fake_upstream() -> Iterator[FakeUpstream]:
    state = FakeUpstreamState()
    server = ServerThread(create_fake_upstream(state)).start()
    yield FakeUpstream(server.url, state)
    server.stop()


@pytest.fixture(autouse=True)
def _reset_fake_upstream(fake_upstream: FakeUpstream) -> None:
    fake_upstream.state.reset()


# --- Database -------------------------------------------------------------------------------
# TEST_DATABASE_URL selects a real PostgreSQL (e.g. the docker-compose one); the database named in
# the URL is dropped and recreated. Without it, a temporary SQLite file is used (see DECISIONS).

ROOT = Path(__file__).resolve().parents[1]

# Children first, so DELETE works on SQLite without cascades.
ALL_TABLES = (
    "run_scopes",
    "snapshot_scopes",
    "order_scopes",
    "request_dispatches",
    "request_scopes",
    "operating_keys",
    "funds_grants",
    "mock_merchants",
    "operating_scopes",
    "exercise_keys",
    "exercise_grants",
    "tenant_prices",
    "tenant_models",
    "tenant_directories",
    "purchase_bindings",
    "credential_refs",
    "purchase_permits",
    "customer_policies",
    "gateway_models",
    "model_price_versions",
    "model_gate_groups",
    "model_channels",
    "admin_idempotency_records",
    "user_invitations",
    "user_sessions",
    "users",
    "reconciliation_findings",
    "reconciliation_runs",
    "audit_events",
    "upstream_balance_snapshots",
    "balance_holds",
    "ledger_entries",
    "payment_callbacks",
    "mock_payment_transactions",
    "topup_orders",
    "customer_balances",
    "usage_records",
    "api_keys",
    "customers",
    "tenants",
)
# 1,000 yuan: enough that holds never refuse ordinary test requests.
DEFAULT_TEST_BALANCE_MICRO = 1_000 * 1_000_000


def _migrate(url: str) -> None:
    config = AlembicConfig(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    config.attributes["configure_logging"] = False
    command.upgrade(config, "head")


async def _recreate_postgres_database(url: str) -> None:
    target = make_url(url)
    import re

    if (
        not re.fullmatch("[a-z0-9_]+_test", target.database or "")
        or target.host != "127.0.0.1"
        or target.query
    ):
        raise ValueError("expected dedicated local *_test database")
    admin = create_async_engine(
        target.set(database="postgres"), isolation_level="AUTOCOMMIT", pool_pre_ping=True
    )
    async with admin.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{target.database}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{target.database}"'))
    await admin.dispose()


@pytest.fixture(scope="session")
def database_url(tmp_path_factory: pytest.TempPathFactory) -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        asyncio.run(_recreate_postgres_database(url))
    else:
        url = f"sqlite+aiosqlite:///{tmp_path_factory.mktemp('db') / 'gateway_test.sqlite3'}"
    _migrate(url)
    return url


def run_db[T](url: str, fn: Callable[[Repository], Awaitable[T]]) -> T:
    """Run ``fn(repo)`` on a short-lived engine (tests are sync; the gateway has its own)."""

    async def main() -> T:
        engine = create_engine(url)
        try:
            return await fn(Repository(create_session_factory(engine)))
        finally:
            await engine.dispose()

    # A fresh thread: works from sync tests and from inside a running (async test) loop.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, main()).result()


@dataclass(frozen=True)
class IssuedKey:
    plaintext: str
    key_id: uuid.UUID
    customer_id: uuid.UUID


class Db:
    def __init__(self, url: str) -> None:
        self.url = url

    def run[T](self, fn: Callable[[Repository], Awaitable[T]]) -> T:
        return run_db(self.url, fn)

    def create_customer(
        self, name: str = "test-customer", balance_micro: int = DEFAULT_TEST_BALANCE_MICRO
    ) -> uuid.UUID:
        """A customer with ``balance_micro`` credited (so ordinary tests are never refused)."""
        customer_id = self.run(lambda repo: repo.create_customer(name)).id
        if balance_micro:
            self.credit(customer_id, balance_micro)
        return customer_id

    def credit(self, customer_id: uuid.UUID, micro: int, reason: str = "test credit") -> None:
        self.balances(lambda b: b.adjust(customer_id, micro, reason, "pytest"))

    def balances[T](self, fn: Callable[[BalanceRepository], Awaitable[T]]) -> T:
        return self.run(lambda repo: fn(BalanceRepository(repo._sessions)))

    def balance(self, customer_id: uuid.UUID) -> BalanceView:
        return self.balances(lambda b: b.balance(customer_id))

    def ledger(self, customer_id: uuid.UUID) -> list[LedgerEntry]:
        return list(self.balances(lambda b: b.ledger(customer_id)))

    def verify(self) -> list:
        return self.balances(lambda b: b.verify())

    def legacy_key(self) -> IssuedKey:
        """Seed pre-0009 schemas without querying the future policy table."""
        from sqlalchemy import insert

        from app.core.keys import generate_key
        from app.db.models import ApiKey, Customer, CustomerBalance, utcnow

        cid = uuid.uuid4()

        async def seed(repo):
            async with repo._sessions.begin() as session:
                await session.execute(insert(Customer.__table__).values(id=cid, name="legacy"))
                session.add(
                    CustomerBalance(
                        customer_id=cid,
                        balance_micro=DEFAULT_TEST_BALANCE_MICRO,
                        reserved_micro=0,
                        updated_at=utcnow(),
                    )
                )

                session.add(
                    LedgerEntry(
                        customer_id=cid,
                        amount_micro=DEFAULT_TEST_BALANCE_MICRO,
                        balance_after_micro=DEFAULT_TEST_BALANCE_MICRO,
                        entry_type="credit",
                        created_at=utcnow(),
                        reason="fixture",
                        operator="pytest",
                    )
                )

        self.run(seed)
        k = generate_key()

        async def add(repo):
            async with repo._sessions.begin() as session:
                kid = uuid.uuid4()
                await session.execute(
                    insert(ApiKey.__table__).values(
                        id=kid,
                        customer_id=cid,
                        name="legacy",
                        key_hash=k.key_hash,
                        key_prefix=k.prefix,
                        key_last4=k.last4,
                        allowed_models=["*"],
                        rpm_limit=10000,
                        concurrency_limit=1000,
                    )
                )
                return IssuedKey(k.plaintext, kid, cid)

        return self.run(add)

    def issue_key(
        self,
        customer_id: uuid.UUID | None = None,
        models: list[str] | None = None,
        rpm: int = 10_000,
        concurrency: int = 1_000,
    ) -> IssuedKey:
        customer_id = customer_id or self.create_customer()
        key, plaintext = self.run(
            lambda repo: repo.issue_key(
                customer_id, "test-key", ["*"] if models is None else models, rpm, concurrency
            )
        )
        return IssuedKey(plaintext, key.id, customer_id)

    def revoke(self, key_id: uuid.UUID) -> None:
        self.run(lambda repo: repo.revoke_key(key_id))

    def records(self) -> list[UsageRecord]:
        return list(self.run(lambda repo: repo.usage_records()))

    def wait_records(self, count: int, timeout: float = 5.0) -> list[UsageRecord]:
        """Records are written when a request ends, which can be after the client's response."""
        deadline = time.monotonic() + timeout
        while True:
            records = self.records()
            if len(records) >= count or time.monotonic() > deadline:
                return records
            time.sleep(0.02)

    def dump_text(self) -> str:
        """Every row of every table as text (to prove plaintext keys are never stored)."""

        async def dump(repo: Repository) -> str:
            async with repo._sessions() as session:
                rows = []
                for table in Base.metadata.sorted_tables:
                    result = await session.execute(table.select())
                    rows += [repr(tuple(r)) for r in result]
            return "\n".join(rows)

        return self.run(dump)


@pytest.fixture
def db(database_url: str, monkeypatch, request) -> Iterator[Db]:
    monkeypatch.setenv("MT_ISOLATED_TENANT_ID", str(SELF))

    async def clean(repo: Repository) -> None:
        async with repo._sessions.begin() as session:
            if session.bind.dialect.name == "postgresql":
                # The append-only trigger rejects DELETE on ledger_entries (by design).
                await session.execute(text(f"TRUNCATE {', '.join(ALL_TABLES)}"))
            else:
                for table in ALL_TABLES:
                    await session.execute(text(f"DELETE FROM {table}"))
            if not request.node.get_closest_marker("empty_scope"):
                session.add(self_tenant())

    run_db(database_url, clean)
    database = Db(database_url)
    yield database
    # Every test (gateways are already stopped): the books must balance, i.e. balance == sum of
    # the ledger and reserved == sum of the holds still held (STAGE-4 "balance verify").
    assert database.verify() == []


# --- Gateway ----------------------------------------------------------------------------------


@dataclass
class Gateway:
    url: str
    settings: Settings
    server: ServerThread
    key: IssuedKey  # default key: customer "test-customer", all models, generous limits

    @property
    def gateway_key(self) -> str:
        return self.key.plaintext

    @property
    def upstream_key(self) -> str:
        return self.settings.upstream_keys()["default"].get_secret_value()

    @property
    def proxy(self) -> Any:
        return self.server.app.state.proxy

    def client(self, api_key: str | None = None, **kwargs: Any) -> httpx.Client:
        kwargs.setdefault("timeout", 10)
        return httpx.Client(
            base_url=self.url,
            headers={"Authorization": f"Bearer {api_key or self.gateway_key}"},
            **kwargs,
        )

    def async_client(self, api_key: str | None = None, **kwargs: Any) -> httpx.AsyncClient:
        kwargs.setdefault("timeout", 30)
        return httpx.AsyncClient(
            base_url=self.url,
            headers={"Authorization": f"Bearer {api_key or self.gateway_key}"},
            **kwargs,
        )

    def gate_stats(self, model: str = "deepseek-v4.1-flash") -> Any:
        route = self.proxy.router.resolve(model)
        return self.proxy.gate.stats(route.gate_key)

    def wait_idle(self, model: str, timeout: float = 5.0) -> None:
        """Wait until no slot is held, nobody queues and no key has requests in flight."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            stats = self.gate_stats(model)
            if stats.in_use == 0 and stats.waiting == 0 and not self.proxy.key_limiter._counts:
                return
            time.sleep(0.02)
        raise AssertionError(
            f"gateway not idle: {self.gate_stats(model)}, keys={self.proxy.key_limiter._counts}"
        )


# Same as the shipped config (STAGE-3-TASKS.md prices), as strings: never float.
TEST_PRICES = {
    "price_input": "2",
    "price_cached": "0.04",
    "price_output": "8",
    "cost_input": "2",
    "cost_cached": "0.04",
    "cost_output": "8",
}


def make_models(fake_url: str) -> list[ModelConfig]:
    """One public model per fake scenario (model "fake-<scenario>"); id == upstream_model."""

    def model(model_id: str, url: str) -> ModelConfig:
        return ModelConfig(id=model_id, upstream_url=url, **TEST_PRICES)

    models = [model(f"fake-{s}", f"{fake_url}/{s}/v1/chat/completions") for s in SCENARIOS]
    models.append(model("deepseek-v4.1-flash", f"{fake_url}/ok/v1/chat/completions"))
    models.append(
        model("fake-unreachable", f"http://127.0.0.1:{unused_port()}/v1/chat/completions")
    )
    return models


def make_settings(fake_url: str, database_url: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        # Random per run: a throwaway test value, and tests assert it never leaks.
        "upstream_api_key": f"upstream-test-{secrets.token_hex(12)}",
        "database_url": database_url,
        "mock_payment_enabled": False,
        "alert_webhook_url": None,
        "models": make_models(fake_url),
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.fixture
def gateway_factory(
    fake_upstream: FakeUpstream, db: Db, tmp_path: Path
) -> Iterator[Callable[..., Gateway]]:
    servers: list[ServerThread] = []

    def factory(*, rate_limiter: Any = None, gate: Any = None, **overrides: Any) -> Gateway:
        overrides.setdefault("settlement_journal_path", tmp_path / f"{len(servers)}.jsonl")
        exercise = overrides.pop("exercise", None)
        default_key = overrides.pop("default_key", None)
        settings = make_settings(fake_upstream.url, db.url, **overrides)
        app = create_app(settings, rate_limiter=rate_limiter, gate=gate, exercise=exercise)
        server = ServerThread(app).start()
        servers.append(server)
        if settings.mock_payment_enabled:
            settings.mock_base_url = server.url
        return Gateway(server.url, settings, server, default_key or db.issue_key())

    yield factory
    for server in servers:
        server.stop()


@pytest.fixture
def gateway(gateway_factory: Callable[..., Gateway]) -> Gateway:
    return gateway_factory()


class AccessLogs:
    def __init__(self, caplog: pytest.LogCaptureFixture) -> None:
        self._caplog = caplog

    def records(self) -> list[logging.LogRecord]:
        return [r for r in self._caplog.records if r.name == "gateway.access"]

    def wait(
        self, request_id: str | None = None, timeout: float = 5.0
    ) -> tuple[logging.LogRecord, dict]:
        """Wait for the access log line of ``request_id`` (or the first one, if None).

        Streams log when they end, which can be after the client has its response.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for record in self.records():
                fields = record.fields  # type: ignore[attr-defined]
                if request_id is None or fields["request_id"] == request_id:
                    return record, fields
            time.sleep(0.02)
        raise AssertionError(f"no access log for {request_id}")

    def all_text(self) -> str:
        """Every captured log line as it would be written (JSON), from all loggers."""
        formatter = JsonFormatter()
        return "\n".join(formatter.format(r) for r in self._caplog.records)


@pytest.fixture
def access_logs(caplog: pytest.LogCaptureFixture) -> AccessLogs:
    caplog.set_level(logging.DEBUG)
    return AccessLogs(caplog)


def sse_data_lines(raw: bytes) -> list[str]:
    return [line[len("data: ") :] for line in raw.decode().split("\n") if line.startswith("data: ")]


def parse_json(raw: bytes) -> Any:
    return json.loads(raw)
