"""Manual smoke test against the real MoMA upstream. Skipped unless RUN_LIVE_TESTS=1.

Requires UPSTREAM_API_KEY in the environment; each call asks for a handful of tokens.
"""

import os
import secrets

import openai
import pytest

from app.config import Settings
from app.main import create_app
from tests.servers import ServerThread

pytestmark = pytest.mark.live


@pytest.fixture
def live_gateway():
    key = f"live-{secrets.token_hex(12)}"
    settings = Settings(gateway_api_key=key, _env_file=None)  # upstream key from the environment
    server = ServerThread(create_app(settings)).start()
    yield server.url, key
    server.stop()


def test_live_sdk_round_trip(live_gateway) -> None:
    assert os.environ.get("UPSTREAM_API_KEY"), "UPSTREAM_API_KEY must be set"
    url, key = live_gateway
    client = openai.OpenAI(base_url=f"{url}/v1", api_key=key, max_retries=0)
    model = os.environ.get("LIVE_MODEL", "deepseek-v4.1-flash")
    messages = [{"role": "user", "content": "1+1=?"}]

    completion = client.chat.completions.create(model=model, messages=messages, max_tokens=16)
    assert completion.usage is not None

    chunks = list(
        client.chat.completions.create(model=model, messages=messages, max_tokens=16, stream=True)
    )
    assert chunks
    assert chunks[-1].usage is not None
