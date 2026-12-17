import asyncio
import secrets
from urllib.parse import urldefrag

import httpx
import pytest

from tests.conftest import chat_body, make_settings


def options():
    return dict(
        app_env="test",
        mock_payment_enabled=True,
        mock_payment_secret=secrets.token_hex(32),
        mock_merchant_id="demo",
    )


@pytest.mark.parametrize(
    "override",
    [{"app_env": env} for env in ("production", "", "dev")]
    + [{"mock_payment_secret": ""}, {"mock_base_url": "https://example.invalid"}],
)
def test_environment_guards(override):
    with pytest.raises(ValueError):
        make_settings(
            "http://127.0.0.1:8080",
            "sqlite+aiosqlite:///gateway_test.sqlite3",
            **(options() | override),
        )


def test_isolation(gateway):
    with pytest.raises(ValueError):
        make_settings("http://127.0.0.1:8080", "sqlite+aiosqlite:///gateway.sqlite3", **options())
    with pytest.raises(ValueError):
        make_settings(
            "https://example.invalid", "sqlite+aiosqlite:///gateway_test.sqlite3", **options()
        )
    with gateway.client() as c:
        assert c.post("/v1/topups", json={"amount": "1"}).status_code == 404
        assert c.post("/payments/mock/notify").status_code == 404


def test_checkout(gateway_factory, db, access_logs):
    g = gateway_factory(**options())
    key = db.issue_key(db.create_customer(balance_micro=0))
    with (
        g.client(key.plaintext) as c,
        g.client() as other,
        httpx.Client(trust_env=False) as browser,
    ):
        assert c.post("/v1/chat/completions", json=chat_body()).status_code == 402
        assert c.post("/v1/topups", json={"amount": 10.0}).status_code == 400
        data = {"amount": "10.00"}
        headers = {"Idempotency-Key": secrets.token_hex()}
        order = c.post("/v1/topups", json=data, headers=headers).json()
        assert c.post("/v1/topups", json=data, headers=headers).json() == order
        path = "/v1/topups/" + order["order_id"]
        assert other.get(path).status_code == 404
        url, token = urldefrag(order["payment_url"])
        assert "仅供模拟" in browser.get(url).text
        assert browser.post(url + "/pay").status_code == 403
        assert c.get("/v1/balance").json()["balance"] == "0.000000"
        for _ in range(2):
            assert (
                browser.post(url + "/pay", headers={"X-Checkout-Token": token}).json()["status"]
                == "paid"
            )
        assert c.get(path).json()["status"] == "paid"
        assert c.get("/v1/balance").json()["balance"] == "10.000000"
        assert (
            c.post(
                "/v1/chat/completions", json=chat_body(model="fake-captured_nonstream_e")
            ).status_code
            == 200
        )
        assert c.get("/v1/balance").json()["balance"] == "9.999478"
        url2, token2 = urldefrag(c.post("/v1/topups", json=data).json()["payment_url"])
        assert (
            browser.post(url2 + "/cancel", headers={"X-Checkout-Token": token2}).json()["status"]
            == "closed"
        )
        assert len(db.ledger(key.customer_id)) == 2
        db.revoke(key.key_id)
        assert c.get(path).status_code == 401
        for secret in (
            key.plaintext,
            token,
            token2,
            g.settings.mock_payment_secret.get_secret_value(),
        ):
            assert secret not in access_logs.all_text() and secret not in db.dump_text()


async def test_concurrent_pay_and_charge(gateway_factory, db):
    if not db.url.startswith("postgresql"):
        pytest.skip("Requires PostgreSQL row locks")
    g = gateway_factory(**options())
    async with g.async_client() as c:
        orders = await asyncio.gather(
            *(c.post("/v1/topups", json={"amount": "1"}) for _ in range(8))
        )

        def pay(order):
            url, token = urldefrag(order.json()["payment_url"])
            return c.post(url + "/pay", headers={"X-Checkout-Token": token})

        results = await asyncio.gather(
            *(pay(o) for o in orders),
            *(c.post("/v1/chat/completions", json=chat_body()) for _ in orders),
        )
        assert all(r.status_code == 200 for r in results)
        assert all(r.json()["status"] == "paid" for r in results[:8])
        view = (await c.get("/v1/balance")).json()
        assert view["balance"] == "1007.996208" and view["reserved"] == "0.000000"
        assert len(db.ledger(g.key.customer_id)) == 17
