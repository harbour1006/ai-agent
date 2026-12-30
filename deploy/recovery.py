"""Offline maintenance backup. Never restore over a source or operator-supplied database."""

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from manage import BASES, HERE, Blocked, atomic, call, digest, private, require

INVENTORY = (HERE / "inventory.sql").read_text()


def watermark(sql):
    return hashlib.sha256(sql(INVENTORY).encode()).hexdigest()


def crypt(key, source, dest, decrypt=False):
    private(key)
    require(
        key.is_file()
        and 32 <= key.stat().st_size <= 513
        and re.fullmatch(rb"[!-~]{32,512}\n?", key.read_bytes()),
        "single line recovery secret required",
    )
    with tempfile.TemporaryDirectory() as home, key.open("rb") as secret:
        args = [
            "gpg",
            "--no-options",
            "--homedir",
            home,
            "--batch",
            "--pinentry-mode",
            "loopback",
            "--no-symkey-cache",
            "--passphrase-fd",
            "0",
            "--output",
            str(dest),
        ]
        args += ["--decrypt"] if decrypt else ["--cipher-algo", "AES256", "--symmetric"]
        proc = subprocess.run([*args, str(source)], stdin=secret, capture_output=True, timeout=90)
        require(proc.returncode == 0, "backup encryption or integrity check failed")


def execute(container, cmd, *, data=None, out=None):
    p = subprocess.run(
        ["docker", "exec", "-i", container, *cmd],
        input=data,
        stdout=out or subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={k: os.environ[k] for k in ("PATH", "HOME")},
        timeout=120,
    )
    require(not p.returncode, "database operation failed: " + cmd[0])
    return p.stdout


def verify_copy(site, base, meta):
    started = time.monotonic()
    token = secrets.token_hex(12)
    cid = call(
        "docker",
        "run",
        "-d",
        "--pull=never",
        "--network",
        "none",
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
        "--label",
        "opc.restore=" + token,
        "-e",
        "POSTGRES_HOST_AUTH_METHOD=trust",
        "-e",
        "POSTGRES_DB=restore_test",
        BASES["PG"],
        "postgres",
        "-c",
        "listen_addresses=127.0.0.1",
    )
    require(
        re.fullmatch("[a-f0-9]{64}", cid)
        and call("docker", "inspect", "--format", '{{index .Config.Labels "opc.restore"}}', cid)
        == token,
        "wrong restore container",
    )
    try:

        def sql(statement):
            return (
                execute(
                    cid,
                    [
                        "psql",
                        "-h",
                        "127.0.0.1",
                        "-XAtq",
                        "-v",
                        "ON_ERROR_STOP=1",
                        "-U",
                        "postgres",
                        "-d",
                        "restore_test",
                    ],
                    data=statement.encode(),
                )
                .decode()
                .strip()
            )

        for _ in range(50):
            try:
                cluster = sql("SELECT system_identifier FROM pg_control_system();")
                break
            except Blocked:
                time.sleep(0.25)
        else:
            raise Blocked("restore target unavailable")
        require(
            cluster != site.s["cluster"]
            and sql("SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace;")
            == "0",
            "wrong restore target",
        )
        execute(
            cid,
            [
                "pg_restore",
                "-U",
                "postgres",
                "-d",
                "restore_test",
                "-1",
                "--no-owner",
                "--no-privileges",
            ],
            data=(base / "database.dump").read_bytes(),
        )
        require(watermark(sql) == meta["watermark"], "restored data mismatch")
        print(
            "restore verified: 40 application tables + revision, triggers and balances",
            round(time.monotonic() - started, 2),
            "s",
        )
    finally:
        call("docker", "stop", cid)
        call("docker", "rm", cid)


def inventory(folder):
    result = {}
    for entry in sorted(folder.rglob("*")):
        require(not entry.is_symlink(), "unsafe backup link")
        if entry.is_dir():
            continue
        require(entry.is_file(), "unsupported backup file")
        result[entry.relative_to(folder).as_posix()] = digest(entry)
    return result


def seal(src, meta, key, partial, work):
    meta["files"] = inventory(src)
    atomic(src / "backup.json", json.dumps(meta))
    with tarfile.open(work / "backup.tar", "x") as tar:
        for path in [*meta["files"], "backup.json"]:
            tar.add(src / path, arcname=path, recursive=False)
    crypt(key, work / "backup.tar", partial)
    with partial.open("rb") as f:
        os.fsync(f.fileno())


