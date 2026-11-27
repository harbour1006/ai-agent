"""Probe the real MoMA upstream for behaviour not yet recorded in docs/UPSTREAM_NOTES.md.

Run manually (never part of the test suite); it sends a few low-cost requests:

    UPSTREAM_API_KEY=<API_KEY> uv run python scripts/probe_upstream.py            # print markdown
    UPSTREAM_API_KEY=<API_KEY> uv run python scripts/probe_upstream.py --write-notes

``--write-notes`` writes into a script-owned section of docs/UPSTREAM_NOTES.md delimited by
``<!-- probe:E4 start -->`` / ``<!-- probe:E4 end -->`` (appended at the end the first time,
replaced on later runs). Sections maintained by the owner are never touched; carry confirmed
facts over to §5 / §7 / §12 by hand.

Experiments (STAGE-1-TASKS.md T1.6):
- E4a: illegal ``messages`` orderings.
- E4b: real error bodies: wrong key, missing key, unknown model, negative max_tokens,
  empty messages, malformed JSON, wrong method.

The key is read from the environment only and is never printed or written; any echo of it in
an upstream response is masked. Everything under "实测" is the raw (redacted) upstream answer;
lines tagged [推断] are our own parser's interpretation, not upstream facts.
"""

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import (  # noqa: E402
    DEFAULT_FORBIDDEN_QUOTA_PATTERNS,
    DEFAULT_MODELS_FILE,
    DEFAULT_QUOTA_EXHAUSTED_PATTERNS,
    load_models,
)
from app.core.errors import map_upstream_error, parse_upstream_error  # noqa: E402

NOTES_PATH = Path(__file__).resolve().parents[1] / "docs" / "UPSTREAM_NOTES.md"
DEFAULT_MODEL = "deepseek-v4.1-flash"
BODY_MAX_CHARS = 1500
# Upstream headers worth recording by name (values are not needed for these experiments).
INTERESTING_HEADER_PREFIXES = ("x-", "req-", "resp-", "server", "content-type")

_BEARER_RE = re.compile(r"(?i)bearer\s+[^\s\"',}]+")
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}")


@dataclass
class Probe:
    experiment: str  # "E4a" | "E4b"
    name: str
    description: str
    method: str = "POST"
    body: Any = None  # dict -> JSON; str -> raw content
    auth: str = "real"  # "real" | "wrong" | "none"


def build_probes(model: str) -> list[Probe]:
    def chat(messages: list[dict], **extra: Any) -> dict:
        return {"model": model, "messages": messages, "max_tokens": 1, "stream": False, **extra}

    user = {"role": "user", "content": "1+1=?"}
    system = {"role": "system", "content": "Answer briefly."}
    assistant = {"role": "assistant", "content": "2"}
    return [
        Probe(
            "E4a",
            "valid_baseline",
            "对照组：system 在首位、user 结尾（合法）",
            body=chat([system, user]),
        ),
        Probe(
            "E4a",
            "system_after_user",
            "system 位于 user 之后、user 结尾",
            body=chat([user, system, user]),
        ),
        Probe("E4a", "system_last", "system 位于末尾", body=chat([user, system])),
        Probe("E4a", "assistant_last", "assistant 结尾", body=chat([user, assistant])),
        Probe("E4a", "two_systems_first", "开头连续两条 system", body=chat([system, system, user])),
        Probe("E4b", "wrong_key", "错误的 API Key", body=chat([user]), auth="wrong"),
        Probe("E4b", "missing_key", "不带 Authorization 头", body=chat([user]), auth="none"),
        Probe(
            "E4b",
            "unknown_model",
            "不存在的模型",
            body={**chat([user]), "model": "probe-nonexistent-model"},
        ),
        Probe("E4b", "negative_max_tokens", "max_tokens 为 -1", body=chat([user], max_tokens=-1)),
        Probe("E4b", "empty_messages", "messages 为空数组", body=chat([])),
        Probe("E4b", "malformed_json", "请求体不是合法 JSON", body='{"model": "x", '),
        Probe("E4b", "wrong_method", "GET 请求", method="GET"),
    ]


def redact(text: str, key: str) -> str:
    if key:
        text = text.replace(key, "<API_KEY>")
    text = _BEARER_RE.sub("Bearer <REDACTED>", text)
    text = _SK_RE.sub("<REDACTED>", text)
    if len(text) > BODY_MAX_CHARS:
        text = text[:BODY_MAX_CHARS] + "...<truncated>"
    return text


