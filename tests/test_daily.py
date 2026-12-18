import asyncio
import json
from datetime import date
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy import select

from app.config import OperationsSettings
from app.core import reconciliation_run as daily
from app.db.models import ReconciliationRun
from app.db.session import create_engine, create_session_factory
from scripts.gwctl import main_async
from tests.test_comparison import DETAILS, FIXTURE, usage

DAY = date(2026, 12, 17)


@pytest.fixture
async def setup(db, tmp_path, monkeypatch):
    monkeypatch.setenv("RECONCILIATION_INBOX", str(tmp_path))
    monkeypatch.setenv("BILLING_EFFECTIVE_AT", "")
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "")
    alert = AsyncMock()
    monkeypatch.setattr(daily, "send_alert", alert)
    folder = tmp_path / str(DAY)
    folder.mkdir()
    page = folder / "page.json"
    (folder / "manifest.json").write_text(
        json.dumps(dict(date=str(DAY), scope="all", complete=True, total=2, pages=[page.name]))
    )
    engine = create_engine(db.url)
    try:
        yield create_session_factory(engine), page, alert
    finally:
        await engine.dispose()


async def test_daily_workflow(db, setup, capsys):
    sessions, page, alert = setup
    key = db.issue_key()
    before = db.balance(key.customer_id)
    async with sessions.begin() as session:
        session.add_all([usage(key, "req_a"), usage(key, "req_b", DETAILS[1])])

    async def cli(expected, *argv):
        assert await main_async(["reconcile", *argv], database_url=db.url) == expected
        return json.loads(capsys.readouterr().out)

    args = ["run", "--date", str(DAY), "--operator", "daily"]
    missing = await cli(2, *args)
    assert missing["status"] == "incomplete"
    data = json.loads(FIXTURE.read_text())
    data["body"]["data"][0]["completionTokens"] += 1
    data["body"]["data"][0]["totalTokens"] += 1
    page.write_text(json.dumps(data))
    batch = await cli(1, *args)
    assert batch["summary"]["issues"] == {"field_mismatch": 1}
    assert str(batch["previous_run_id"]) == missing["run_id"]
    run = batch["run_id"]
    finding = (await cli(0, "show", run))["findings"][0]
    await cli(0, "review", finding["id"], "--reason", "核对导出", "--operator", "ops")
    reviewed = (await cli(0, "show", run))["findings"][0]
    assert reviewed["review"]["reason"] == "核对导出"
    assert reviewed["details"] == finding["details"]
    page.write_bytes(FIXTURE.read_bytes())
    fixed = await cli(0, *args, "--file", str(page))
    assert fixed["previous_run_id"] == run and fixed["summary"]["matched_count"] == 2
    assert (await cli(0, *args))["run_id"] == fixed["run_id"]
    assert alert.await_count == 2
    assert db.balance(key.customer_id) == before and len(db.ledger(key.customer_id)) == 1
    assert len(db.records()) == 2


async def test_daily_concurrent(db, setup):
    sessions, page, alert = setup
    page.write_bytes(FIXTURE.read_bytes())
    settings = OperationsSettings(database_url=db.url)
    results = await asyncio.gather(
        *(daily.execute(sessions, settings, DAY, "cron") for _ in range(4))
    )
    assert len({item["run_id"] for item in results}) == 1
    alert.assert_awaited_once()
    async with sessions() as session:
        assert (await session.scalars(select(ReconciliationRun.id))).all() == [
            UUID(results[0]["run_id"])
        ]
    assert db.records() == []
