"""Upstream response shapes, following docs/UPSTREAM_NOTES.md and the raw captures.

Provenance is noted inline:
- [captured]   byte-for-byte from the owner's curl captures (out_A/B/C, 2026-11-26), stored in
               tests/fixtures/captured/. Replayed as-is by the fake upstream.
- [measured]   synthetic data built to the shape seen in those captures.
- [documented] taken from the official docs quoted in UPSTREAM_NOTES §5.
- [inferred]   not observed yet; kept minimal and listed in docs/DECISIONS.md (D-011).
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CAPTURED_DIR = Path(__file__).parent / "captured"

MODEL = "deepseek-v4.1-flash"
UPSTREAM_REQUEST_ID = "f1e69faf-e4e4-45d1-b7cf-b49db2130a21"
CHUNK_ID = "0bc7fa627d6c9c4f23aa3c6780329cad"
PROMPT_TOKENS = 37

STREAM_CONTENT_TYPE = "text/event-stream;charset=utf-8"  # [measured] exact value
JSON_CONTENT_TYPE = "application/json; charset=utf-8"  # [measured] exact value


def _headers(request_id: str, upstream_x_request_id: str, content_type: str) -> dict[str, str]:
    """[measured] Response headers as captured (minus Date / Transfer-Encoding / Connection,
    which the HTTP server sets itself)."""
    headers = {
        "server": "nginx",
        "content-type": content_type,
        "strict-transport-security": "max-age=31536000; includeSubDomains",
        "x-envoy-upstream-service-time": "983",
        "x-modelverse-request-id": request_id,
        "x-trace-id": request_id,
        "x-request-id": upstream_x_request_id,
        "x-cors-version": "1.0.0",
        "req-cost-time": "983",
        "req-arrive-time": "1795678153723",
        "resp-start-time": "1795678154707",
    }
    if content_type == STREAM_CONTENT_TYPE:
        headers["cache-control"] = "no-cache"
    else:
        headers["vary"] = "Accept-Encoding"
    return headers


UPSTREAM_X_REQUEST_ID = "444293e2-e37d-9d75-998d-145fced7e2b8"
STREAM_HEADERS = _headers(UPSTREAM_REQUEST_ID, UPSTREAM_X_REQUEST_ID, STREAM_CONTENT_TYPE)
JSON_HEADERS = _headers(UPSTREAM_REQUEST_ID, UPSTREAM_X_REQUEST_ID, JSON_CONTENT_TYPE)
# Error responses: content type of real error bodies not captured yet [inferred].
ERROR_HEADERS = JSON_HEADERS

# Output text used in the synthetic fixtures; it must never appear in gateway logs.
REASONING_PIECES = ["我们需要", "考虑用户", "的问候"]
CONTENT_PIECES = ["你好", "，很高兴", "见到你"]


# --- Captured responses ([captured]) --------------------------------------------------------
# Old shape (A/B/C): x-modelverse-request-id present, every chunk carries cumulative usage.
# New shape (D/E, 2026-11-27): model deepseek-v4.1-flash-1017, no x-modelverse-request-id,
# "chatcmpl-" ids, usage only in a final chunk with "choices": [].


def _new_shape_headers(content_type: str, x_request_id: str, cost: str) -> dict[str, str]:
    """[measured] Headers of captures D/E (HTTP/2, lower-case)."""
    headers = {"server": "nginx", "content-type": content_type}
    if content_type.startswith("text/event-stream"):
        headers["cache-control"] = "no-cache"
    else:
        headers["vary"] = "Accept-Encoding"
    headers |= {
        "x-envoy-upstream-service-time": cost,
        "x-request-id": x_request_id,
        "x-cors-version": "1.0.0",
        "req-cost-time": cost,
        "req-arrive-time": "1795744700759",
        "resp-start-time": "1795744700853",
    }
    return headers


@dataclass(frozen=True)
class Capture:
    file: str
    headers: dict[str, str]
    upstream_request_id: str  # expected gateway log value
    header_request_id: str  # raw upstream x-request-id
    body_id: str
    model: str
    usage: dict[str, int]  # expected normalized usage in the gateway log
    finish_reason: str


_OLD_USAGE = {
    "prompt_tokens": 37,
    "completion_tokens": 50,
    "reasoning_tokens": 50,
    "cached_tokens": 0,
    "total_tokens": 87,
}

CAPTURES = {
    "captured_stream_a": Capture(
        "stream_a.sse",
        _headers(
            "f1e69faf-e4e4-45d1-b7cf-b49db2130a21",
            "444293e2-e37d-9d75-998d-145fced7e2b8",
            STREAM_CONTENT_TYPE,
        ),
        "f1e69faf-e4e4-45d1-b7cf-b49db2130a21",
        "444293e2-e37d-9d75-998d-145fced7e2b8",
        "0bc7fa627d6c9c4f23aa3c6780329cad",
        "deepseek-v4.1-flash",
        _OLD_USAGE,
        "length",
    ),
    "captured_stream_b": Capture(  # same request with stream_options.include_usage
        "stream_b_include_usage.sse",
        _headers(
            "ba693f87-0e85-4e8e-a41d-21de526a2ea5",
            "f86a518d-5f01-9d0a-b892-ac2fb842ebb9",
            STREAM_CONTENT_TYPE,
        ),
        "ba693f87-0e85-4e8e-a41d-21de526a2ea5",
        "f86a518d-5f01-9d0a-b892-ac2fb842ebb9",
        "f85a5eef6f467392a66bb06e2a5485ba",
        "deepseek-v4.1-flash",
        _OLD_USAGE,
        "length",
    ),
    "captured_nonstream_c": Capture(
        "nonstream_c.json",
        _headers(
            "68c38e8d-dc7a-45ae-a6ab-2033d04a9b8c",
            "1316132c-1936-94ec-af95-8556b034f3a9",
            JSON_CONTENT_TYPE,
        ),
        "68c38e8d-dc7a-45ae-a6ab-2033d04a9b8c",
        "1316132c-1936-94ec-af95-8556b034f3a9",
        "68c38e8d-dc7a-45ae-a6ab-2033d04a9b8c",
        "deepseek-v4.1-flash",
        _OLD_USAGE,
        "length",
    ),
    "captured_stream_d": Capture(
        "stream_d.sse",
        _new_shape_headers("text/event-stream", "1222beec-5587-9a1b-b2d5-2d1e516c3d7a", "94"),
        "1222beec-5587-9a1b-b2d5-2d1e516c3d7a",  # fallback: x-request-id
        "1222beec-5587-9a1b-b2d5-2d1e516c3d7a",
        "chatcmpl-71241588-e472-4154-9dec-efcd1f566646",
        "deepseek-v4.1-flash-1017",
        {
            "prompt_tokens": 37,
            "completion_tokens": 51,
            "reasoning_tokens": 37,
            "cached_tokens": 0,
            "total_tokens": 88,
        },
        "stop",
    ),
    "captured_nonstream_e": Capture(
        "nonstream_e.json",
        _new_shape_headers("application/json", "2f961390-e059-9d91-bb83-e0a1ea36d14c", "587"),
        "2f961390-e059-9d91-bb83-e0a1ea36d14c",
        "2f961390-e059-9d91-bb83-e0a1ea36d14c",
        "chatcmpl-15556d46-cb59-4a21-b1c6-035d2f4000c8",
        "deepseek-v4.1-flash-1017",
        {
            "prompt_tokens": 37,
            "completion_tokens": 56,
            "reasoning_tokens": 41,
            "cached_tokens": 0,
            "total_tokens": 93,
        },
        "stop",
    ),
}
CAPTURED_STREAMS = tuple(n for n, c in CAPTURES.items() if c.file.endswith(".sse"))
CAPTURED_NONSTREAMS = tuple(n for n, c in CAPTURES.items() if c.file.endswith(".json"))


def captured_body(name: str) -> bytes:
    return (CAPTURED_DIR / CAPTURES[name].file).read_bytes()


def captured_headers(name: str) -> dict[str, str]:
    return CAPTURES[name].headers


def captured_events(name: str) -> list[bytes]:
    """The captured SSE body split into events (separators kept), for chunked replay."""
    body = captured_body(name)
    events = [part + b"\n\n" for part in body.split(b"\n\n") if part]
    assert b"".join(events) == body
    return events


def captured_chunks(name: str) -> list[dict[str, Any]]:
    return [
        json.loads(line[len(b"data: ") :])
        for line in captured_body(name).split(b"\n")
        if line.startswith(b"data: ") and line != b"data: [DONE]"
    ]


# --- Synthetic responses ([measured] shape) -------------------------------------------------


def nonstream_body() -> dict[str, Any]:
    """Same keys as capture C. Capture C hit max_tokens while thinking (empty content); here the
    answer has content so content handling can be tested [inferred: content non-empty, "stop"]."""
    return {
        "choices": [
            {
                "finish_reason": "stop",
                "index": 0,
                "message": {
                    "content": "".join(CONTENT_PIECES),
                    "reasoning_content": "".join(REASONING_PIECES),
                    "role": "assistant",
                },
            }
        ],
        "created": 1795678095,
        # [measured] in non-stream responses `id` equals u_trace_id / x-modelverse-request-id.
        "id": UPSTREAM_REQUEST_ID,
        "model": MODEL,
        "object": "chat.completion",
        "u_trace_id": UPSTREAM_REQUEST_ID,
        "usage": {
            "completion_tokens": 50,
            "completion_tokens_details": {"reasoning_tokens": 30},
            "prompt_tokens": PROMPT_TOKENS,
            "prompt_tokens_details": {"cached_tokens": 0},
            "total_tokens": PROMPT_TOKENS + 50,
        },
    }


def _usage(completion: int, reasoning: int, final: bool) -> dict[str, Any]:
    # [measured] every chunk carries the cumulative usage with this completion_tokens_details.
    usage: dict[str, Any] = {
        "completion_tokens": completion,
        "completion_tokens_details": {
            "accepted_prediction_tokens": 0,
            "audio_tokens": 0,
            "image_tokens": 0,
            "reasoning_tokens": reasoning,
            "rejected_prediction_tokens": 0,
            "text_tokens": 0,
            "video_tokens": 0,
        },
        "prompt_tokens": PROMPT_TOKENS,
        "total_tokens": PROMPT_TOKENS + completion,
    }
    if final:
        # [measured] only the last chunk carries prompt_tokens_details, with these keys.
        usage["prompt_tokens_details"] = {
            "audio_tokens": 0,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_write_tokens": 0,
            "cached_tokens": 0,
            "image_tokens": 0,
            "text_tokens": 0,
            "video_tokens": 0,
        }
    return usage


def _chunk(delta: dict[str, Any], usage: dict[str, Any], finish_reason: str | None) -> dict:
    choice: dict[str, Any] = {"delta": delta}
    if finish_reason is not None:
        # [measured] finish_reason only on the last chunk; the key is absent before.
        choice["finish_reason"] = finish_reason
    choice["index"] = 0
    return {
        "choices": [choice],
        "created": 1795678154,
        "id": CHUNK_ID,
        "model": MODEL,
        "object": "chat.completion.chunk",
        "sla_metrics": {"ts_us": 1795678154656637, "ttft_ms": 725},
        "system_fingerprint": "",
        "u_trace_id": UPSTREAM_REQUEST_ID,
        "usage": usage,
    }


# [measured] a chunk usually carries several tokens (captures: 1, 6, 9, 12, 14, ...).
_TOKENS_PER_CHUNK = (1, 5, 3, 3, 2, 5, 2, 4)


def stream_chunks(extra_content_pieces: int = 0) -> list[dict[str, Any]]:
    """Reasoning chunks, then content chunks; the last chunk carries text and finish_reason.

    Usage is cumulative. [measured] every delta carries role "assistant"; the last chunk still
    carries text. [inferred] content deltas use the key "content" (captures never got past
    thinking) and the synthetic answer ends with "stop".
    """
    pieces = [("reasoning_content", p) for p in REASONING_PIECES]
    pieces += [("content", p) for p in CONTENT_PIECES]
    pieces += [("content", f"…{i}") for i in range(extra_content_pieces)]
    chunks = []
    completion = reasoning = 0
    for i, (key, text) in enumerate(pieces):
        tokens = _TOKENS_PER_CHUNK[i % len(_TOKENS_PER_CHUNK)]
        completion += tokens
        if key == "reasoning_content":
            reasoning += tokens
        last = i == len(pieces) - 1
        delta = {key: text, "role": "assistant"}
        chunks.append(_chunk(delta, _usage(completion, reasoning, last), "stop" if last else None))
    return chunks


def sse_event(obj: Any) -> bytes:
    # [measured] "data: <json>\n\n" with LF line endings.
    data = (
        obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    )
    return f"data: {data}\n\n".encode()


SSE_DONE = sse_event("[DONE]")  # [measured]


def stream_bytes(chunks: list[dict[str, Any]]) -> list[bytes]:
    return [sse_event(c) for c in chunks] + [SSE_DONE]


# --- Upstream errors ([documented] UPSTREAM_NOTES §5; real bodies still to be probed) --------

# Upstream error responses: name -> (status, body).
ORDER_URL = "https://order.example.invalid/moma/subscribe?product=deepseek"
_ERRORS: dict[str, tuple[int, Any]] = {
    # [documented] 400 in BaseResult format (the docs' example is unrelated; real format TBD).
    "err_400_moma": (
        400,
        {"state": "Error", "errorCode": "BAD_REQUEST", "errorMessage": "messages 参数非法"},
    ),
    # [documented] 401: OpenAI-like, type only, no code.
    "err_401_openai": (
        401,
        {"error": {"message": "API Key 为空或非法", "type": "invalid_authentication_error"}},
    ),
    # [documented] 403 without quota keywords -> upstream_account_issue.
    "err_403_forbidden": (
        403,
        {"error": {"message": "无权限访问该模型", "type": "invalid_authentication_error"}},
    ),
    # [documented] 403: same format as 401; message carries quota keywords and an ordering URL.
    "err_403_openai": (
        403,
        {
            "error": {
                "message": f"暂未订购该模型或资源包，或免费额度已用完，订购地址：{ORDER_URL}",
                "type": "invalid_authentication_error",
            }
        },
    ),
    # [documented] verbatim.
    "err_404_openai": (404, {"error": {"message": "Model Not Found", "type": "not_found_error"}}),
    # [documented] errorCode verbatim; errorMessage wording illustrative.
    "err_405_moma": (
        405,
        {"state": "Error", "errorCode": "Method Not Allowed", "errorMessage": "请求方法不允许"},
    ),
    # [documented] Spring 429.
    "err_429_spring": (
        429,
        {
            "timestamp": 1700000000000,
            "status": 429,
            "error": "Too Many Requests",
            "message": "请求超限",
            "path": "/v1/chat/completions",
        },
    ),
    # [inferred] quota exhausted: only the keyword "Quota Exceeded" is documented; the body
    # format is not given, Spring shape assumed.
    "err_429_quota": (
        429,
        {
            "timestamp": 1700000000000,
            "status": 429,
            "error": "Quota Exceeded",
            "message": f"预付费余额不足，订购地址：{ORDER_URL}",
            "path": "/v1/chat/completions",
        },
    ),
    # [documented] 502 / 503 / 504 in BaseResult format; wording illustrative.
    "err_502_moma": (
        502,
        {"state": "Error", "errorCode": "BAD_GATEWAY", "errorMessage": "网关转发上游失败"},
    ),
    "err_503_moma": (
        503,
        {"state": "Error", "errorCode": "SERVICE_UNAVAILABLE", "errorMessage": "上游服务依赖异常"},
    ),
    "err_504_moma": (
        504,
        {"state": "Error", "errorCode": "GATEWAY_TIMEOUT", "errorMessage": "推理超时"},
    ),
    # [captured] real bodies from the E4b probe (UPSTREAM_NOTES, E4 block, 2026-11-27).
    "err_401_real": (401, {"error": {"code": "401", "message": "token expired or incorrect"}}),
    "err_400_model_not_found": (
        400,
        {
            "error": {
                "code": "model_not_found",
                "message": "The requested model is not available on this endpoint.",
                "param": "model",
                "type": "invalid_request_error",
            }
        },
    ),
    "err_400_flat": (
        400,
        {
            "message": "Validation: The 'messages' field cannot be empty. "
            "At least one message is required.",
            "type": "Bad Request",
            "code": 400,
        },
    ),
    "err_400_request_id": (
        400,
        {
            "error": {
                "message": "Invalid max_tokens value, the valid range of max_tokens is "
                "[1, 393216] (request_id: 96c36d0a-599b-9357-bb52-aa2c4f661025)",
                "type": "invalid_request_error",
                "param": None,
                "code": "invalid_request_error",
            }
        },
    ),
    # [inferred] non-JSON / unexpected bodies (e.g. an nginx error page) to exercise the fallback.
    "err_500_text": (500, "upstream internal error"),
    "err_502_html": (502, "<html><body><h1>502 Bad Gateway</h1><hr>nginx</body></html>"),
    "err_400_garbage": (400, "{not json"),
}


def error_body(name: str) -> tuple[int, bytes]:
    status, body = _ERRORS[name]
    raw = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    return status, raw.encode()


ERROR_SCENARIOS = tuple(_ERRORS)


# --- Expected gateway rewrite (STAGE-3-TASKS.md T3.5), written independently of app code ------

UPSTREAM_ONLY_FIELDS = ("u_trace_id", "sla_metrics", "system_fingerprint")


def completion_id_for(gateway_request_id: str) -> str:
    """The gateway's x-request-id is "req_<hex>"; the rewritten body id is "chatcmpl-<hex>"."""
    assert gateway_request_id.startswith("req_")
    return "chatcmpl-" + gateway_request_id[len("req_") :]


