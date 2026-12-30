"""Independent repeat of all 8H assertions through an encrypted 8J restore."""

import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.rehearsal_8h import database_url as database_url
from tests.rehearsal_8h import dedicated_cluster as dedicated_cluster
from tests.rehearsal_8h import ef as ef
from tests.rehearsal_8h import exercise_restore

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
from manage import Blocked, Site, atomic  # noqa: E402
from recovery import INVENTORY, restore, seal, watermark  # noqa: E402


def test_bundle(dedicated_cluster, ef, db, fake_upstream, tmp_path, monkeypatch):
    site = Site(tmp_path / "isolated")

    def bundle(archive, journal, args, env, database):
        def sql(statement):
            return subprocess.run(
                ["psql", *args, "-XAtq", "-v", "ON_ERROR_STOP=1", "-d", database],
                input=statement,
                text=True,
                check=True,
                capture_output=True,
                env=env,
            ).stdout.strip()

        owner = secrets.token_hex(16)
        site.s = dict(
            engine=site.engine,
            binding={"synthetic": secrets.token_hex(16)},
            owner=owner,
            directory=str(journal.parent),
            cluster=sql("select system_identifier from pg_control_system();"),
            oid=sql("select oid from pg_database where datname=current_database();"),
        )
        original = sql(INVENTORY)
        src = tmp_path / "source"
        (src / "journal").mkdir(parents=True)
        atomic(src / "journal/owner", owner)
        shutil.copyfile(journal, src / "journal/settlement.jsonl")
        shutil.copyfile(archive, src / "database.dump")
        meta = dict(site.s, revision="0015", watermark=watermark(sql))
        key = tmp_path / "key"
        wrong = tmp_path / "wrong"
        atomic(key, secrets.token_hex(32))
        atomic(wrong, secrets.token_hex(32))
        encrypted = tmp_path / "bundle.gpg"
        seal(src, meta, key, encrypted, tmp_path)
        with pytest.raises(Blocked):
            restore(site, encrypted, wrong)
        site.s["owner"] = "different"
        with pytest.raises(Blocked, match="binding"):
            restore(site, encrypted, key)
        site.s["owner"] = owner
        recovered = tmp_path / "verified"
        recovered.mkdir()

        def verified(path):
            shutil.copyfile(path / "database.dump", recovered / "database.dump")
            shutil.copyfile(path / "journal/settlement.jsonl", recovered / journal.name)

        restore(site, encrypted, key, verified=verified)
        assert sql(INVENTORY) == original
        return recovered / "database.dump", recovered / journal.name

    exercise_restore(dedicated_cluster, ef, db, fake_upstream, tmp_path, monkeypatch, bundle)
