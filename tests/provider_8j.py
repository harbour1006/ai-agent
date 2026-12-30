"""Provision a new disposable external PG simulator only, never shipped in the image."""

import json
import os
import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
from certs import issue  # noqa: E402
from manage import BASES, Blocked, Site, atomic, call, private, require  # noqa: E402


def provision(root):
    private(root)
    require(not (root / "site").exists(), "new target required")
    site = Site(root)
    provider = root / "provider"
    provider.mkdir()
    tls = provider / "tls"
    tls.mkdir()
    issue(provider, tls, "DNS:pgexternal")
    for path in tls.iterdir():
        path.chmod(0o444)
    tls.chmod(0o755)
    owner = "opc8j" + secrets.token_hex(8)
    network = owner + "_provider"
    db = owner + "_test"
    label = "opc.provider=" + owner
    password = secrets.token_hex(32)
    atomic(provider / "master", password)
    (provider / "master").chmod(0o444)
    call("docker", "network", "create", "--internal", "--label", label, network)
    cid = call(
        "docker",
        "run",
        "-d",
        "--pull=never",
        "--name",
        network,
        "--label",
        label,
        "--network",
        network,
        "--network-alias",
        "pgexternal",
        "--user",
        "70:70",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/var/lib/postgresql/data:uid=70,gid=70",
        "--tmpfs",
        "/var/run/postgresql:uid=70,gid=70",
        "--tmpfs",
        "/tmp",
        "-v",
        f"{tls}:/source:ro",
        "-v",
        f"{provider}/master:/master:ro",
        "-e",
        "POSTGRES_PASSWORD_FILE=/master",
        "-e",
        f"POSTGRES_DB={db}",
        "--entrypoint",
        "sh",
        BASES["PG"],
        "-ec",
        "cp /source/server.key /tmp/key; chmod 600 /tmp/key; "
        "exec docker-entrypoint.sh postgres -c ssl=on -c ssl_cert_file=/source/server.crt "
        "-c ssl_key_file=/tmp/key -c log_min_error_statement=panic",
    )
    for _ in range(40):
        try:
            info = call(
                "docker",
                "exec",
                cid,
                "psql",
                "-XAtq",
                "-U",
                "postgres",
                "-d",
                db,
                "-c",
                "SELECT system_identifier,oid FROM pg_control_system(),pg_database "
                "WHERE datname=current_database() AND current_setting('listen_addresses')<>''",
            )
            if info:
                break
        except Blocked:
            pass
        time.sleep(0.3)
    else:
        raise RuntimeError("provider not ready")
    cluster, oid = info.split("|")
    atomic(
        provider / "binding.json",
        json.dumps(dict(owner=owner, engine=site.engine, cluster=cluster, oid=oid, cid=cid)),
    )
    print("isolated provider ready", owner)


if __name__ == "__main__":
    os.umask(0o077)
    provision(Path(os.environ["OPC_HOME"]))
