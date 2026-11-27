import json
import logging
import os
import secrets
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from app.config import ModelConfig, Settings
from app.core.logging import JsonFormatter
from app.main import create_app
from tests.fake_upstream.app import SCENARIOS, FakeUpstreamState, create_fake_upstream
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


@pytest.fixture(scope="session")
def fake_upstream() -> Iterator[FakeUpstream]:
    state = FakeUpstreamState()
    server = ServerThread(create_fake_upstream(state)).start()
    yield FakeUpstream(server.url, state)
    server.stop()


@pytest.fixture(autouse=True)
def _reset_fake_upstream(fake_upstream: FakeUpstream) -> None:
    fake_upstream.state.reset()


@dataclass
class Gateway:
    url: str
    settings: Settings

    @property
    def gateway_key(self) -> str:
        return self.settings.gateway_api_key.get_secret_value()

    @property
    def upstream_key(self) -> str:
        return self.settings.upstream_api_key.get_secret_value()

    def client(self, **kwargs: Any) -> httpx.Client:
        kwargs.setdefault("timeout", 10)
        return httpx.Client(
            base_url=self.url, headers={"Authorization": f"Bearer {self.gateway_key}"}, **kwargs
        )


def make_models(fake_url: str) -> list[ModelConfig]:
    """One public model per fake scenario (model "fake-<scenario>"); id == upstream_model."""

    def model(model_id: str, url: str) -> ModelConfig:
        return ModelConfig(id=model_id, upstream_url=url)

    models = [model(f"fake-{s}", f"{fake_url}/{s}/v1/chat/completions") for s in SCENARIOS]
    models.append(model("deepseek-v4.1-flash", f"{fake_url}/ok/v1/chat/completions"))
    models.append(
        model("fake-unreachable", f"http://127.0.0.1:{unused_port()}/v1/chat/completions")
    )
    return models


def make_settings(fake_url: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        # Random per run: these are throwaway test values, and tests assert they never leak.
        "upstream_api_key": f"upstream-test-{secrets.token_hex(12)}",
        "gateway_api_key": f"gateway-test-{secrets.token_hex(12)}",
        "models": make_models(fake_url),
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.fixture
def gateway_factory(fake_upstream: FakeUpstream) -> Iterator[Callable[..., Gateway]]:
    servers: list[ServerThread] = []

    def factory(**overrides: Any) -> Gateway:
        settings = make_settings(fake_upstream.url, **overrides)
        server = ServerThread(create_app(settings)).start()
        servers.append(server)
        return Gateway(server.url, settings)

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
