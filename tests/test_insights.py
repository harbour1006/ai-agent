"""8E web usage, operations, reconciliation, snapshots and audit."""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest

from app.core.margin import margin_report
from app.core.passwords import hash_password
from app.db.models import AuditEvent, ReconciliationFinding, ReconciliationRun, UsageRecord, User
from tests.mt_seed import SELF
from tests.test_admin_operations import headers, login, rows
from tests.test_comparison import DETAILS, FIXTURE
from tests.test_web_auth import ORIGIN, seed

USAGE = "/api/admin/usage"
REPORTS = "/api/admin/reports/operations"
RUNS = "/api/admin/reconciliation/runs"
UPLOAD = "/api/admin/reconciliation/upload"
BALANCES = "/api/admin/upstream-balances"
AUDIT = "/api/admin/audit"
DAY = date(2026, 12, 17)


def make_user(db, role, username):
    password = "口令" + username + "Pass9!LongPassword"
    customer = db.create_customer("customer " + username) if role == "customer" else None

    async def add(repo):
        async with repo._sessions.begin() as session:
            session.add(
                User(
                    tenant_id=SELF,
                    username=username,
                    username_normalized=username,
                    email=f"{username}@example.org",
                    email_normalized=f"{username}@example.org",
                    display_name=username,
                    password_hash=await hash_password(password),
                    role=role,
                    status="active",
                    customer_id=customer,
                )
            )

    db.run(add)
    return {"login": username, "password": password}, customer


def _usage_record(key, rid, detail, **overrides):
    values = dict(
        request_id=rid,
        upstream_request_id=detail.request_id,
        customer_id=key.customer_id,
        key_id=key.key_id,
        model=detail.inference_name,
        upstream_model_reported=detail.inference_name,
        stream=False,
        started_at=detail.start_time,
        finished_at=detail.start_time,
        outcome="completed",
        prompt_tokens=detail.prompt_tokens,
        cached_tokens=detail.cached_tokens,
        completion_tokens=detail.completion_tokens,
        reasoning_tokens=detail.think_tokens,
        usage_source="upstream",
        price_input=Decimal("2"),
        price_cached=Decimal("0.04"),
        price_output=Decimal("8"),
        amount=Decimal("0.000474"),
        cost_input=Decimal("2"),
        cost_cached=Decimal("0.04"),
        cost_output=Decimal("8"),
        cost_amount=Decimal("0.000474"),
        needs_reconcile=False,
    )
    values.update(overrides)
    return UsageRecord(**values)


def insert_usage(db, *records):
    async def add(repo):
        async with repo._sessions.begin() as session:
            session.add_all(records)

    db.run(add)


def manifest_page(page_data, **manifest):
    base = dict(
        date=str(DAY),
        scope="all",
        complete=True,
        total=len(page_data["body"]["data"]),
        pages=["page.json"],
    )
    return {
        "date": str(DAY),
        "manifest": json.dumps(base | manifest),
        "pages": {"page.json": json.dumps(page_data)},
    }


def upload_client(gateway_factory, db, role="finance", **kwargs):
    gw = gateway_factory(web_origin=ORIGIN, **kwargs)
    client = httpx.Client(base_url=gw.url)
    login(client, seed(db, role)[0])
    return gw, client


