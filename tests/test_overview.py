"""Admin reads use real sessions and local data, never the upstream."""

from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest

from app.core.margin import margin_report
from app.core.overview import Period, overview
from tests.mt_seed import SELF
from tests.test_reports import NEXT, entry, usage
from tests.test_web_auth import LOGIN, ORIGIN, csrf, seed


@contextmanager
def signed_in(web, db, role):
    credentials, _ = seed(db, role)
    with httpx.Client(base_url=web.url) as client:
        csrf(client)
        assert client.post(LOGIN, json=credentials).status_code == 200
        yield client


def test_empty_inventory(db):
    async def fetch(repo):
        async with repo._sessions() as session:
            return await overview(
                session, Period.resolve(None, None), owner=SELF, include_keys=True
            )

    result = db.run(fetch)
    assert result["requests"] == result["customer_count"] == result["key_count"] == 0
    assert result["recent_customers"] == []
    assert result["net"] == "0.000000"
    assert result["trend"] == [{"date": result["from"].isoformat(), "requests": 0, "tokens": 0}]


@pytest.mark.parametrize("role", ["customer", "operator", "super_admin", "finance"])
def test_read_permissions(db, gateway_factory, role):
    web = gateway_factory(web_origin=ORIGIN)
    customer = f"/api/admin/customers/{web.key.customer_id}"
    common = ["/api/admin/overview", "/api/admin/customers", customer, customer + "/usage"]
    protected = [
        "/api/admin/api-keys",
        f"/api/admin/api-keys/{web.key.key_id}/usage",
        "/api/admin/model-options",
    ]
    with httpx.Client(base_url=web.url) as anonymous:
        for url in common + protected:
            assert anonymous.get(url).status_code == 401
    with signed_in(web, db, role) as client:
        for url in common + protected:
            response = client.get(url)
            if role == "customer" or (role == "finance" and url in protected):
                assert response.status_code == 403
                continue
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert not any(
                field in response.text
                for field in ("key_hash", "upstream", "cost_amount", "profit")
            )
            if url == common[0]:
                data = response.json()
                assert ("key_count" in data) == ("revoked_key_count" in data) == (role != "finance")
                assert data["recent_customers"] == [client.get(customer).json()]
            if url == protected[-1]:
                assert response.json() == {"models": [m.id for m in web.settings.models]}
        if role == "finance":
            for url in (
                "/api/admin/api-keys/not-a-uuid/usage",
                "/api/admin/api-keys?page_size=101",
            ):
                assert client.get(url).status_code == 403


def test_filters_and_paging(db, gateway_factory):
    web = gateway_factory(web_origin=ORIGIN)
    a = db.create_customer("duplicate%", 0)
    b = db.create_customer("duplicate%", 1)
    issued = db.issue_key(a, models=[])
    db.revoke(issued.key_id)
    with signed_in(web, db, "operator") as client:
        customers = "/api/admin/customers"
        keys = "/api/admin/api-keys"
        pages = [
            client.get(customers, params={"q": "%", "page_size": 1, "page": n}).json()
            for n in (1, 2)
        ]
        assert [p["page"] for p in pages] == [1, 2]
        assert all(p["total"] == 2 and p["page_size"] == 1 for p in pages)
        assert {p["items"][0]["id"] for p in pages} == {str(a), str(b)}
        item = client.get(f"{customers}/{a}").json()
        assert item["balance"] == item["available"] == item["reserved"] == "0.000000"
        assert client.get(customers, params={"q": str(a)}).json()["items"] == [item]
        assert client.get(customers, params={"status": "disabled"}).json()["total"] == 0
        result = client.get(keys, params={"customer_id": str(a), "status": "revoked"}).json()
        assert result["total"] == 1
        key = result["items"][0]
        assert key["revoked_at"] and key["version"] and key["allowed_models"] == []
        assert key["masked_key"].endswith(issued.plaintext[-4:])
        assert client.get(keys, params={"q": str(issued.key_id)}).json() == result
        assert client.get(keys, params={"customer_id": str(b)}).json()["total"] == 0
        data = client.get("/api/admin/overview").json()
        assert data["key_count"] == data["revoked_key_count"] == 1
        for url in (
            customers + "?page=0",
            keys + "?page_size=101",
            keys + "?customer_id=bad",
            customers + "?status=bad",
        ):
            assert client.get(url).status_code == 400
        for url in (
            f"{customers}/{uuid4()}",
            f"{customers}/{uuid4()}/usage",
            f"{keys}/{uuid4()}/usage",
        ):
            assert client.get(url).status_code == 404