def restore(site, archive, key, *, verified=None):
    private(archive)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        crypt(key, archive, work / "input.tar", True)
        dest = work / "restore"
        dest.mkdir()
        with tarfile.open(work / "input.tar", "r:") as tar:
            for member in tar:
                name = member.name
                require(
                    member.isfile()
                    and re.fullmatch(
                        r"database.dump|backup.json|journal/(?:owner|settlement\.jsonl)|inbox/[\w./-]+",
                        name,
                    )
                    and ".." not in Path(name).parts,
                    "invalid backup file",
                )
                path = dest / name
                path.parent.mkdir(exist_ok=True, parents=True)
                with path.open("xb") as output:
                    shutil.copyfileobj(tar.extractfile(member), output)
        meta = json.loads((dest / "backup.json").read_text())
        files = inventory(dest)
        del files["backup.json"]
        require(
            files == meta["files"]
            and {"database.dump", "journal/owner", "journal/settlement.jsonl"} <= files.keys(),
            "incomplete backup",
        )
        require(
            meta["revision"] == "0015"
            and all(
                meta[k] == site.s[k] for k in ("owner", "cluster", "oid", "engine", "directory")
            )
            and meta["binding"] == site.s["binding"]
            and (dest / "journal/owner").read_text() == site.s["owner"],
            "wrong backup binding",
        )
        verify_copy(site, dest, meta)
        if verified is not None:
            verified(dest)


def locations(site):
    key = Path(os.environ["OPC_RECOVERY_FILE"])
    second = Path(os.environ["OPC_SECOND"])
    for path in (key, second):
        private(path)
        require(not path.is_relative_to(site.root), "backup locations must be separate")
    require(
        second.is_dir()
        and not key.is_relative_to(second)
        and key.is_file()
        and 32 <= key.stat().st_size <= 513
        and re.fullmatch(rb"[!-~]{32,512}\n?", key.read_bytes())
        and not site.root.is_relative_to(second),
        "invalid recovery configuration",
    )
    return key, second


def backup(site, kind):
    key, second = locations(site)
    require(site.s["phase"] == "stopped" and site.maintenance.exists(), "stop first")
    site.verify_db()
    site.idle()
    require(not site.compose("ps", "-q", "api"), "application still running")
    local = site.root / "backups"
    local.mkdir(mode=0o700, exist_ok=True)
    other = second / site.s["owner"]
    other.mkdir(mode=0o700, exist_ok=True)
    for folder in (local, other):
        private(folder)
        require(shutil.disk_usage(folder).free > 1024**3, "not enough space")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    name = f"{stamp}-{kind}-{secrets.token_hex(4)}.gpg"
    meta = {
        k: site.s[k]
        for k in (
            "owner",
            "cluster",
            "oid",
            "api",
            "web",
            "image",
            "directory",
            "engine",
            "binding",
        )
    }
    meta.update(revision="0015", utc=stamp, watermark=watermark(site.sql))
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        src = work / "src"
        src.mkdir()
        for part in ("journal", "inbox"):
            shutil.copytree(site.path / part, src / part, symlinks=True)
        with (src / "database.dump").open("xb") as out:
            execute(
                site.inspect("db")["Id"],
                [
                    "pg_dump",
                    "-Fc",
                    "--no-owner",
                    "--no-privileges",
                    "-U",
                    "archiver",
                    "-d",
                    site.env["DB_NAME"],
                ],
                out=out,
            )
        partial = local / (name + ".partial")
        seal(src, meta, key, partial, work)
        copy = other / partial.name
        with partial.open("rb") as f, copy.open("xb") as output:
            shutil.copyfileobj(f, output)
            output.flush()
            os.fsync(output.fileno())
        require(digest(partial) == digest(copy), "copy failed")
        restore(site, copy, key)
        require(
            meta["watermark"] == watermark(site.sql)
            and all(inventory(src / p) == inventory(site.path / p) for p in ("journal", "inbox")),
            "source changed",
        )
        partial.rename(local / name)
        copy.rename(other / name)
    site.s["backup"] = name
    site.save("stopped")
    print("backup verified", name)
    return name
