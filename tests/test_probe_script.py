"""The probe script is run by hand against the real upstream; here we only check its plumbing
against the fake upstream: key masking, rendering and the UPSTREAM_NOTES section rewrite."""

import importlib.util
from pathlib import Path

import httpx

from tests.conftest import FakeUpstream

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("probe_upstream", ROOT / "scripts/probe_upstream.py")
assert _spec and _spec.loader
probe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe)

KEY = "probe-test-key-1234567890"


def test_probe_results_are_redacted_and_rendered(fake_upstream: FakeUpstream) -> None:
    probes = probe.build_probes("deepseek-v4.1-flash")
    url = f"{fake_upstream.url}/err_403_openai/v1/chat/completions"
    with httpx.Client() as client:
        results = [probe.run_probe(client, url, KEY, p) for p in probes]

    sent = [r.headers.get("authorization") for r in fake_upstream.state.requests]
    assert f"Bearer {KEY}" in sent  # real-key probes
    assert "Bearer probe-invalid-key-0000" in sent
    assert None in sent  # missing-key probe

    assert all(r["status"] == 403 for r in results if r["status"] != 405)
    text = probe.render("E4a", probes, results, "test") + probe.render(
        "E4b", probes, results, "test"
    )
    assert KEY not in text
    assert "[实测]" in text and "[推断]" in text
    assert "`openai`" in text


def test_probe_masks_echoed_key() -> None:
    assert KEY not in probe.redact(f'{{"msg": "bad key {KEY}", "h": "Bearer {KEY}"}}', KEY)


def test_write_section_appends_then_replaces_without_touching_notes() -> None:
    real = (ROOT / "docs/UPSTREAM_NOTES.md").read_text(encoding="utf-8")
    # The real notes already contain a probe section: a re-run replaces only that block.
    rerun = probe.write_section(real, "RERUN-E4A\n", "RERUN-E4B\n")
    before, after = real.split(probe.SECTION_START)[0], real.split(probe.SECTION_END)[1]
    assert rerun.startswith(before) and rerun.endswith(after.lstrip("\n"))
    assert rerun.count(probe.SECTION_START) == 1 and "RERUN-E4A" in rerun

    notes = before.rstrip("\n") + "\n"  # notes without any probe section yet
    first = probe.write_section(notes, "RUN1-E4A\n", "RUN1-E4B\n")
    assert first.startswith(notes.rstrip("\n"))  # owner's content untouched, section appended
    assert first.index("RUN1-E4A") < first.index("RUN1-E4B")

    second = probe.write_section(first, "RUN2-E4A\n", "RUN2-E4B\n")
    assert "RUN1" not in second
    assert second.count(probe.SECTION_START) == 1
    assert second.startswith(notes.rstrip("\n"))

    # Text the owner adds after the section survives a re-run.
    third = probe.write_section(second + "\n## 14. 负责人补充\n", "X\n", "Y\n")
    assert third.endswith("## 14. 负责人补充\n")
