"""Bounded local metrics, one local receiver per deployment; never export request data."""

import json
import os
import re
import shutil
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from manage import Blocked, atomic, call, private, require


def daily_due(now, last):
    local = now.astimezone(ZoneInfo("Asia/Shanghai"))
    return local.hour == 3 and local.date().isoformat() != last


def expired(names, now, secondary):
    # Only verified scheduled copies can age out. Manual, pinned and upgrade points stay.
    cutoff = now - timedelta(days=30 if secondary else 7)
    weeks = set()
    for name in sorted(names, reverse=True):
        if not re.fullmatch(r"\d{8}T\d{6}Z-daily-[0-9a-f]{8}\.gpg", name):
            continue
        stamp = datetime.strptime(name[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        week = stamp.isocalendar()[:2]
        protected = not weeks or (secondary and week not in weeks and len(weeks) < 8)
        weeks.add(week)
        if stamp < cutoff and not protected:
            yield name


def prune(folder, now, secondary):
    private(folder)
    for name in expired([p.name for p in folder.iterdir()], now, secondary):
        path = folder / name
        if not path.with_suffix(".keep").exists():
            private(path)
            require(path.is_file(), "not a backup file")
            path.unlink()


def notify(site, issues):
    receiver = site.path / "local-alerts.jsonl"
    state = site.path / "alerts.json"
    previous = set(json.loads(state.read_text())) if state.exists() else set()
    if issues == previous:
        return
    require(not receiver.is_symlink(), "invalid local receiver")
    with receiver.open("a") as output:
        for code in sorted(previous ^ issues):
            output.write(
                json.dumps(
                    {
                        "utc": datetime.now(UTC).isoformat(),
                        "scope": site.s["owner"],
                        "event": code,
                        "active": code in issues,
                    }
                )
                + "\n"
            )
        output.flush()
        os.fsync(output.fileno())
    atomic(state, json.dumps(sorted(issues)))


def metrics(site):
    issues = set()
    result = {"queue": "unknown", "procurement": "disabled", "mode": site.s["phase"]}
    result["disk_free"] = shutil.disk_usage(site.root).free
    if result["disk_free"] < 2 * 1024**3:
        issues.add("disk")
    try:
        call(
            "openssl", "x509", "-in", site.path / "tls/server.crt", "-checkend", "604800", "-noout"
        )
    except Blocked:
        issues.add("certificate")
    latest = site.s.get("backup")
    if (
        not latest
        or not (site.root / "backups" / latest).is_file()
        or time.time() - (site.root / "backups" / latest).stat().st_mtime > 26 * 3600
    ):
        issues.add("backup")
    journal = site.path / "journal/settlement.jsonl"
    if journal.is_symlink() or not journal.is_file() or journal.stat().st_size:
        issues.add("journal")
    try:
        site.verify_db()
        result["held"] = int(site.sql("SELECT count(*) FROM balance_holds WHERE status='held'"))
        if result["held"]:
            issues.add("holds")
    except (Blocked, OSError):
        issues.add("database")
    for svc in ["db", "api", "edge"]:
        try:
            obj = site.inspect(svc)
            result[svc + "_restarts"] = obj["RestartCount"]
            if obj["RestartCount"]:
                issues.add(svc + "_restarts")
            stats = call(
                "docker", "stats", "--no-stream", "--format", "{{.CPUPerc}} {{.MemPerc}}", obj["Id"]
            )
            result[svc + "_cpu_mem"] = stats
            for key, val in zip(("cpu", "mem"), stats.split(), strict=True):
                if float(val.rstrip("%")) >= 90:
                    issues.add(svc + "_" + key)
        except (Blocked, ValueError):
            issues.add(svc)
    try:
        site.check()
    except (Blocked, OSError):
        issues.add("not_ready")
    if "edge" not in issues:
        raw = call("docker", "logs", "--since", "5m", "--tail", "500", site.inspect("edge")["Id"])
        entries = [
            line.split()
            for line in raw.splitlines()
            if re.fullmatch(r"[1-5]\d\d \d+\.\d+ (?:-|\d{3})", line)
        ]
        result["sample_size"] = len(entries)
        result["max_seconds"] = max((float(t) for _, t, _ in entries), default=None)
        result["edge_503"] = sum(s == "503" and up == "-" for s, _, up in entries)
        for code in ("402", "429", "503"):
            result[code] = sum(s == code and up != "-" for s, _, up in entries)
            if result[code] >= 5:
                issues.add("http_" + code)
    return result, issues


def scheduled(site):
    from recovery import backup, locations

    now = datetime.now(UTC)
    if daily_due(now, site.s.get("daily")):
        try:
            _, second = locations(site)
            site.stop()
            backup(site, "daily")
            site.s["daily"] = now.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
            site.start()
            site.check()
            prune(site.root / "backups", now, False)
            prune(second / site.s["owner"], now, True)
        except Exception:
            state = site.path / "alerts.json"
            active = set(json.loads(state.read_text())) if state.exists() else set()
            notify(site, active | {"scheduled_failed"})
            raise
    result, issues = metrics(site)
    notify(site, issues)
    print(json.dumps(result), sorted(issues))
    require(not issues, "alerts active")
