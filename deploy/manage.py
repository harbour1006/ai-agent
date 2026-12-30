"""Single-host, restricted local installation. Never inherit Compose or application settings."""

import argparse
import fcntl
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from build import BASES, digest  # noqa: E402


class Blocked(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Blocked(reason)


def atomic(path, data):
    tmp = path.with_name("." + secrets.token_hex(12))
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private(path):
    require(
        path.is_absolute()
        and path == path.resolve()
        and path.stat().st_uid == os.getuid()
        and not path.stat().st_mode & 0o077,
        "private absolute path required",
    )


def call(*args, data=None, env=None, timeout=60):
    process = subprocess.run(
        args,
        env=env or {k: os.environ[k] for k in ("HOME", "PATH")},
        input=data,
        capture_output=True,
        timeout=timeout,
    )
    if process.returncode:
        raise Blocked(f"{args[0]} {args[1]} failed ({process.returncode})")
    return process.stdout.decode().strip()


def package(root, version):
    require(re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", version), "unknown version")
    folder = root / "packages" / version
    approved = root / "approved.json"
    private(approved)
    private(folder)
    manifest = folder / "release.json"
    require(
        not manifest.is_symlink()
        and digest(manifest) == json.loads(approved.read_text()).get(version),
        "unapproved manifest",
    )
    meta = json.loads(manifest.read_text())
    require(
        meta["version"] == version
        and meta["tool"] == 1
        and meta["revision"] == "0015"
        and meta["platform"] == "linux/amd64"
        and meta["bases"] == BASES
        and re.fullmatch("sha256:[0-9a-f]{64}", meta["image"]),
        "incompatible release",
    )
    inventory = {}
    for path in folder.rglob("*"):
        require(not path.is_symlink(), "unsafe release path")
        if path.is_dir() or path == manifest:
            continue
        name = path.relative_to(folder).as_posix()
        require(
            path.is_file()
            and re.fullmatch(r"api\.tar|web/(index\.html|assets/[a-zA-Z0-9_.-]+)", name),
            "unexpected file",
        )
        inventory[name] = digest(path)
    require(
        inventory == meta["files"] and {"web/index.html", "api.tar"} <= inventory.keys(),
        "package mismatch",
    )
    return folder, meta


class Site:
    def __init__(self, root):
        self.root = root
        self.path = root / "site"
        self.state = self.path / "state.json"
        self.maintenance = self.path / "control/maintenance"
        self.env = {k: os.environ[k] for k in ("HOME", "PATH")}
        self.env.update(BASES, LOCAL_USER=f"{os.getuid()}:{os.getgid()}")
        require(
            call("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
            == "unix:///var/run/docker.sock",
            "local docker required",
        )
        self.engine = call("docker", "info", "--format", "{{.ID}}")
        require(self.engine and os.getuid() != 0, "unprivileged local operator required")
        if self.path.exists():
            private(self.path)
            private(self.state)
            self.bind(json.loads(self.state.read_text()))

    def bind(self, state):
        self.s = state
        owner = state["owner"]
        require(
            re.fullmatch("opc8j[0-9a-f]{16}", owner)
            and state["directory"] == str(self.path)
            and state["engine"] == self.engine,
            "wrong environment",
        )
        self.env.update(
            OWNER=owner,
            API=state["image"],
            DB_NAME=owner + "_test",
            DB_OID=str(state["oid"]),
            HTTPS_PORT=str(state["port"]),
        )

    def save(self, phase):
        self.s["phase"] = phase
        atomic(self.state, json.dumps(self.s))

    def compose(self, *args, data=None):
        return call(
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "-p",
            self.s["owner"],
            "--project-directory",
            str(self.path),
            "-f",
            str(HERE / "compose.yaml"),
            *(["-f", str(HERE / "external.yaml")] if self.s.get("external") else []),
            *args,
            data=data,
            env=self.env,
        )

    def sql(self, statement):
        return self.compose(
            "exec",
            "-T",
            "db",
            "psql",
            "-XAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-d",
            self.env["DB_NAME"],
            data=statement.encode(),
        )

    def inspect(self, service):
        cid = self.compose("ps", "-aq", service)
        require(re.fullmatch("[a-f0-9]{12,64}", cid), "missing or multiple instances")
        item = json.loads(call("docker", "inspect", cid))[0]
        require(
            item["Config"]["Labels"]["opc.owner"] == self.s["owner"]
            and item["State"]["Running"]
            and not item["HostConfig"]["PortBindings"],
            "wrong or stopped service",
        )
        return item

    def runtime_config(self):
        names = ["runtime/dsn", "nginx.conf", "ca.crt", "journal/owner"]
        if self.s["external"]:
            names.extend(["runtime/ca.crt", "client/ca.crt", "client/pass"])
        result = {}
        for name in names:
            entry = self.path / name
            private(entry)
            result[name] = digest(entry)
        return result

    def verify_db(self):
        require(self.runtime_config() == self.s.get("binding"), "deployment configuration changed")
        db = self.inspect("db")
        require(db["Config"]["Image"] == BASES["PG"], "wrong database image")
        if not self.s["external"]:
            volumes = [
                m.get("Name")
                for m in db["Mounts"]
                if m["Destination"] == "/var/lib/postgresql/data"
            ]
            require(volumes == [self.s["owner"] + "_pgdata"], "wrong database volume")
            info = json.loads(call("docker", "volume", "inspect", volumes[0]))[0]
            require(info["Labels"].get("opc.owner") == self.s["owner"], "volume ownership mismatch")
        else:
            require(
                self.sql("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()") == "t",
                "provider TLS unavailable",
            )
        require(
            self.sql(
                "BEGIN READ ONLY; SELECT system_identifier FROM pg_control_system(); "
                "SELECT oid FROM pg_database WHERE datname=current_database(); COMMIT;"
            )
            == f"{self.s['cluster']}\n{self.s['oid']}",
            "wrong database",
        )
        require(
            self.sql(
                "BEGIN READ ONLY; SELECT version_num FROM alembic_version; "
                "SELECT count(*) FROM operating_scopes; "
                "SELECT count(*) FROM pg_tables WHERE schemaname='public'; COMMIT;"
            )
            == "0015\n0\n41",
            "incompatible database",
        )
        journal = self.path / "journal"
        private(journal)
        require(
            (journal / "owner").read_text() == self.s["owner"]
            and not (journal / "settlement.jsonl").is_symlink()
            and (journal / "settlement.jsonl").stat().st_size == 0,
            "unknown journal or pending work",
        )

    def prepare(self, version, port, *, dry_run=False):
        folder, meta = package(self.root, version)
        require(
            not self.path.exists() and not self.path.is_symlink() and 1024 <= port <= 65535,
            "target not empty or invalid port",
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
        require(shutil.disk_usage(self.root).free > 2 * 1024**3, "insufficient disk")
        provider = self.root / "provider"
        external = provider.exists()
        owner = "opc8j" + secrets.token_hex(8)
        if external:
            private(provider)
            private(provider / "binding.json")
            binding = json.loads((provider / "binding.json").read_text())
            owner = binding["owner"]
            require(
                re.fullmatch("opc8j[0-9a-f]{16}", owner) and binding["engine"] == self.engine,
                "untrusted provider",
            )
            network = json.loads(call("docker", "network", "inspect", owner + "_provider"))[0]
            require(
                network["Internal"]
                and network["Labels"].get("opc.provider") == owner
                and list(network["Containers"]) == [binding["cid"]],
                "wrong provider network",
            )
        self.bind(
            dict(
                owner=owner,
                directory=str(self.path),
                engine=self.engine,
                port=port,
                api=version,
                web=version,
                image=meta["image"],
                oid=0,
                external=external,
            )
        )
        for cmd in (("ps", "-a"), ("network", "ls"), ("volume", "ls")):
            require(
                not set(
                    call(
                        "docker",
                        *cmd,
                        "--filter",
                        "name=" + owner,
                        "--format",
                        "{{.Names}}" if cmd[0] == "ps" else "{{.Name}}",
                    ).splitlines()
                )
                - ({owner + "_provider"} if external and cmd[0] != "volume" else set()),
                "resource collision",
            )
        for image in [BASES["PG"], BASES["EDGE"], meta["image"]]:
            require(
                call("docker", "image", "inspect", "--format", "{{.Id}}", image)
                == image.split("@")[-1],
                "local image mismatch",
            )
        for tool in ("openssl", "gpg"):
            require(shutil.which(tool), "missing " + tool)
        if external:
            require(re.fullmatch("[0-9a-f]{64}", binding["cid"]), "invalid provider")
            info = call(
                "docker",
                "exec",
                binding["cid"],
                "psql",
                "-XAtq",
                "-U",
                "postgres",
                "-d",
                self.env["DB_NAME"],
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "BEGIN READ ONLY; SELECT system_identifier,oid FROM pg_control_system(),"
                "pg_database WHERE datname=current_database(); SELECT count(*) FROM pg_class "
                "WHERE relnamespace='public'::regnamespace; COMMIT;",
            )
            require(
                info == f"{binding['cluster']}|{binding['oid']}\n0", "not approved empty provider"
            )
        if dry_run:
            print("empty local target: release and environment preflight passed")
            return
        self.path.mkdir()
        for name in [
            "web/assets",
            "edge",
            "tls",
            "runtime",
            "migration",
            "control",
            "journal",
            "inbox",
        ]:
            (self.path / name).mkdir(parents=True)
        self.save("preparing")
        atomic(self.maintenance, "install")
        atomic(self.path / "journal/owner", owner)
        atomic(self.path / "journal/settlement.jsonl", "")
        atomic(
            self.path / "nginx.conf",
            (HERE / "nginx.conf").read_text().replace("__PORT__", str(port)),
        )
        from certs import issue

        if external:
            (self.path / "client").mkdir()
            for role in ("client", "runtime", "migration"):
                shutil.copyfile(provider / "ca.crt", self.path / role / "ca.crt")
            atomic(
                self.path / "client/pass",
                "pgexternal:5432:"
                + owner
                + "_test:postgres:"
                + (provider / "master").read_text()
                + "\n",
            )
        else:
            atomic(self.path / "master", secrets.token_hex(32))
            # Read-only file mount for the PG image's UID 70, inside a private 0700 root.
            (self.path / "master").chmod(0o444)
        issue(self.path, self.path / "tls")
        self.compose("config", "-q")
        self.save("creating-db")
        self.compose("up", "-d", "--no-build", "--pull", "never", "db")
        self.inspect("db")
        for _ in range(60):
            try:
                if self.sql("SELECT current_setting('listen_addresses')<>'';") == "t":
                    break
            except Blocked:
                pass
            time.sleep(0.5)
        else:
            raise Blocked("database unavailable")
        self.s["cluster"], self.s["oid"] = self.sql(
            "SELECT system_identifier FROM pg_control_system(); "
            "SELECT oid FROM pg_database WHERE datname=current_database();"
        ).splitlines()
        if external:
            require(
                (self.s["cluster"], self.s["oid"]) == (binding["cluster"], binding["oid"])
                and self.sql("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()") == "t",
                "wrong provider database",
            )
        require(
            self.sql(
                "BEGIN READ ONLY; SELECT count(*) FROM pg_class "
                "WHERE relnamespace='public'::regnamespace; COMMIT;"
            )
            == "0",
            "not an empty target",
        )
        host = "pgexternal" if external else "db"
        self.bind(self.s)
        self.save("initializing")
        for role, foldername in [
            ("migrator", "migration"),
            ("gateway", "runtime"),
            ("archiver", None),
        ]:
            secret = secrets.token_hex(32)
            self.sql(f"CREATE ROLE {role} LOGIN PASSWORD '{secret}';")
            if external and role == "archiver":
                with (self.path / "client/pass").open("a") as fp:
                    fp.write(f"pgexternal:5432:{owner}_test:archiver:{secret}\n")
            if foldername:
                atomic(
                    self.path / foldername / "dsn",
                    f"postgresql+asyncpg://{role}:{secret}@{host}:5432/{self.env['DB_NAME']}",
                )
        self.sql(
            "REVOKE CREATE ON SCHEMA public FROM PUBLIC; GRANT CREATE ON SCHEMA public TO migrator;"
        )
        self.compose("run", "--rm", "-T", "--no-deps", "init")
        self.sql(
            "GRANT SELECT ON ALL TABLES IN SCHEMA public TO gateway,archiver; "
            "GRANT INSERT, UPDATE ON tenants, users, user_sessions, user_invitations, "
            "admin_idempotency_records TO gateway; GRANT INSERT ON audit_events TO gateway; "
            "GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO gateway;"
        )
        self.s["binding"] = self.runtime_config()
        self.verify_db()
        self.frontend(folder, version)
        self.save("initialized")

    def frontend(self, folder, version):
        web = self.path / "web"
        for src in (folder / "web/assets").iterdir():
            dest = web / "assets" / src.name
            if dest.exists():
                require(digest(src) == digest(dest), "asset collision")
            else:
                shutil.copyfile(src, dest)
        target = web / version
        target.mkdir(exist_ok=True)
        atomic(target / "index.html", (folder / "web/index.html").read_text())
        link = web / secrets.token_hex(8)
        link.symlink_to(version)
        link.replace(web / "current")

    def install(self, version, port):
        if self.path.exists():
            require(
                self.s["phase"] == "ready"
                and self.s["api"] == self.s["web"] == version
                and self.s["port"] == port,
                "manual verification required",
            )
            return self.check()
        self.prepare(version, port)
        self.compose("up", "-d", "--no-build", "--pull", "never", "api", "edge")
        self.inspect("api")
        self.inspect("edge")
        self.wait_ready(self.open_relay())

    def open_relay(self):
        port = self.s["port"]
        process = subprocess.Popen(
            [sys.executable, "-I", HERE / "relay.py", str(port)],
            cwd=self.path,
            env={k: os.environ[k] for k in ("HOME", "PATH")},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        self.s["relay"] = process.pid
        return process

    def wait_ready(self, process=None):
        self.save("starting")
        for _ in range(50):
            require(not process or process.poll() is None, "relay unavailable")
            try:
                self.compose(
                    "exec",
                    "-T",
                    "api",
                    "python",
                    "-c",
                    "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=2)",
                )
                if (self.path / "edge/https.sock").is_socket():
                    break
            except Blocked:
                pass
            time.sleep(0.3)
        else:
            raise Blocked("startup timeout")
        self.check(maintenance=True)
        self.save("verifying")
        self.maintenance.unlink()
        try:
            self.check()
            self.save("ready")
        except BaseException:
            atomic(self.maintenance, "verification failed")
            raise

    def idle(self):
        # Restricted image has no exercise, callbacks, background recovery or CLI jobs.
        require(
            self.sql(
                "BEGIN READ ONLY; SELECT count(*) FROM balance_holds WHERE status='held'; "
                "SELECT count(*) FROM topup_orders; SELECT count(*) FROM pg_stat_activity "
                "WHERE datname=current_database() AND pid<>pg_backend_pid() "
                "AND (usename<>'gateway' OR state IS DISTINCT FROM 'idle'); COMMIT;"
            )
            == "0\n0\n0",
            "unresolved work or other database writer",
        )

    def stop(self):
        require(self.s["phase"] == "ready", "not ready")
        self.check()
        atomic(self.maintenance, "stop")
        self.save("draining")
        self.check(maintenance=True)
        container = self.inspect("api")["Id"]
        # No kill timeout: TERM makes Uvicorn wait for ASGI tasks, including disconnects.
        for _ in range(60):
            active = call(
                "docker",
                "exec",
                container,
                "python",
                "-c",
                "print(sum(line.split()[1].endswith(':1F40') and line.split()[3] not in "
                "('0A','06') for line in open('/proc/net/tcp').readlines()[1:]))",
            )
            if active == "0":
                break
            time.sleep(0.25)
        else:
            raise Blocked("drain timeout; maintenance retained")
        self.idle()
        call("docker", "kill", "--signal=TERM", container)
        require(call("docker", "wait", container, timeout=30) == "0", "unclean shutdown")
        self.verify_db()
        self.idle()
        self.save("stopped")

    def start(self):
        require(self.s["phase"] == "stopped" and self.maintenance.is_file(), "not safely stopped")
        self.verify_db()
        self.idle()
        _, meta = package(self.root, self.s["api"])
        require(meta["image"] == self.s["image"], "unexpected target image")
        require(not self.compose("ps", "-q", "api"), "another API is running")
        self.save("replacing")
        self.compose("up", "-d", "--no-deps", "--no-build", "--pull", "never", "api", "edge")
        relay = Path("/proc") / str(self.s["relay"])
        if (relay / "cwd").resolve() == self.path and b"relay.py" in (
            relay / "cmdline"
        ).read_bytes():
            self.wait_ready()
        else:
            self.wait_ready(self.open_relay())

    def switch(self, cmd, version, confirmation):
        from recovery import backup, locations

        self.check()
        require(self.s["phase"] == "ready", "not ready")
        if cmd == "rollback":
            version = version or self.s.get("previous")
            require(version and version == self.s.get("previous"), "no compatible prior release")
        require(version, "version required")
        folder, target = package(self.root, version)
        _, current = package(self.root, self.s["api"])
        front = cmd == "update-frontend"
        require(
            (current if front else target)["api"] in target["requires_api"]
            and "0015" in target["rollback"],
            "incompatible API or database",
        )
        if self.s["web"] == version and (front or self.s["api"] == version):
            return
        print(
            cmd,
            self.s["owner"],
            self.s["api"],
            self.s["web"],
            "->",
            version,
            "static only" if front else "maintenance + verified backup, no schema change",
        )
        require(confirmation == self.s["owner"] + ":" + version, "confirm --confirm OWNER:VERSION")
        if front:
            old = self.s["web"]
            before = self.inspect("api")["Id"]
            self.save("switching-web")
            try:
                self.frontend(folder, version)
                self.s["web"] = version
                self.check()
                require(self.inspect("api")["Id"] == before, "unexpected API replacement")
            except Exception:
                self.frontend(package(self.root, old)[0], old)
                self.s["web"] = old
                self.check()
                self.save("ready")
                raise
            self.save("ready")
            return
        locations(self)
        require(
            call("docker", "image", "inspect", "--format", "{{.Id}}", target["image"])
            == target["image"],
            "load approved image first",
        )
        self.stop()
        backup(self, "upgrade")
        self.save("switching")
        self.frontend(folder, version)
        self.s.update(previous=self.s["api"], api=version, web=version, image=target["image"])
        self.bind(self.s)
        self.save("stopped")
        self.start()
        self.check()

    def check(self, maintenance=False):
        _, meta = package(self.root, self.s["api"])
        folder, web = package(self.root, self.s["web"])
        require(
            meta["api"] in web["requires_api"] and self.inspect("api")["Image"] == meta["image"],
            "wrong application",
        )
        require(self.inspect("edge")["Config"]["Image"] == BASES["EDGE"], "wrong proxy image")
        self.verify_db()
        require(self.maintenance.exists() == maintenance, "maintenance state mismatch")
        for name, expected in web["files"].items():
            if name.startswith("web/assets/"):
                require(digest(self.path / name) == expected, "static asset mismatch")
        require(
            digest(self.path / "web/current/index.html") == digest(folder / "web/index.html"),
            "wrong web",
        )
        import http.client

        ctx = ssl.create_default_context(cafile=str(self.path / "ca.crt"))
        conn = http.client.HTTPSConnection("127.0.0.1", self.s["port"], context=ctx, timeout=4)
        try:
            conn.request("GET", "/")
            response = conn.getresponse()
            require(
                response.status == 200
                and response.read() == (folder / "web/index.html").read_bytes(),
                "unexpected frontend",
            )
            conn.request("GET", "/healthz")
            health = conn.getresponse()
            require(health.status == (503 if maintenance else 200), "health mismatch")
            data = json.loads(health.read())
            require("error" in data if maintenance else data == {"status": "ok"}, "health mismatch")
            for route, expected_status in (
                ("/api/auth/me", 401),
                ("/v1/models", 401),
                ("/mock", 404),
            ):
                conn.request("GET", route)
                result = conn.getresponse()
                expected = 503 if maintenance and route != "/mock" else expected_status
                require(
                    result.status == expected and "error" in json.loads(result.read()),
                    "boundary check failed",
                )
        finally:
            conn.close()
        print(
            "identity only", self.s["api"], self.s["web"], "maintenance" if maintenance else "ready"
        )


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    read_only = {"check", "status", "logs", "backups", "version"}
    commands = read_only | {
        "install",
        "start",
        "stop",
        "restart",
        "backup",
        "restore-check",
        "tick",
        "rotate-cert",
        "load",
    }
    switches = {"update", "update-frontend", "rollback"}
    parser.add_argument(
        "command", choices=sorted(commands | switches | {"bootstrap-platform", "first-admin-code"})
    )
    parser.add_argument("--confirm")
    parser.add_argument("--username")
    parser.add_argument("--email")
    parser.add_argument("--tenant")
    parser.add_argument("--revision", type=int)
    parser.add_argument("version", nargs="?")
    parser.add_argument("--port", type=int, default=18443)
    args = parser.parse_args()
    root = Path(os.environ["OPC_HOME"])
    private(root)
    fd = os.open(root, os.O_DIRECTORY)
    cmd = args.command
    fcntl.flock(fd, fcntl.LOCK_NB | (fcntl.LOCK_SH if cmd in read_only else fcntl.LOCK_EX))
    site = Site(root)
    if not site.path.exists() and cmd in ("check", "install"):
        from recovery import locations

        locations(site)
        require(args.version, "specify an approved version")
        if cmd == "check":
            return site.prepare(args.version, args.port, dry_run=True)
    if cmd not in ("install", "load"):
        require(site.path.exists(), "not installed")
    if cmd in read_only:
        if cmd == "backups":
            for archive in sorted((root / "backups").glob("*.gpg")):
                print(archive.name)
        elif cmd == "logs":
            for line in call(
                "docker", "logs", "--tail", "100", site.inspect("edge")["Id"]
            ).splitlines():
                if re.fullmatch(r"[1-5]\d\d \d+\.\d+ (?:-|\d{3})", line):
                    print(line)
        else:
            print(
                "owner",
                site.s["owner"],
                "expected revision 0015",
                "maintenance",
                site.maintenance.exists(),
            )
            print(
                site.s["phase"],
                "api",
                site.s["api"],
                "web",
                site.s["web"],
                "backup",
                site.s.get("backup", "none"),
            )
            site.check()
        return
    from datetime import UTC, datetime

    from recovery import backup, locations, restore

    change = os.environ.get("OPC_CHANGE", "")
    require(re.fullmatch("[a-zA-Z0-9_-]{1,48}", change), "OPC_CHANGE required")

    def record(result):
        with (root / "operations.jsonl").open("a") as log:
            log.write(
                json.dumps(
                    {
                        "utc": datetime.now(UTC).isoformat(),
                        "uid": os.getuid(),
                        "change": change,
                        "command": cmd,
                        "result": result,
                        "state": {
                            k: v
                            for k, v in getattr(site, "s", {}).items()
                            if k in ("owner", "api", "web", "phase", "backup")
                        },
                    }
                )
                + "\n"
            )
            log.flush()
            os.fsync(log.fileno())

    record("begin")
    try:
        if cmd == "install":
            require(args.version, "version required")
            site.install(args.version, args.port)
        elif cmd == "load":
            import tarfile

            require(args.version, "version required")
            folder, meta = package(root, args.version)
            image = folder / "api.tar"
            with tarfile.open(image, "r:") as tar:
                (descriptor,) = json.load(tar.extractfile("index.json"))["manifests"]
                (legacy,) = json.load(tar.extractfile("manifest.json"))
                require(
                    descriptor["digest"] == meta["image"]
                    and not legacy.get("RepoTags")
                    and not descriptor.get("annotations", {}).get(
                        "org.opencontainers.image.ref.name"
                    ),
                    "requires a single untagged approved image",
                )
            call("docker", "image", "load", "--input", image)
            require(
                call("docker", "image", "inspect", "--format", "{{.Id}}", meta["image"])
                == meta["image"],
                "wrong imported image",
            )
        elif cmd == "tick":
            from monitor import scheduled

            scheduled(site)
        elif cmd == "rotate-cert":
            from certs import rotate

            rotate(site)
        elif cmd in switches:
            site.switch(cmd, args.version, args.confirm)
        elif cmd in ("bootstrap-platform", "first-admin-code"):
            site.check()
            require(
                args.username and args.email and sys.stdin.isatty() and sys.stdout.isatty(),
                "interactive terminal required",
            )
            options = ["--username", args.username, "--email", args.email, "--operator", change]
            if cmd == "first-admin-code":
                require(args.tenant and args.revision, "recipient verification required")
                options.extend(["--tenant", args.tenant, "--revision", str(args.revision)])
            subprocess.run(
                [
                    "docker",
                    "exec",
                    "-it",
                    site.inspect("api")["Id"],
                    "python",
                    "entry.py",
                    "user",
                    cmd,
                    *options,
                ],
                check=True,
                env=site.env,
            )
        elif cmd == "restore-check":
            name = args.version or site.s.get("backup", "")
            require(re.fullmatch(r"[0-9TZ]+-[a-z]+-[0-9a-f]{8}\.gpg", name), "invalid backup")
            restore(site, root / "backups" / name, Path(os.environ["OPC_RECOVERY_FILE"]))
        else:
            if cmd == "backup":
                locations(site)
            if cmd != "start":
                site.stop()
            if cmd == "backup":
                backup(site, "manual")
            if cmd != "stop":
                site.start()
                site.check()
    except BaseException:
        record(1)
        if cmd in {"backup", "restore-check", "update", "rollback"}:
            from monitor import notify

            state = site.path / "alerts.json"
            active = set(json.loads(state.read_text())) if state.exists() else set()
            notify(site, active | {cmd + "_failed"})
        raise
    record(0)


if __name__ == "__main__":
    sys.modules["manage"] = sys.modules[__name__]
    try:
        main()
    except Blocked as e:
        raise SystemExit(str(e)) from None
    except Exception as e:
        raise SystemExit(f"blocked: {type(e).__name__}") from None
