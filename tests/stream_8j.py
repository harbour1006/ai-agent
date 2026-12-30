"""Explicit-only local Nginx -> loopback EF test; never part of a release image."""

import asyncio
import json
import os
import ssl
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

from tests.conftest import chat_body
from tests.test_mt_d import CHAT, MODEL
from tests.test_mt_e import database_url as database_url
from tests.test_mt_e import ef as ef
from tests.test_mt_e import order, pay

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
from certs import issue  # noqa: E402
from manage import BASES, HERE, Site, call, package, private  # noqa: E402
from relay import copy  # noqa: E402


@pytest.fixture
def proxy(ef):
    gw = ef[0]
    root = Path(os.environ["OPC_STREAM_HOME"])
    private(root)
    assert not (root / "site").exists()
    site = Site(root)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)
        site.path = path
        (path / "web/assets").mkdir(parents=True)
        for name in ("edge", "control", "tls"):
            (path / name).mkdir()
        issue(path, path / "tls")
        initial = os.environ["OPC_INITIAL"]
        site.frontend(package(root, initial)[0], initial)
        conf = (
            (HERE / "nginx.conf")
            .read_text()
            .replace("__PORT__", "18443")
            .replace("proxy_pass http://$service;", "proxy_pass http://unix:/run/edge/gw.sock;")
        )
        (path / "nginx.conf").write_text(conf)

        async def bridge(reader, writer):
            upstream, peer = await asyncio.open_connection("127.0.0.1", gw.server.port)
            jobs = [
                asyncio.create_task(copy(reader, peer)),
                asyncio.create_task(copy(upstream, writer)),
            ]
            try:
                await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for job in jobs:
                    job.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)
                writer.close()
                peer.close()

        async def start():
            return await asyncio.start_unix_server(bridge, path=path / "edge/gw.sock")

        server = gw.server.call(start())
        mounts = []
        for name, dest in [
            ("control", "/control:ro"),
            ("web", "/web:ro"),
            ("tls", "/tls:ro"),
            ("edge", "/run/edge"),
            ("nginx.conf", "/etc/nginx/nginx.conf:ro"),
        ]:
            mounts.extend(["-v", f"{path / name}:{dest}"])
        cid = call(
            "docker",
            "run",
            "-d",
            "--rm",
            "--pull=never",
            "--read-only",
            "--network",
            "none",
            "--tmpfs",
            "/tmp",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            *mounts,
            "--entrypoint",
            "nginx",
            BASES["EDGE"],
            "-g",
            "daemon off;",
        )
        try:
            sock = path / "edge/https.sock"
            for _ in range(100):
                if sock.is_socket():
                    break
                time.sleep(0.05)
            ctx = ssl.create_default_context(cafile=str(path / "ca.crt"))
            with httpx.Client(
                base_url="https://127.0.0.1:18443",
                transport=httpx.HTTPTransport(uds=str(sock), verify=ctx),
                timeout=8,
            ) as client:
                for header in (
                    "Host",
                    "Forwarded",
                    "X-Real-IP",
                    "X-Forwarded-For",
                    "X-Forwarded-Host",
                    "X-Forwarded-Proto",
                    "X-Forwarded-Port",
                    "X-Forwarded-Prefix",
                ):
                    denied = client.get("/api/auth/me", headers={header: "invalid.test"})
                    assert denied.status_code == 400 and "error" in denied.json()
                yield site, client
        finally:
            call("docker", "stop", cid)

            async def stop():
                server.close()
                await server.wait_closed()

            gw.server.call(stop())


@pytest.mark.parametrize(
    "ef",
    ["captured_stream_a", "captured_stream_d", "gated_stream", "slow_stream", "idle_stream"],
    indirect=True,
)
def test_tls_stream(proxy, ef, db, fake_upstream, request):
    site, client = proxy
    scenario = request.node.callspec.params["ef"]
    gw = ef[0]
    pay(ef[6], order(ef[6]))
    state = fake_upstream.state
    if scenario == "idle_stream":
        gw.settings.stream_idle_timeout = 0.3
    before = len(state.requests)
    with client.stream(
        "POST",
        CHAT,
        json=chat_body(MODEL, stream=True),
        headers={"Authorization": "Bearer " + ef[13]},
    ) as response:
        assert response.status_code == 200
        events = (line[6:] for line in response.iter_lines() if line.startswith("data: "))
        first = next(events)
        assert "choices" in json.loads(first)
        if scenario == "gated_stream":
            assert not state.finished.is_set()
            target = os.environ["OPC_NEXT"]
            assert target != os.environ["OPC_INITIAL"]
            site.frontend(package(site.root, target)[0], target)
            assert f"release {target}" in client.get("/").text
            (site.path / "control/maintenance").touch()
            assert client.post(CHAT).status_code == 503
            assert client.post("/api/auth/login").status_code == 503
            state.gate.set()
        if scenario != "slow_stream":
            frames = [first, *events]
            assert frames.pop() == "[DONE]"
            values = [json.loads(x) for x in frames]
            if scenario == "idle_stream":
                assert "error" in values[-1]
            else:
                usage = [v["usage"] for v in values if v.get("usage")]
                if scenario == "captured_stream_d":
                    assert len(usage) == 1 and values[-1]["choices"] == []
                elif scenario == "captured_stream_a":
                    assert len(usage) > 1
    if scenario == "slow_stream":
        assert state.cancelled.wait(4)
    (row,) = db.wait_records(1)
    assert len(state.requests) == before + 1 and db.balance(ef[10]).reserved_micro == 0
    if scenario == "idle_stream":
        assert row.amount == 0 and row.needs_reconcile
    elif scenario == "slow_stream":
        assert row.needs_reconcile
    else:
        assert row.completion_tokens == usage[-1]["completion_tokens"]
        if scenario.startswith("captured"):
            assert row.amount * 1000000 == (711 if scenario.endswith("_a") else 723)