def expected_object(obj: dict[str, Any], gateway_request_id: str, model: str) -> dict[str, Any]:
    out = dict(obj)
    out["id"] = completion_id_for(gateway_request_id)
    out["model"] = model
    for name in UPSTREAM_ONLY_FIELDS:
        out.pop(name, None)
    return out


def _compact(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def expected_body(upstream_body: bytes, gateway_request_id: str, model: str) -> bytes:
    return _compact(expected_object(json.loads(upstream_body), gateway_request_id, model))


def expected_stream(upstream_events: bytes, gateway_request_id: str, model: str) -> bytes:
    """Upstream SSE bytes (whole "data: ...\\n\\n" events) -> what the client must receive."""
    out = []
    for event in upstream_events.split(b"\n\n"):
        if not event:
            continue
        assert event.startswith(b"data: ")
        payload = event[len(b"data: ") :]
        if payload == b"[DONE]":
            out.append(b"data: [DONE]\n\n")
        else:
            obj = expected_object(json.loads(payload), gateway_request_id, model)
            out.append(b"data: " + _compact(obj) + b"\n\n")
    return b"".join(out)


def assert_no_upstream_traces(raw: bytes | str, upstream_ids: list[str]) -> None:
    """No upstream ids, no -1017 suffix, no upstream-only fields in what the client got."""
    text = raw.decode() if isinstance(raw, bytes) else raw
    for value in upstream_ids:
        assert value not in text, value
    assert "-1017" not in text
    for name in UPSTREAM_ONLY_FIELDS:
        assert f'"{name}"' not in text, name
