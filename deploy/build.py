"""Build only from locked local inputs; keep the approval digest outside the package."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASES = {
    "PYTHON": "python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2",
    "NODE": "node@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202",
    "EDGE": "nginx@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce",
    "PG": "postgres@sha256:f2f98726820d0342055351c6e9d36e705f5bfffb3dd53ff556325114b08afb6d",
}


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def layout(run, work, key):
    """Only pass verified OCI blobs. Do not resolve FROM via registry, even on cache miss."""
    import tarfile

    directory = work / key
    directory.mkdir()
    archive = work / (key + ".tar")
    run("docker", "image", "save", "-o", str(archive), BASES[key])
    with tarfile.open(archive) as tar:
        for member in tar:
            if not member.isfile() or not re.fullmatch(
                r"index\.json|oci-layout|blobs/sha256/[a-f0-9]{64}", member.name
            ):
                continue
            dest = directory / member.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as output:
                shutil.copyfileobj(tar.extractfile(member), output)
            if member.name.startswith("blobs/") and digest(dest) != dest.name:
                raise SystemExit("invalid OCI blob")
    pin = BASES[key].split("@")[1]
    if not (directory / "blobs/sha256" / pin.removeprefix("sha256:")).is_file():
        raise SystemExit("missing pinned OCI index")
    return f"oci-layout://{directory}@{pin}"


def build(version, out):
    os.umask(0o022)  # outer work and release directories are private
    if not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", version):
        raise SystemExit("expected numeric release x.y.z")
    target = out.resolve() / version
    target.mkdir(mode=0o700)
    env = {k: os.environ[k] for k in ("HOME", "PATH")}

    def run(*cmd, cwd=ROOT):
        return subprocess.run(
            cmd, cwd=cwd, env=env, check=True, stdout=subprocess.PIPE, text=True
        ).stdout.strip()

    if (
        run("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
        != "unix:///var/run/docker.sock"
    ):
        raise SystemExit("local docker required")
    for image in BASES.values():
        if (
            run("docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image)
            != "linux/amd64"
        ):
            raise SystemExit("missing local amd64 image")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        ctx = work / "context"
        files = [
            "pyproject.toml",
            "uv.lock",
            "alembic.ini",
            "app/api/checkout.html",  # imported by topups; mock routes stay unmounted
            "scripts/__init__.py",
            "scripts/gwctl.py",
            "scripts/operations.py",
            "scripts/reports.py",
            "scripts/identity.py",
            "frontend/package.json",
            "frontend/pnpm-lock.yaml",
            "frontend/index.html",
            "frontend/vite.config.ts",
            "frontend/tsconfig.json",
            "deploy/Dockerfile",
            "deploy/entry.py",
            "deploy/build.py",
        ]
        files.extend(
            x
            for x in run("git", "ls-files", "app", "frontend/src").splitlines()
            if x.endswith((".py", ".tsx", ".ts", ".css", ".svg"))
            and ".test." not in x
            and not set(Path(x).parts) & {"fixtures", "tests", "__tests__", "captures", "e2e"}
            and not any(part.startswith(".") for part in Path(x).parts)
        )
        source = hashlib.sha256()
        for name in sorted(files):
            src = ROOT / name
            if src.is_symlink() or not src.resolve().is_relative_to(ROOT) or not src.is_file():
                raise SystemExit("unsafe build input")
            source.update(name.encode() + b"\0" + src.read_bytes())
            if name == "deploy/build.py":
                continue
            dest = (
                work / name
                if name in ("uv.lock", "pyproject.toml")
                else ctx / name.removeprefix("deploy/")
            )
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        run("uv", "sync", "--offline", "--frozen", "--no-dev", cwd=work)
        shutil.copytree(
            work / ".venv/lib/python3.12/site-packages",
            ctx / "packages",
            ignore=shutil.ignore_patterns(
                "__pycache__", "*.pyc", "_virtualenv*", "tests", "test_*"
            ),
        )
        run(
            "npx",
            "--offline",
            "pnpm@10.15.1",
            "install",
            "--frozen-lockfile",
            "--offline",
            "--ignore-scripts",
            cwd=ctx / "frontend",
        )
        for path in ctx.rglob("*"):
            if path.is_symlink() and not path.resolve().is_relative_to(ctx):
                raise SystemExit("escaping dependency link")
        args = [
            "docker",
            "buildx",
            "build",
            "--builder",
            "default",
            "--network=none",
            "--pull=false",
            "--provenance=false",
            "--platform=linux/amd64",
        ]
        for key in ("NODE", "PYTHON"):
            name = "local" + key.lower()
            args.extend(
                [
                    "--build-context",
                    name + "=" + layout(run, work, key),
                    "--build-arg",
                    key + "=" + name,
                ]
            )
        run(*args, "--target", "static", "--output", f"type=local,dest={target}/web", ".", cwd=ctx)
        run(
            *args,
            "--target",
            "api",
            "--label",
            f"opc.version={version}",
            "--metadata-file",
            str(work / "meta.json"),
            "--load",
            ".",
            cwd=ctx,
        )
        metadata = json.loads((work / "meta.json").read_text())
        image = metadata["containerimage.digest"]
        if run("docker", "image", "inspect", "--format", "{{.Id}}", image) != image:
            raise SystemExit("local manifest mismatch")
        run("docker", "image", "save", "-o", str(target / "api.tar"), image)
        # A visible build identifier independent of business assets and the API image.
        with (target / "web/index.html").open("a") as index:
            index.write(f"<!-- release {version} -->\n")
        manifest = {
            "version": version,
            "source": source.hexdigest(),
            "platform": "linux/amd64",
            "image": image,
            "bases": BASES,
            "revision": "0015",
            "tool": 1,
            "api": 1,
            "requires_api": [1],
            "rollback": ["0015"],
            "files": {
                str(p.relative_to(target)): digest(p)
                for p in sorted(target.rglob("*"))
                if p.is_file()
            },
        }
        path = target / "release.json"
        path.write_text(json.dumps(manifest, sort_keys=True) + "\n")
        print(version, digest(path))


if __name__ == "__main__":
    build(sys.argv[1], Path(sys.argv[2]))