def test_usage_roles_and_filters(gateway_factory, db):
    gw = gateway_factory(web_origin=ORIGIN)
    key = db.issue_key()
    detail = DETAILS[0]
    insert_usage(
        db,
        _usage_record(key, "req_a", detail),
        _usage_record(
            key,
            "req_b",
            DETAILS[1],
            started_at=detail.start_time + timedelta(days=2),
            finished_at=detail.start_time + timedelta(days=2),
            usage_source="estimated",
            needs_reconcile=True,
            outcome="upstream_timeout",
        ),
    )
    with (
        httpx.Client(base_url=gw.url) as super_client,
        httpx.Client(base_url=gw.url) as finance,
        httpx.Client(base_url=gw.url) as operator,
        httpx.Client(base_url=gw.url) as customer,
    ):
        login(super_client, make_user(db, "super_admin", "super")[0])
        login(finance, make_user(db, "finance", "fin")[0])
        login(operator, make_user(db, "operator", "ops")[0])
        login(customer, make_user(db, "customer", "cust")[0])
        query = {"date_from": "2026-12-15", "date_to": "2026-12-20"}
        result = super_client.get(USAGE, params=query)
        assert result.status_code == 200, result.text
        assert result.json()["total"] == 2
        assert result.json()["items"][0]["request_id"] in ("req_a", "req_b")
        assert "cost_amount" in result.json()["items"][0]
        finance_item = finance.get(USAGE, params=query).json()["items"][0]
        assert "cost_amount" in finance_item and "request_id" in finance_item
        assert "key_id" not in finance_item
        operator_result = operator.get(USAGE, params=query)
        assert operator_result.status_code == 200
        operator_item = operator_result.json()["items"][0]
        assert "request_id" not in operator_item and "cost_amount" not in operator_item
        assert "upstream_request_id" not in operator_item and "key_id" in operator_item
        assert operator.get(USAGE, params=query | {"request_id": "req_a"}).status_code == 403
        assert finance.get(USAGE, params=query | {"key_id": str(key.key_id)}).status_code == 403
        assert customer.get(USAGE).status_code == 403
        filtered = finance.get(
            USAGE,
            params=query
            | {"estimated": "true", "outcome": "upstream_timeout", "model": detail.inference_name},
        ).json()
        assert filtered["total"] == 1 and filtered["items"][0]["request_id"] == "req_b"
        detail_result = finance.get(f"{USAGE}/{filtered['items'][0]['id']}")
        assert detail_result.status_code == 200
        assert detail_result.json()["request_id"] == "req_b"
        assert finance.get(f"{USAGE}/{uuid4()}").status_code == 404
        assert (
            finance.get(
                USAGE, params={"date_from": "2026-01-01", "date_to": "2026-04-30"}
            ).status_code
            == 400
        )


def test_operations_report_and_roles(gateway_factory, db):
    gw = gateway_factory(web_origin=ORIGIN)
    key = db.issue_key()
    insert_usage(
        db,
        _usage_record(key, "req_a", DETAILS[0]),
        _usage_record(
            key,
            "req_b",
            DETAILS[1],
            usage_source="none",
            needs_reconcile=True,
            cost_amount=Decimal("0"),
            prompt_tokens=10,
            cached_tokens=0,
            completion_tokens=5,
        ),
    )
    with (
        httpx.Client(base_url=gw.url) as finance,
        httpx.Client(base_url=gw.url) as operator,
        httpx.Client(base_url=gw.url) as super_client,
    ):
        login(finance, make_user(db, "finance", "fin")[0])
        login(operator, make_user(db, "operator", "ops")[0])
        login(super_client, make_user(db, "super_admin", "super")[0])
        params = {"date_from": "2026-12-15", "date_to": "2026-12-20"}
        response = finance.get(REPORTS, params=params)
        assert response.status_code == 200
        report = response.json()

        async def compare(repo):
            async with repo._sessions() as session:
                start = datetime(2026, 12, 14, 16, tzinfo=UTC)
                end = datetime(2026, 12, 20, 16, tzinfo=UTC)
                return await margin_report(session, start, end)

        cli = db.run(compare)
        assert report["summary"]["requests"] == cli.usage.requests == 2
        assert report["summary"]["prompt_tokens"] == cli.usage.prompt_tokens
        assert report["summary"]["known_cost"] == f"{cli.usage.known_cost:.8f}"
        assert report["summary"]["net_consumption"] == f"{cli.net:.6f}"
        assert report["summary"]["missing_cost"] == cli.usage.missing_cost == 1
        assert report["summary"]["estimated_profit"] is None
        assert report["financial"] is True
        assert len(report["daily"]) == 1 and report["daily"][0]["date"] == "2026-12-17"
        assert report["by_model"][0]["model"] == DETAILS[0].inference_name
        assert report["by_customer"][0]["customer_id"] == str(key.customer_id)
        operator_report = operator.get(REPORTS, params=params).json()
        assert operator_report["financial"] is False
        assert "known_cost" not in operator_report["summary"]
        assert "estimated_profit" not in operator_report["summary"]
        assert "margin_rate" not in operator_report["summary"]
        assert "known_cost" not in operator_report["by_model"][0]
        assert super_client.get(REPORTS, params=params).status_code == 200
        assert (
            finance.get(
                REPORTS, params={"date_from": "2026-12-20", "date_to": "2026-12-15"}
            ).status_code
            == 400
        )


