"""Upstream account / config problems: ERROR log plus optional WeCom webhook."""

import time

from tests.conftest import AccessLogs, FakeUpstream, chat_body
from tests.servers import unused_port


def _wait(predicate, timeout: float = 5.0) -> None:  # noqa: ANN001
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not predicate():
        time.sleep(0.02)


def test_webhook_sent_once_per_tag(
    gateway_factory, fake_upstream: FakeUpstream, access_logs: AccessLogs
) -> None:
    webhook = f"{fake_upstream.url}/webhook"
    gateway = gateway_factory(alert_webhook_url=webhook)
    state = fake_upstream.state
    with gateway.client() as client:
        first = client.post("/v1/chat/completions", json=chat_body(model="fake-err_403_forbidden"))
        client.post("/v1/chat/completions", json=chat_body(model="fake-err_401_openai"))  # same tag
        config = client.post(
            "/v1/chat/completions", json=chat_body(model="fake-err_400_model_not_found")
        )
    assert first.status_code == config.status_code == 503
    _wait(lambda: len(state.webhooks) >= 2)
    time.sleep(0.2)
    assert len(state.webhooks) == 2  # account issue (deduplicated) + config error

    account, config_alert = state.webhooks
    assert account["msgtype"] == "text"
    content = account["text"]["content"]
    assert "upstream_account_issue" in content and first.headers["x-request-id"] in content
    assert "无权限" not in content  # no upstream text
    assert "upstream_config_error" in config_alert["text"]["content"]

    alerts = [r for r in access_logs._caplog.records if r.name == "gateway.alert"]
    assert len(alerts) == 3 and all(r.levelname == "ERROR" for r in alerts)
    assert webhook not in access_logs.all_text()


def test_failing_webhook_never_affects_requests(gateway_factory, access_logs: AccessLogs) -> None:
    webhook = f"http://127.0.0.1:{unused_port()}/hook?key=<API_KEY>"
    gateway = gateway_factory(alert_webhook_url=webhook)
    with gateway.client() as client:
        response = client.post("/v1/chat/completions", json=chat_body(model="fake-err_403_openai"))
    assert response.status_code == 503
    _wait(
        lambda: any(r.getMessage() == "alert_webhook_failed" for r in access_logs._caplog.records)
    )
    assert any(r.getMessage() == "alert_webhook_failed" for r in access_logs._caplog.records)
    assert "/hook" not in access_logs.all_text()


def test_no_webhook_configured(gateway_factory, fake_upstream: FakeUpstream) -> None:
    gateway = gateway_factory()
    with gateway.client() as client:
        client.post("/v1/chat/completions", json=chat_body(model="fake-err_403_openai"))
    time.sleep(0.2)
    assert fake_upstream.state.webhooks == []
