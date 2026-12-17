"""Non-streaming relay, request/response header handling, auth and gateway-side errors."""

import json

import httpx

from app.config import ModelConfig
from tests.conftest import TEST_PRICES, AccessLogs, FakeUpstream, Gateway, chat_body
from tests.fixtures import upstream as fx

ALLOWED_RESPONSE_HEADERS = {
    "content-type",
    "content-length",
    "cache-control",
    "x-accel-buffering",
    "x-request-id",
    "date",
    "transfer-encoding",
}


def assert_no_upstream_headers(response: httpx.Response) -> None:
    names = {name.lower() for name in response.headers}
    assert names <= ALLOWED_RESPONSE_HEADERS, names - ALLOWED_RESPONSE_HEADERS
    for value in response.headers.values():
        assert fx.UPSTREAM_REQUEST_ID not in value
    assert response.headers["x-request-id"].startswith("req_")
    assert response.headers["x-request-id"] != fx.UPSTREAM_X_REQUEST_ID


def assert_openai_error(response: httpx.Response, status: int) -> dict:
    assert response.status_code == status
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"message", "type", "code"}
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    return body["error"]


def test_healthz_needs_no_auth(gateway: Gateway) -> None:
    response = httpx.get(f"{gateway.url}/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert "x-request-id" in response.headers


def test_nonstream_body_and_status_relayed_rewritten(
    gateway: Gateway, fake_upstream: FakeUpstream, access_logs: AccessLogs
) -> None:
    with gateway.client() as client:
        response = client.post("/v1/chat/completions", json=chat_body())
    assert response.status_code == 200
    # Byte-for-byte what the fake upstream sent, extra upstream fields included.
    rid = response.headers["x-request-id"]
    # Everything kept except id / model / upstream-only fields (STAGE-3-TASKS.md T3.5).
    assert response.json() == fx.expected_object(fx.nonstream_body(), rid, "deepseek-v4.1-flash")
    fx.assert_no_upstream_traces(response.content, [fx.UPSTREAM_REQUEST_ID])
    assert response.headers["content-type"].startswith("application/json")
    assert_no_upstream_headers(response)

    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["stream"] is False
    assert log["status"] == 200
    assert log["upstream_status"] == 200
    assert log["upstream_request_id"] == fx.UPSTREAM_REQUEST_ID
    assert log["requested_model"] == "deepseek-v4.1-flash"
    assert log["response_model"] == fx.MODEL
    assert log["finish_reason"] == "stop"
    assert log["outcome"] == "completed"
    assert log["usage"] == {
        "prompt_tokens": 37,
        "completion_tokens": 50,
        "reasoning_tokens": 30,
        "cached_tokens": 0,
        "total_tokens": 87,
    }
    assert isinstance(log["latency_ms"], int)
    assert isinstance(log["ttfb_ms"], int)
    assert log["error"] is None


def test_request_forwarded_byte_for_byte_with_upstream_key(
    gateway: Gateway, fake_upstream: FakeUpstream
) -> None:
    # Unusual formatting, field order and extra fields must all survive untouched.
    raw = (
        b'{ "messages":[{"role":"user","content":"hi"}],\n'
        b'  "model":"DeepSeek-V4.1-Flash", "x_custom": {"a": [1, 2.50]}, "max_tokens": 16 }'
    )
    with gateway.client() as client:
        response = client.post(
            "/v1/chat/completions",
            content=raw,
            headers={
                "Content-Type": "application/json",
                "enableReasoningContent": "1",
                "Cookie": "session=abc",
                "X-Forwarded-For": "10.0.0.1",
                "OpenAI-Organization": "org-test",
            },
        )
    assert response.status_code == 200

    [recorded] = fake_upstream.state.requests
    assert recorded.body == raw
    headers = {k.lower(): v for k, v in recorded.headers.items()}
    assert headers["authorization"] == f"Bearer {gateway.upstream_key}"
    assert headers["enablereasoningcontent"] == "1"
    assert headers["accept-encoding"] == "identity"
    for dropped in ("cookie", "x-forwarded-for", "openai-organization"):
        assert dropped not in headers
    assert gateway.gateway_key not in json.dumps(recorded.headers)
    assert gateway.gateway_key.encode() not in recorded.body


def test_missing_wrong_and_malformed_keys_get_identical_401(
    gateway: Gateway, fake_upstream: FakeUpstream, db
) -> None:
    url = f"{gateway.url}/v1/chat/completions"
    revoked = db.issue_key()
    db.revoke(revoked.key_id)
    disabled = db.issue_key()
    db.run(lambda repo: repo.set_customer_status(disabled.customer_id, enabled=False))

    attempts = {
        "missing": {},
        "unknown": {"Authorization": "Bearer gw-unknownunknownunknownunknown12"},
        "garbage": {"Authorization": "Bearer nope"},
        "basic_scheme": {"Authorization": f"Basic {gateway.gateway_key}"},
        "empty_bearer": {"Authorization": "Bearer"},
        "revoked": {"Authorization": f"Bearer {revoked.plaintext}"},
        "customer_disabled": {"Authorization": f"Bearer {disabled.plaintext}"},
    }
    bodies = set()
    for name, headers in attempts.items():
        response = httpx.post(url, json=chat_body(), headers=headers)
        error = assert_openai_error(response, 401)
        assert error["code"] == "invalid_api_key", name
        assert "x-request-id" in response.headers
        bodies.add(response.content)
    assert len(bodies) == 1  # no hint about which case it was
    assert fake_upstream.state.requests == []


def test_invalid_requests_rejected_by_gateway(
    gateway: Gateway, fake_upstream: FakeUpstream, access_logs: AccessLogs
) -> None:
    with gateway.client() as client:
        bad_json = client.post(
            "/v1/chat/completions", content=b"{nope", headers={"Content-Type": "application/json"}
        )
        no_model = client.post("/v1/chat/completions", json={"messages": []})
        array_body = client.post("/v1/chat/completions", json=[1, 2])
        unknown = client.post("/v1/chat/completions", json=chat_body(model="gpt-4o"))
    assert assert_openai_error(bad_json, 400)["code"] == "invalid_json"
    assert assert_openai_error(no_model, 400)["code"] == "missing_model"
    assert assert_openai_error(array_body, 400)["code"] == "missing_model"
    assert assert_openai_error(unknown, 404)["code"] == "model_not_found"
    assert fake_upstream.state.requests == []
    _, log = access_logs.wait(unknown.headers["x-request-id"])
    assert log["status"] == 404
    assert log["requested_model"] == "gpt-4o"


def test_unknown_route_and_method_are_openai_style(gateway: Gateway) -> None:
    with gateway.client() as client:
        assert_openai_error(client.get("/v1/nope"), 404)
        assert_openai_error(client.get("/v1/chat/completions"), 405)


def test_missing_upstream_request_id_headers_logged_as_null(
    gateway: Gateway, access_logs: AccessLogs
) -> None:
    with gateway.client() as client:
        response = client.post("/v1/chat/completions", json=chat_body(model="fake-no_request_ids"))
    assert response.status_code == 200
    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["upstream_request_id"] is None
    assert log["upstream_header_request_id"] is None
    assert log["upstream_body_id"] == fx.UPSTREAM_REQUEST_ID  # body id still recorded
    assert log["upstream_model_reported"] == fx.MODEL


def test_public_id_mapped_to_different_upstream_model(
    gateway_factory, fake_upstream: FakeUpstream, access_logs: AccessLogs
) -> None:
    url = f"{fake_upstream.url}/ok/v1/chat/completions"
    gateway = gateway_factory(
        models=[
            ModelConfig(
                id="flash", upstream_model="deepseek-v4.1-flash", upstream_url=url, **TEST_PRICES
            ),
            ModelConfig(id="same-name", upstream_url=url, **TEST_PRICES),
        ]
    )
    raw = b'{"model": "FLASH", "messages": [{"role": "user", "content": "hi"}], "x": 1.50}'
    with gateway.client() as client:
        response = client.post(
            "/v1/chat/completions", content=raw, headers={"Content-Type": "application/json"}
        )
        same = client.post(
            "/v1/chat/completions",
            content=raw.replace(b"FLASH", b"Same-Name"),
            headers={"Content-Type": "application/json"},
        )
    assert response.status_code == same.status_code == 200

    rewritten, untouched = fake_upstream.state.requests
    # Only the model changes when the public id differs from the upstream name, plus the
    # max_tokens the gateway adds when the client sent none (STAGE-4 decision 3).
    assert json.loads(rewritten.body) == {
        "model": "deepseek-v4.1-flash",
        "messages": [{"role": "user", "content": "hi"}],
        "x": 1.5,
        "max_tokens": 2048,
    }
    # Same name (any case): every byte of the client's body is kept, model spelling included;
    # max_tokens is inserted right after the opening brace.
    assert untouched.body == b'{"max_tokens":2048,' + raw.replace(b"FLASH", b"Same-Name")[1:]

    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["requested_model"] == "FLASH"
    assert log["upstream_model"] == "deepseek-v4.1-flash"
    assert log["upstream_model_reported"] == fx.MODEL
    _, log = access_logs.wait(same.headers["x-request-id"])
    assert log["upstream_model"] == "Same-Name"