def test_snapshot_and_audit_permissions(gateway_factory, db):
    gw = gateway_factory(web_origin=ORIGIN)
    with (
        httpx.Client(base_url=gw.url) as finance,
        httpx.Client(base_url=gw.url) as operator,
        httpx.Client(base_url=gw.url) as super_client,
    ):
        login(finance, make_user(db, "finance", "fin")[0])
        login(operator, make_user(db, "operator", "ops")[0])
        login(super_client, make_user(db, "super_admin", "super")[0])
        assert operator.get(BALANCES).status_code == 403
        assert finance.get(BALANCES).json()["snapshots"] == []
        token = headers()
        response = finance.post(BALANCES, json={"amount": "10.500000"}, headers=token)
        assert response.status_code == 200, response.text
        snapshot = response.json()["snapshot"]
        assert snapshot["balance"] == "10.500000"
        replay = finance.post(BALANCES, json={"amount": "10.500000"}, headers=token)
        assert replay.status_code == 200 and replay.json()["replayed"] is True
        assert replay.json()["snapshot"]["id"] == snapshot["id"]
        state = finance.get(BALANCES).json()
        assert len(state["snapshots"]) == 1
        assert state["estimate"]["balance"] == "10.500000"
        assert state["estimate"]["remaining"] == "10.50000000"
        assert (
            finance.post(
                BALANCES,
                json={"amount": "1", "observed_at": "2000-01-01T00:00:00"},
                headers=headers(),
            ).status_code
            == 400
        )
        assert finance.post(BALANCES, json={"amount": "NaN"}, headers=headers()).status_code == 400

        # Audit role filtering.
        async def seed_audit(repo):
            async with repo._sessions.begin() as session:
                session.add_all(
                    [
                        AuditEvent(
                            identity_scope=str(SELF),
                            operator="web.x",
                            action="balance.credit",
                            object_type="ledger_entry",
                            object_id="1",
                            details={"amount_micro": 1, "source": "web"},
                        ),
                        AuditEvent(
                            identity_scope=str(SELF),
                            operator="web.x",
                            action="key.issue",
                            object_type="key",
                            object_id="2",
                            details={"model_count": 1},
                        ),
                    ]
                )

        db.run(seed_audit)
        finance_audit = finance.get(
            AUDIT, params={"date_from": "2000-01-01", "date_to": "2100-01-01"}
        )
        # Date range above is invalid (over 90 days); use today's window.
        assert finance_audit.status_code == 400
        today = datetime.now(UTC).date().isoformat()
        finance_audit = finance.get(AUDIT, params={"date_from": today, "date_to": today}).json()
        actions = {item["action"] for item in finance_audit["items"]}
        assert actions == {"upstream.snapshot", "balance.credit"}
        assert "key.issue" not in actions
        super_audit = super_client.get(AUDIT, params={"date_from": today, "date_to": today}).json()
        assert "key.issue" in {item["action"] for item in super_audit["items"]}
        assert operator.get(AUDIT).status_code == 403


