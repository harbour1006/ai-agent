"""Key format, storage, no plaintext anywhere, last_used_at, and the gwctl CLI."""

import asyncio
import re
import time
import uuid

import pytest

from app.core.keys import generate_key, hash_key
from scripts.gwctl import main_async
from tests.conftest import AccessLogs, Db, FakeUpstream, Gateway, chat_body

KEY_RE = re.compile(r"^gw-[A-Za-z0-9_-]{32}$")


def test_key_format() -> None:
    keys = [generate_key() for _ in range(200)]
    assert len({k.plaintext for k in keys}) == 200
    for key in keys:
        assert KEY_RE.match(key.plaintext)
        assert key.prefix == key.plaintext[:8] and key.prefix.startswith("gw-")
        assert key.last4 == key.plaintext[-4:]
        assert key.key_hash == hash_key(key.plaintext) and len(key.key_hash) == 64


def test_plaintext_never_in_database_logs_or_responses(
    gateway: Gateway, db: Db, access_logs: AccessLogs
) -> None:
    key = db.issue_key()
    with gateway.client(key.plaintext) as client:
        responses = [
            client.post("/v1/chat/completions", json=chat_body()),
            client.post("/v1/chat/completions", json=chat_body(stream=True)),
            client.post("/v1/chat/completions", json=chat_body(model="fake-err_403_openai")),
            client.post("/v1/chat/completions", json=chat_body(model="no-such-model")),
            client.get("/v1/models"),
        ]
    with gateway.client(key.plaintext[:-1] + "x") as client:  # a near miss
        responses.append(client.post("/v1/chat/completions", json=chat_body()))
    db.revoke(key.key_id)
    with gateway.client(key.plaintext) as client:
        responses.append(client.post("/v1/chat/completions", json=chat_body()))
    access_logs.wait(responses[1].headers["x-request-id"])

    stored = db.dump_text()
    assert hash_key(key.plaintext) in stored  # the hash is what we keep...
    for secret in (key.plaintext, key.plaintext[3:], gateway.gateway_key):
        assert secret not in stored  # ...never the key itself
        assert secret not in access_logs.all_text()
        for response in responses:
            assert secret not in response.text and secret not in str(response.headers)


def test_last_used_at_is_throttled(gateway_factory, db: Db) -> None:
    gateway = gateway_factory(last_used_update_interval_seconds=3600)

    def last_used():  # noqa: ANN202
        [row] = [k for k in db.run(lambda repo: repo.list_keys()) if k.id == gateway.key.key_id]
        return row.last_used_at

    assert last_used() is None
    with gateway.client() as client:
        assert client.post("/v1/chat/completions", json=chat_body()).status_code == 200
        first = last_used()
        assert first is not None
        time.sleep(0.05)
        assert client.post("/v1/chat/completions", json=chat_body()).status_code == 200
    assert last_used() == first  # not rewritten within the interval


def _gwctl(capsys: pytest.CaptureFixture[str], db: Db, *argv: str) -> tuple[int, str]:
    """Returns (exit code, stdout + stderr). stdout comes first; the plaintext key is its end."""
    if argv[0] in ("customer", "key") and argv[1] != "list":
        argv = (*argv, "--operator", "alice")
    code = asyncio.run(main_async(["--tenant", "test-self", *argv], database_url=db.url))
    out = capsys.readouterr()
    return code, out.out + "\n--stderr--\n" + out.err


def test_gwctl_lifecycle(
    gateway: Gateway, db: Db, fake_upstream: FakeUpstream, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _gwctl(capsys, db, "customer", "create", "--name", "Acme")
    assert code == 0
    customer_id = re.search(r"customer created: (\S+)", out).group(1)  # type: ignore[union-attr]

    code, out = _gwctl(
        capsys, db, "key", "issue", "--customer", customer_id, "--name", "prod",
        "--models", "deepseek-v4.1-flash,not-configured", "--rpm", "7",
    )  # fmt: skip
    assert code == 0
    assert "warning: not in config/models.yaml: not-configured" in out
    plaintext = out.split("\n--stderr--\n")[0].strip().splitlines()[-1]
    assert KEY_RE.match(plaintext)
    key_id = out.split()[0]

    code, listing = _gwctl(capsys, db, "key", "list", "--customer", customer_id)
    assert plaintext not in listing  # only prefix…last4
    assert f"{plaintext[:8]}…{plaintext[-4:]}" in listing and "rpm=7" in listing

    with gateway.client(plaintext) as client:
        # A new customer starts at 0: refused until credited (stage 4).
        assert client.post("/v1/chat/completions", json=chat_body()).status_code == 402
        code, out = _gwctl(
            capsys, db, "balance", "credit", "--customer", customer_id, "--amount", "10",
            "--reason", "test top-up", "--operator", "pytest",
        )  # fmt: skip
        assert code == 0 and "credit" in out and "balance=10.000000" in out
        assert client.post("/v1/chat/completions", json=chat_body()).status_code == 200
        assert (
            client.post("/v1/chat/completions", json=chat_body(model="fake-ok")).status_code == 403
        )

        code, out = _gwctl(
            capsys, db, "key", "update", key_id, "--models", "*", "--concurrency", "9"
        )
        assert code == 0 and "concurrency=9" in out
        assert (
            client.post("/v1/chat/completions", json=chat_body(model="fake-ok")).status_code == 200
        )

        _gwctl(capsys, db, "customer", "disable", customer_id)
        assert client.post("/v1/chat/completions", json=chat_body()).status_code == 401
        _gwctl(capsys, db, "customer", "enable", customer_id)
        assert client.post("/v1/chat/completions", json=chat_body()).status_code == 200

        code, out = _gwctl(capsys, db, "key", "revoke", key_id)
        assert code == 0
        assert client.post("/v1/chat/completions", json=chat_body()).status_code == 401  # at once

    code, out = _gwctl(capsys, db, "key", "revoke", str(uuid.uuid4()))
    assert code == 1 and "not found" in out
