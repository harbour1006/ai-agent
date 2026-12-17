"""Response rewriting (STAGE-3-TASKS.md T3.5), unit level."""

import json

import pytest

from app.core.rewrite import (
    RewriteError,
    SSERewriter,
    gateway_completion_id,
    rewrite_body,
)
from tests.fixtures import upstream as fx

RID = "req_0123456789abcdef0123456789abcdef"
CID = "chatcmpl-0123456789abcdef0123456789abcdef"


def test_completion_id() -> None:
    assert gateway_completion_id(RID) == CID
    assert fx.completion_id_for(RID) == CID


def test_nonstream_body() -> None:
    seen = []
    body = json.dumps(fx.nonstream_body(), ensure_ascii=False).encode()
    out = rewrite_body(body, CID, "my-model", seen.append)
    assert json.loads(out) == fx.expected_object(fx.nonstream_body(), RID, "my-model")
    assert seen[0]["id"] == fx.UPSTREAM_REQUEST_ID  # observed before rewriting
    assert list(json.loads(out)) == [k for k in fx.nonstream_body() if k != "u_trace_id"]


@pytest.mark.parametrize("body", [b"", b"<html>", b"[1]", b'{"error": {"message": "x"}}'])
def test_nonstream_invalid(body: bytes) -> None:
    with pytest.raises(RewriteError):
        rewrite_body(body, CID, "m", lambda _: None)


@pytest.mark.parametrize("name", fx.CAPTURED_STREAMS)
@pytest.mark.parametrize("piece", [1, 7, 100, 10**6])
def test_stream_any_chunking(name: str, piece: int) -> None:
    raw = fx.captured_body(name)
    seen: list[dict] = []
    rewriter = SSERewriter(CID, "m", seen.append)
    out = b"".join(rewriter.feed(raw[i : i + piece]) for i in range(0, len(raw), piece))
    out += rewriter.finish()
    assert out == fx.expected_stream(raw, RID, "m")
    assert rewriter.done
    assert len(seen) == len(fx.captured_chunks(name))


def test_stream_emits_only_whole_events() -> None:
    rewriter = SSERewriter(CID, "m", lambda _: None)
    event = fx.sse_event(fx.stream_chunks()[0])
    assert rewriter.feed(event[:-1]) == b""  # held until the event is complete
    assert rewriter.feed(event[-1:]).startswith(b"data: {")


def test_stream_crlf_comments_and_unterminated_done() -> None:
    rewriter = SSERewriter(CID, "m", lambda _: None)
    chunk = fx.stream_chunks()[0]
    out = rewriter.feed(b": ping\r\n\r\n" + fx.sse_event(chunk).replace(b"\n", b"\r\n"))
    out += rewriter.feed(b"data: [DONE]") + rewriter.finish()
    expected_chunk = fx.expected_stream(fx.sse_event(chunk), RID, "m")
    assert out == b": ping\n\n" + expected_chunk + b"data: [DONE]\n\n"
    assert rewriter.done


@pytest.mark.parametrize(
    "bad",
    [
        b"data: {not json\n\n",
        b"data: [1,2]\n\n",
        b'data: {"error":{"message":"upstream text"}}\n\n',
        b"event: x\ndata: {}\n\n",
        b"id: upstream-id\n\n",
        b"data: \xff\n\n",
    ],
)
def test_stream_unparsable_raises(bad: bytes) -> None:
    rewriter = SSERewriter(CID, "m", lambda _: None)
    with pytest.raises(RewriteError):
        rewriter.feed(bad)


def test_stream_unterminated_garbage_at_end_raises() -> None:
    rewriter = SSERewriter(CID, "m", lambda _: None)
    rewriter.feed(b"data: {half")
    with pytest.raises(RewriteError):
        rewriter.finish()


def test_stream_line_too_long() -> None:
    rewriter = SSERewriter(CID, "m", lambda _: None)
    with pytest.raises(RewriteError):
        rewriter.feed(b"data: " + b"x" * (2 * 1024 * 1024))