def test_upload_reconciliation_review_and_rbac(gateway_factory, db):
    gw = gateway_factory(web_origin=ORIGIN)
    key = db.issue_key()
    insert_usage(
        db, _usage_record(key, "req_a", DETAILS[0]), _usage_record(key, "req_b", DETAILS[1])
    )
    page_data = json.loads(FIXTURE.read_text())
    with (
        httpx.Client(base_url=gw.url) as finance,
        httpx.Client(base_url=gw.url) as operator,
        httpx.Client(base_url=gw.url) as super_client,
        httpx.Client(base_url=gw.url) as customer,
    ):
        login(finance, make_user(db, "finance", "fin")[0])
        login(operator, make_user(db, "operator", "ops")[0])
        login(super_client, make_user(db, "super_admin", "super")[0])
        login(customer, make_user(db, "customer", "cust")[0])
        body = manifest_page(page_data)
        assert customer.post(UPLOAD, json=body, headers=headers()).status_code == 403
        assert operator.post(UPLOAD, json=body, headers=headers()).status_code == 403
        token = headers()
        response = finance.post(UPLOAD, json=body, headers=token)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] == "completed"
        assert result["summary"]["matched_count"] == 2
        run_id = result["run_id"]
        replay = finance.post(UPLOAD, json=body, headers=token)
        assert replay.status_code == 200 and replay.json()["run_id"] == run_id
        assert len(rows(db, ReconciliationRun)) == 1
        assert len(rows(db, ReconciliationFinding)) == 0
        # Invalid export does not create a batch.
        bad = manifest_page(page_data, total=99)
        assert finance.post(UPLOAD, json=bad, headers=headers()).status_code == 400
        missing_page = {**body, "pages": {}}
        assert finance.post(UPLOAD, json=missing_page, headers=headers()).status_code == 400
        assert len(rows(db, ReconciliationRun)) == 1
        # Operator sees only a redacted summary.
        operator_runs = operator.get(
            RUNS, params={"date_from": "2026-12-15", "date_to": "2026-12-20"}
        ).json()
        assert operator_runs["total"] == 1
        assert "customers" not in operator_runs["items"][0]["summary"]
        assert "source_digest" not in operator_runs["items"][0]
        operator_detail = operator.get(f"{RUNS}/{run_id}").json()
        assert operator_detail["findings"] == []
        assert "customer_id" not in json.dumps(operator_detail)
        # A mismatch creates a reviewable finding.
        changed = json.loads(FIXTURE.read_text())
        changed["body"]["data"][0]["completionTokens"] += 1
        changed["body"]["data"][0]["totalTokens"] += 1
        response = finance.post(UPLOAD, json=manifest_page(changed), headers=headers())
        assert response.status_code == 200, response.text
        run2 = response.json()["run_id"]
        assert run2 != run_id
        detail = finance.get(f"{RUNS}/{run2}").json()
        assert len(detail["findings"]) == 1
        finding = detail["findings"][0]
        before = json.dumps(finding["details"], sort_keys=True)
        review = finance.post(
            f"/api/admin/reconciliation/findings/{finding['id']}/review",
            json={"conclusion": "follow_up", "reason": "核对导出并跟进"},
            headers=headers(),
        )
        assert review.status_code == 200, review.text
        assert review.json()["conclusion"] == "follow_up"
        reviewed = finance.get(f"{RUNS}/{run2}").json()["findings"][0]
        assert reviewed["review"]["conclusion"] == "follow_up"
        assert json.dumps(finding["details"], sort_keys=True) == before
        assert (
            operator.post(
                f"/api/admin/reconciliation/findings/{finding['id']}/review",
                json={"conclusion": "no_adjustment", "reason": "无权"},
                headers=headers(),
            ).status_code
            == 403
        )
        assert (
            finance.post(
                f"/api/admin/reconciliation/findings/{finding['id']}/review",
                json={"conclusion": "no_adjustment", "reason": "bad bearer token"},
                headers=headers(),
            ).status_code
            == 400
        )
        # Review appends a second conclusion; original data stays unchanged.
        second = finance.post(
            f"/api/admin/reconciliation/findings/{finding['id']}/review",
            json={"conclusion": "no_adjustment", "reason": "补充说明"},
            headers=headers(),
        )
        assert second.status_code == 200
        reviewed = finance.get(f"{RUNS}/{run2}").json()["findings"][0]
        assert len(reviewed["reviews"]) == 2 and reviewed["review"]["conclusion"] == "no_adjustment"
        assert db.balance(key.customer_id).balance_micro >= 0
        # Audit distinguishes web and old unknown source.
        today = datetime.now(UTC).date().isoformat()
        audits = finance.get(AUDIT, params={"date_from": today, "date_to": today}).json()
        assert any(
            a["action"] == "reconcile.review" and a["source"] == "web" for a in audits["items"]
        )
        # Upload without idempotency header is rejected.
        assert finance.post(UPLOAD, json=body).status_code == 400


def test_upload_validation_and_size(gateway_factory, db, monkeypatch):
    gw = gateway_factory(web_origin=ORIGIN)
    with httpx.Client(base_url=gw.url) as finance:
        login(finance, make_user(db, "finance", "fin")[0])
        data = json.loads(FIXTURE.read_text())
        body = manifest_page(data)
        # A malformed page and an extra page never create a run.
        bad = {**body, "pages": {"page.json": "not-json"}}
        assert finance.post(UPLOAD, json=bad, headers=headers()).status_code == 400
        extra = {**body, "pages": {**body["pages"], "other.json": body["pages"]["page.json"]}}
        assert finance.post(UPLOAD, json=extra, headers=headers()).status_code == 400
        monkeypatch.setattr("app.api.admin.insights.MAX_MANIFEST", 10)
        assert finance.post(UPLOAD, json=body, headers=headers()).status_code == 413
        assert len(rows(db, ReconciliationRun)) == 0


