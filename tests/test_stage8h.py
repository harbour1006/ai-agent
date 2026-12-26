"""EF metering edge cases use fresh books, outside the two-request browser window."""

from datetime import UTC, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

import pytest

from app.db import repo
from tests.conftest import chat_body
from tests.test_funds import PRE, prepare, reverse, submit
from tests.test_mt_d import CHAT, MODEL
from tests.test_mt_e import database_url as database_url
from tests.test_mt_e import ef as ef
from tests.test_mt_e import order, pay


@pytest.mark.parametrize(
    ("ef", "stream", "charge"),
    [
        ("captured_stream_a", True, 711),
        ("captured_stream_d", True, 723),
        ("cache_e2", False, 582),
        ("abort_stream", True, 0),
        ("no_usage_nonstream", False, None),
    ],
    indirect=["ef"],
)
def test_ef_meter_to_books(ef, db, stream, charge):
    gw, _, admin, other, _, _, user, peer, _, _, cid, second, beta, key, *_ = ef
    pay(user, order(user))
    with gw.client(key) as client:
        response = client.post(CHAT, json=chat_body(MODEL, stream=stream))
        assert response.status_code == 200
    rid = response.headers["x-request-id"]
    (row,) = db.wait_records(1)
    assert row.request_id == rid and row.customer_id == cid
    assert row.sale_version_id and row.cost_version_id and row.stream is stream
    if charge is None:
        assert row.usage_source == "estimated" and row.needs_reconcile
        charge = 3 * row.prompt_tokens + 12 * row.completion_tokens
        assert charge > 0
    elif charge == 0:
        assert row.amount == 0 and row.needs_reconcile
    else:
        assert row.usage_source == "upstream"
        if stream:
            assert row.reasoning_tokens and row.reasoning_tokens <= row.completion_tokens
        else:
            assert row.cached_tokens == 1792 and row.amount == Decimal("0.00058152")
    assert (row.amount * 1000000).to_integral_value(rounding=ROUND_HALF_UP) == charge
    assert [e.amount_micro for e in db.ledger(cid) if e.request_id == rid] == (
        [-charge] if charge else []
    )
    balance = db.balance(cid)
    assert balance.balance_micro == 10000000 - charge and balance.reserved_micro == 0
    assert (
        peer.get("/api/console/balance").json()["balance"]
        == f"{Decimal(balance.balance_micro) / 1000000:.6f}"
    )
    assert db.balance(second).balance_micro == db.balance(beta).balance_micro == 0
    assert other.get("/api/admin/usage").json()["total"] == 0
    summary = admin.get("/api/admin/reports/operations").json()["summary"]
    assert Decimal(summary["net_consumption"]) * 1000000 == charge


def test_ef_cross_day_reversal(ef, db, monkeypatch):
    gw, _, admin, other, _, _, user, _, _, _, cid, _, _, key, *_ = ef
    pay(user, order(user))
    with gw.client(key) as client:
        assert client.post(CHAT, json=chat_body(MODEL)).status_code == 200
    (charge,) = (e for e in db.ledger(cid) if e.entry_type == "charge")
    shanghai = ZoneInfo("Asia/Shanghai")
    day = charge.created_at.replace(tzinfo=UTC).astimezone(shanghai).date()
    tomorrow = day + timedelta(days=1)
    boundary = datetime.combine(tomorrow, time.min, shanghai).astimezone(UTC)
    command = reverse(charge.id)
    ready = prepare(admin, command)
    with monkeypatch.context() as clock:
        # Change only the posting clock; never rewrite a historical row.
        clock.setattr(repo, "utcnow", lambda: boundary)
        assert submit(admin, ready).status_code == 200
    assert admin.post(PRE, json=command).status_code == 409

    def report(actor, date):
        return actor.get(
            "/api/admin/reports/operations", params={"date_from": date, "date_to": date}
        ).json()["summary"]

    assert report(admin, day)["net_consumption"] == "0.000711"
    after = report(admin, tomorrow)
    assert after["net_consumption"] == "-0.000711" and after["cross_day_reversals"] == 1
    assert report(other, tomorrow)["net_consumption"] == "0.000000"
    assert db.balance(cid).balance_micro == 10000000 and len(db.ledger(cid)) == 3
