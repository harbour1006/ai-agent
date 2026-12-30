"""Only fresh local release environments; no credentials echoed or saved."""

import json
import os
import pty
import secrets
import select
import ssl
import subprocess
import time
from pathlib import Path

import httpx


def terminal(args, steps):
    master, slave = pty.openpty()
    try:
        with subprocess.Popen(
            ["./deploy.sh", *args], stdin=slave, stdout=slave, stderr=slave
        ) as proc:
            os.close(slave)
            stream = b""
            deadline = time.monotonic() + 40
            try:
                while time.monotonic() < deadline:
                    if select.select([master], [], [], 0.2)[0]:
                        try:
                            chunk = os.read(master, 4096)
                        except OSError:
                            break
                        if not chunk:
                            break
                        stream += chunk
                        if steps and steps[0][0] in stream:
                            _, value = steps.pop(0)
                            os.write(master, value + b"\n")
                            stream = b""
                assert proc.wait(timeout=2) == 0 and not steps
            finally:
                if proc.poll() is None:
                    proc.terminate()
            return stream
    finally:
        os.close(master)


def run():
    root = Path(os.environ["OPC_HOME"]) / "site"
    site = json.loads((root / "state.json").read_text())
    assert site["directory"] == str(root) and site["phase"] == "ready"
    origin = f"https://127.0.0.1:{site['port']}"
    password = secrets.token_urlsafe(32).encode()
    terminal(
        ["bootstrap-platform", "--username", "testplatform", "--email", "testplatform@example.org"],
        [(b"New password:", password), (b"Confirm new password:", password)],
    )
    with httpx.Client(
        base_url=origin,
        trust_env=False,
        verify=ssl.create_default_context(cafile=str(root / "ca.crt")),
    ) as client:
        csrf = client.get("/api/auth/csrf").json()["csrf_token"]
        headers = {"Origin": origin, "X-CSRF-Token": csrf}
        body = {"login": "testplatform", "password": password.decode()}
        assert (
            client.post(
                "/api/auth/login", headers=dict(headers, Origin="https://invalid.test"), json=body
            ).status_code
            == 403
        )
        response = client.post("/api/auth/login", headers=headers, json=body)
        assert response.status_code == 200, response.status_code
        assert "secure" in response.headers["set-cookie"].lower()
        assert client.get("/api/auth/me").json()["role"] == "platform_admin"
        assert client.get("/api/admin/funds").status_code == 403
        assert client.get("/api/console/workspace").status_code == 403

        def command(path, **kwargs):
            result = client.post(
                "/api/platform/tenants" + path,
                headers={**headers, "Idempotency-Key": secrets.token_hex(16)},
                json=dict(confirmed=True, reason="local rehearsal", **kwargs),
            )
            assert result.is_success, result.status_code
            return result.json()

        tenant = command("", code="north", name="北方演示")
        base = "/" + tenant["id"]
        active = command(base + "/enable", revision=tenant["revision"])
        invitation = command(
            base + "/first-admin-invitations",
            revision=active["revision"],
            username="north",
            email="north@example.org",
            display_name="北方管理员",
        )
        assert invitation["link"].startswith(origin + "/activate#token=")
        recipient = secrets.token_urlsafe(32)
        body = {"token": invitation["link"].split("#token=")[1], "password": recipient}
        assert not client.post("/api/auth/activate", headers=headers, json=body).is_success
        code = (
            terminal(
                [
                    "first-admin-code",
                    "--username",
                    "north",
                    "--tenant",
                    "north",
                    "--email",
                    "north@example.org",
                    "--revision",
                    str(invitation["revision"]),
                ],
                [("确认: ".encode(), b"north/north")],
            )
            .split()[-1]
            .decode()
        )
        assert len(code) == 32
        assert client.post(
            "/api/auth/activate", headers=headers, json=dict(body, activation_code=code)
        ).is_success
        assert client.post("/api/auth/logout", headers=headers).is_success
        assert client.get("/api/auth/me").status_code == 401
    print("HTTPS bootstrap, CSRF, login, domain rejection, logout passed")


if __name__ == "__main__":
    run()
