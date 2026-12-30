"""Ephemeral test CA only. Never change the system trust store."""

import subprocess
from pathlib import Path


def issue(root: Path, output: Path, san="IP:127.0.0.1"):
    def openssl(*args):
        subprocess.run(["openssl", *args], capture_output=True, check=True)

    ca = root / "ca.crt"
    key = root / "ca.key"
    if not ca.exists():
        openssl(
            "req",
            "-x509",
            "-newkey",
            "rsa:3072",
            "-nodes",
            "-days",
            "90",
            "-subj",
            "/CN=Local rehearsal CA",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-keyout",
            key,
            "-out",
            ca,
        )
    ext = output / "ext"
    ext.write_text(
        f"basicConstraints=critical,CA:FALSE\nsubjectAltName={san}\nextendedKeyUsage=serverAuth\n"
    )
    openssl(
        "req",
        "-new",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-subj",
        "/CN=local",
        "-keyout",
        output / "server.key",
        "-out",
        output / "request",
    )
    openssl(
        "x509",
        "-req",
        "-in",
        output / "request",
        "-CA",
        ca,
        "-CAkey",
        key,
        "-CAcreateserial",
        "-days",
        "14",
        "-extfile",
        ext,
        "-out",
        output / "server.crt",
    )
    openssl("verify", "-CAfile", ca, "-purpose", "sslserver", output / "server.crt")
    ext.unlink()
    (output / "request").unlink()


def rotate(site):
    import socket
    import ssl
    import tempfile
    import time

    from manage import atomic, require

    site.check()
    tls = site.path / "tls"
    old = {name: (tls / name).read_text() for name in ("server.crt", "server.key")}
    with tempfile.TemporaryDirectory(dir=site.path) as tmp:
        issue(site.path, Path(tmp))
        fresh = {name: (Path(tmp) / name).read_text() for name in old}

    def reload(pair):
        for name, text in pair.items():
            atomic(tls / name, text)
        site.compose("exec", "-T", "edge", "nginx", "-t")
        site.compose("exec", "-T", "edge", "nginx", "-s", "reload")
        context = ssl.create_default_context(cafile=str(site.path / "ca.crt"))
        for _ in range(30):
            with (
                socket.create_connection(("127.0.0.1", site.s["port"]), timeout=3) as tcp,
                context.wrap_socket(tcp, server_hostname="127.0.0.1") as conn,
            ):
                if conn.getpeercert(True) == ssl.PEM_cert_to_DER_cert(pair["server.crt"]):
                    return
            time.sleep(0.1)
        require(False, "certificate did not change")

    try:
        reload(fresh)
        site.check()
    except Exception:
        reload(old)
        raise
