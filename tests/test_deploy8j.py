"""Host-only guards. Container acceptance is explicit, not part of normal pytest."""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
from manage import BASES, Blocked, Site, atomic, digest, package  # noqa: E402
from monitor import daily_due, expired, notify  # noqa: E402
from recovery import locations  # noqa: E402


def test_private_release_and_approval(tmp_path):
    root = tmp_path / "packages/1.2.3"
    root.mkdir(parents=True, mode=0o700)
    (root / "web").mkdir()
    for path in ["web/index.html", "api.tar"]:
        atomic(root / path, "synthetic")
    meta = dict(
        version="1.2.3",
        tool=1,
        revision="0015",
        platform="linux/amd64",
        bases=BASES,
        image="sha256:" + "0" * 64,
        files={p: digest(root / p) for p in ["web/index.html", "api.tar"]},
    )
    atomic(root / "release.json", json.dumps(meta))
    atomic(tmp_path / "approved.json", json.dumps({"1.2.3": digest(root / "release.json")}))
    assert package(tmp_path, "1.2.3") == (root, meta)
    for bad in ("latest", "../1.2.3", "1:2:3"):
        with pytest.raises(Blocked):
            package(tmp_path, bad)
    (root / "web/link").symlink_to(tmp_path)
    with pytest.raises(Blocked):
        package(tmp_path, "1.2.3")
    (root / "web/link").unlink()
    atomic(root / "api.tar", "changed")
    with pytest.raises(Blocked, match="mismatch"):
        package(tmp_path, "1.2.3")
    atomic(root / "release.json", "{}")
    with pytest.raises(Blocked, match="unapproved"):
        package(tmp_path, "1.2.3")


def test_clock_and_retention():
    now = datetime(2026, 12, 26, 19, 30, tzinfo=UTC)
    assert daily_due(now, None) and not daily_due(now, "2026-12-27")
    assert not daily_due(now + timedelta(hours=1), None)
    daily = [
        (now - timedelta(days=i)).strftime("%Y%m%dT%H%M%SZ-daily-00000000.gpg") for i in range(75)
    ]
    names = daily + [daily[-1].replace("daily", "manual"), daily[-1].replace("daily", "upgrade")]
    assert list(expired(names, now, False)) == daily[8:]
    removed = set(expired(names, now, True))
    assert removed <= set(daily[31:]) and 0 < len(removed) < len(daily[31:])
    assert list(expired([daily[-1]], now, False)) == []


def test_alert_transitions(tmp_path):
    site = SimpleNamespace(path=tmp_path, s={"owner": "synthetic"})
    for events in ({"disk", "api"}, {"disk", "api"}, {"disk"}, set()):
        notify(site, events)
    rows = [json.loads(x) for x in (tmp_path / "local-alerts.jsonl").read_text().splitlines()]
    assert [(r["event"], r["active"]) for r in rows] == [
        ("api", True),
        ("disk", True),
        ("api", False),
        ("disk", False),
    ]
    assert all(r["scope"] == "synthetic" for r in rows)


def test_independent_recovery_locations(tmp_path, monkeypatch):
    site = SimpleNamespace(root=tmp_path / "original")
    site.root.mkdir()
    key = tmp_path / "key"
    atomic(key, "x" * 48)
    monkeypatch.setenv("OPC_RECOVERY_FILE", str(key))
    monkeypatch.setenv("OPC_SECOND", str(tmp_path))
    with pytest.raises(Blocked):
        locations(site)
    second = tmp_path / "second"
    second.mkdir(mode=0o700)
    monkeypatch.setenv("OPC_SECOND", str(second))
    assert locations(site) == (key, second)
    key.chmod(0o644)
    with pytest.raises(Blocked):
        locations(site)


@pytest.mark.parametrize("fault", ["backup", "frontend", "start"])
def test_no_automatic_restart_on_failed_switch(tmp_path, monkeypatch, fault):
    import manage
    import recovery

    site = Site.__new__(Site)
    site.s = dict(api="1.0.0", web="1.0.0", phase="ready", owner="sample")
    site.root = tmp_path
    site.maintenance = tmp_path / "maintenance"
    site.state = tmp_path / "state"
    site.check = lambda: None

    def stop():
        atomic(site.maintenance, "stop")
        site.save("stopped")

    site.stop = stop
    meta = {"api": 1, "requires_api": [1], "rollback": ["0015"], "image": "new"}
    monkeypatch.setattr(manage, "package", lambda *_: (tmp_path, meta))
    monkeypatch.setattr(manage, "call", lambda *_: "new")
    monkeypatch.setattr(recovery, "locations", lambda *_: None)
    visited = []

    def step(name):
        visited.append(name)
        if name == fault:
            raise Blocked("fault")

    monkeypatch.setattr(recovery, "backup", lambda *_: step("backup"))
    site.frontend = lambda *_: step("frontend")
    site.bind = lambda *_: None
    site.start = lambda: step("start")
    with pytest.raises(Blocked, match="fault"):
        site.switch("update", "2.0.0", "sample:2.0.0")
    assert site.maintenance.is_file() and visited[-1] == fault
    assert visited == ["backup", "frontend", "start"][: len(visited)]