def test_shanghai_usage_and_posted_net(db, gateway_factory):
    web = gateway_factory(web_origin=ORIGIN)
    customer = web.key.customer_id
    first = dict(customer_id=customer, key_id=web.key.key_id)
    other = db.issue_key(customer)
    another = db.issue_key()
    charge = entry("charge", -388, "a", customer=customer)
    credit = entry("credit", 999, customer=customer)

    async def populate(repo):
        async with repo._sessions.begin() as session:
            session.add_all(
                [
                    charge,
                    credit,
                    entry("credit", 11, customer=customer),
                    entry("debit", -11, customer=customer),
                    usage("a", outcome="completed", **first),
                    usage(
                        "b",
                        at=NEXT - timedelta(microseconds=1),
                        outcome="completed",
                        usage_source="estimated",
                        **first,
                    ),
                    usage(
                        "c",
                        at=NEXT,
                        outcome="queue_timeout",
                        usage_source="none",
                        prompt_tokens=0,
                        completion_tokens=0,
                        cached_tokens=0,
                        reasoning_tokens=None,
                        customer_id=customer,
                        key_id=other.key_id,
                    ),
                    usage(
                        "d",
                        at=NEXT,
                        outcome="completed",
                        customer_id=another.customer_id,
                        key_id=another.key_id,
                    ),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    entry("reversal", 388, at=NEXT, original=charge.id, customer=customer),
                    entry("reversal", -999, at=NEXT, original=credit.id, customer=customer),
                ]
            )
            await session.flush()
            return (
                await margin_report(session, NEXT, NEXT + timedelta(days=1), customer=customer)
            ).net

    net = db.run(populate)
    with signed_in(web, db, "super_admin") as client:
        url = "/api/admin/overview"
        detail = f"/api/admin/customers/{customer}/usage"
        interval = "?from=2025-01-30&to=2025-02-01"
        data = client.get(url + interval).json()
        assert data["active_customers"] == 2
        assert data["requests"] == 4 and data["completed"] == 3
        assert data["estimated"] == data["missing"] == 1
        assert data["cached_tokens"] == 3 * 1792 and data["reasoning_tokens"] == 90
        assert data["timezone"] == "Asia/Shanghai" and data["as_of"]
        assert data["trend"] == [
            {"date": "2025-01-30", "requests": 0, "tokens": 0},
            {"date": "2025-01-31", "requests": 2, "tokens": 3720},
            {"date": "2025-02-01", "requests": 2, "tokens": 1860},
        ]
        assert client.get(detail + interval).json()["requests"] == 3
        assert client.get(detail + "?from=2025-01-31&to=2025-01-31").json()["net"] == "0.000388"
        assert (
            client.get(detail + "?from=2025-02-01&to=2025-02-01").json()["net"]
            == f"{net:.6f}"
            == "-0.000388"
        )
        key = client.get(f"/api/admin/api-keys/{web.key.key_id}/usage" + interval).json()
        assert key["requests"] == 2 and "net" not in key
        assert len(client.get(url + "?from=2025-01-01&to=2025-03-31").json()["trend"]) == 90
        for end in ("2025-04-01", "2024-12-31", "bad"):
            assert client.get(url + "?from=2025-01-01&to=" + end).status_code == 400