def run_probe(client: httpx.Client, url: str, key: str, probe: Probe) -> dict[str, Any]:
    headers = {"Accept-Encoding": "identity"}
    if probe.auth == "real":
        headers["Authorization"] = f"Bearer {key}"
    elif probe.auth == "wrong":
        headers["Authorization"] = "Bearer probe-invalid-key-0000"
    kwargs: dict[str, Any] = {"headers": headers}
    if isinstance(probe.body, str):
        kwargs["content"] = probe.body.encode()
        headers["Content-Type"] = "application/json"
    elif probe.body is not None:
        kwargs["json"] = probe.body
    try:
        response = client.request(probe.method, url, **kwargs)
    except httpx.HTTPError as exc:
        return {"error": type(exc).__name__}

    body = response.content
    parsed = parse_upstream_error(body)
    result: dict[str, Any] = {
        "status": response.status_code,
        "header_names": sorted(
            name
            for name in response.headers
            if name.lower().startswith(INTERESTING_HEADER_PREFIXES)
        ),
        "content_type": response.headers.get("content-type"),
        "body": redact(body.decode("utf-8", errors="replace"), key),
        "parsed_format": parsed.format,
    }
    if not response.is_success:
        mapping = map_upstream_error(
            response.status_code,
            body,
            DEFAULT_QUOTA_EXHAUSTED_PATTERNS,
            DEFAULT_FORBIDDEN_QUOTA_PATTERNS,
        )
        result["gateway_status"] = mapping.error.status_code
        result["gateway_tag"] = mapping.tag
    return result


def render(experiment: str, probes: list[Probe], results: list[dict], meta: str) -> str:
    lines = [f"> [实测] {meta}，由 `scripts/probe_upstream.py` 生成；body 已脱敏、截断。", ""]
    for probe, result in zip(probes, results, strict=True):
        if probe.experiment != experiment:
            continue
        lines.append(f"#### {probe.name}：{probe.description}")
        lines.append("")
        if "error" in result:
            lines.append(f"- [实测] 请求失败：`{result['error']}`")
            lines.append("")
            continue
        lines.append(f"- [实测] HTTP 状态码：`{result['status']}`")
        lines.append(f"- [实测] Content-Type：`{result['content_type']}`")
        lines.append(f"- [实测] 响应头（仅名称）：`{', '.join(result['header_names'])}`")
        lines.append(f"- [推断] 网关解析的错误格式：`{result['parsed_format']}`")
        if "gateway_status" in result:
            lines.append(
                f"- [推断] 网关对外状态码：`{result['gateway_status']}`，"
                f"日志标记：`{result['gateway_tag']}`"
            )
        lines += ["", "```", result["body"], "```", ""]
    return "\n".join(lines).rstrip() + "\n"


SECTION_START = "<!-- probe:E4 start -->"
SECTION_END = "<!-- probe:E4 end -->"


def write_section(notes: str, e4a: str, e4b: str) -> str:
    """Replace the script-owned E4 section of the notes, or append it if missing."""
    section = (
        f"{SECTION_START}\n"
        "## E4 探测结果（脚本生成，勿手改）\n\n"
        f"### E4a messages 顺序违规\n\n{e4a}\n"
        f"### E4b 各类错误的真实 body\n\n{e4b}"
        f"{SECTION_END}\n"
    )
    start, end = notes.find(SECTION_START), notes.find(SECTION_END)
    if start != -1 and end > start:
        return notes[:start] + section + notes[end + len(SECTION_END) :].lstrip("\n")
    return notes.rstrip("\n") + "\n\n" + section


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--url", default=None, help="upstream chat/completions URL")
    parser.add_argument(
        "--write-notes", action="store_true", help="write results into docs/UPSTREAM_NOTES.md"
    )
    args = parser.parse_args()

    key = os.environ.get("UPSTREAM_API_KEY", "")
    if not key:
        raise SystemExit("UPSTREAM_API_KEY is not set")
    routes = {m.id.lower(): m.upstream_url for m in load_models(DEFAULT_MODELS_FILE)}
    url = args.url or routes.get(args.model.lower())
    if not url:
        raise SystemExit(f"no upstream URL known for model {args.model!r}; pass --url")

    probes = build_probes(args.model)
    results = []
    with httpx.Client(timeout=httpx.Timeout(60, connect=5)) as client:
        for probe in probes:
            print(f"probing {probe.experiment} {probe.name} ...", file=sys.stderr)
            results.append(run_probe(client, url, key, probe))

    meta = f"{datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}，模型 {args.model}"
    e4a = render("E4a", probes, results, meta)
    e4b = render("E4b", probes, results, meta)
    if args.write_notes:
        notes = NOTES_PATH.read_text(encoding="utf-8")
        NOTES_PATH.write_text(write_section(notes, e4a, e4b), encoding="utf-8")
        print(f"written to {NOTES_PATH}", file=sys.stderr)
    else:
        print("### E4a\n\n" + e4a + "\n### E4b\n\n" + e4b)
    # Machine-readable copy on stderr for quick inspection (already redacted).
    print(
        json.dumps({p.name: r.get("status") for p, r in zip(probes, results, strict=True)}),
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