def test_upload_concurrent_postgres(gateway_factory, db):
    if not db.url.startswith("postgresql"):
        pytest.skip("requires PostgreSQL row locks")
    from concurrent.futures import ThreadPoolExecutor

    gw = gateway_factory(web_origin=ORIGIN)
    cred, _ = make_user(db, "finance", "fin")
    body = manifest_page(json.loads(FIXTURE.read_text()))
    with httpx.Client(base_url=gw.url) as first:
        login(first, cred)

        def send():
            with httpx.Client(base_url=gw.url) as c:
                login(c, cred)
                return c.post(UPLOAD, json=body, headers=headers()).json()

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: send(), range(2)))
    assert len({r["run_id"] for r in results}) == 1
    assert len(rows(db, ReconciliationRun)) == 1


def test_report_ledger_net_and_snapshot_limits(gateway_factory, db):
    gw = gateway_factory(web_origin=ORIGIN)
    key = db.issue_key()
    insert_usage(db, _usage_record(key, "req_a", DETAILS[0]))
    # A manual credit is not model revenue; the zero-net report remains zero.
    db.credit(key.customer_id, 2_000_000)
    with httpx.Client(base_url=gw.url) as finance:
        login(finance, make_user(db, "finance", "fin")[0])
        report = finance.get(
            REPORTS,
            params={"date_from": "2026-12-15", "date_to": "2026-12-20"},
        ).json()
        assert report["summary"]["reversed"] == "0.000000"
        assert report["summary"]["net_consumption"] == "0.000000"
        # Snapshot explicit past time is accepted, future and non-UTC-naive are rejected.
        past = "2020-01-01T00:00:00+08:00"
        ok = finance.post(
            BALANCES,
            json={"amount": "2.000000", "observed_at": past},
            headers=headers(),
        )
        assert ok.status_code == 200
        assert (
            finance.post(
                BALANCES,
                json={"amount": "1", "observed_at": "2999-01-01T00:00:00+08:00"},
                headers=headers(),
            ).status_code
            == 400
        )
        assert (
            finance.post(
                BALANCES,
                json={"amount": "1", "observed_at": "2020-01-01T00:00:00"},
                headers=headers(),
            ).status_code
            == 400
        )
        assert finance.get(BALANCES, params={"account": "missing"}).status_code == 400


def test_operations_net_sale_revenue_and_reversal(gateway_factory, db):
    from tests.test_billing import _usage_values

    gw = gateway_factory(web_origin=ORIGIN)
    key = db.issue_key()
    rid = f"req_{uuid4().hex}"
    values = _usage_values(rid, key.customer_id, key.key_id)
    assert db.balances(lambda b: b.hold(rid, key.customer_id, 1000)).ok
    assert db.balances(lambda b: b.settle(rid, key.customer_id, 474, values)) is not None
    charge = next(e for e in db.ledger(key.customer_id) if e.entry_type == "charge")
    today = datetime.now(UTC).date()
    # Use the actual Beijing date containing the just-inserted usage.
    from app.core.margin import BEIJING

    day = datetime.now(BEIJING).date().isoformat()
    with httpx.Client(base_url=gw.url) as finance:
        login(finance, make_user(db, "finance", "fin")[0])
        params = {"date_from": day, "date_to": day}
        report = finance.get(REPORTS, params=params).json()
        assert report["summary"]["requests"] == 1
        assert report["summary"]["charged"] == "0.000474"
        assert report["summary"]["net_consumption"] == "0.000474"
        assert report["daily"][0]["net_consumption"] == "0.000474"
        assert report["by_model"][0]["net_consumption"] == "0.000474"
        assert report["by_customer"][0]["net_consumption"] == "0.000474"
        db.balances(lambda b: b.reverse(charge.id, "test correction", "ops"))
        after = finance.get(REPORTS, params=params).json()
        assert after["summary"]["reversed"] == "0.000474"
        assert after["summary"]["net_consumption"] == "0.000000"
        assert after["daily"][0]["net_consumption"] == "0.000000"
        assert today.year >= 2026
