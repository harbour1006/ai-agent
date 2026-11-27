"""Fake MoMA upstream for tests. Shapes come from tests/fixtures/upstream.py.

The scenario is selected by the URL path (``/{scenario}/v1/chat/completions``) so the gateway
under test needs nothing but a model -> URL route; no test-only headers are involved.
"""

import asyncio
import json
import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from fastapi import FastAPI, Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from tests.fixtures import upstream as fx

STREAM_SCENARIOS = (
    "ok",  # stream or non-stream depending on the request body
    "slow_stream",  # many chunks with a delay; used for client-disconnect tests
    "gated_stream",  # first chunk, then waits for the test to open the gate
    "abort_stream",  # a few chunks, then the connection is broken
    "idle_stream",  # one chunk, then silence
    "bad_usage_stream",  # malformed chunks in the middle
    "slow_response",  # non-stream response that takes too long
    "no_request_ids",  # non-stream response without x-modelverse-request-id / x-request-id
)
# Real captures are replayed byte-for-byte (tests/fixtures/captured).
SCENARIOS = STREAM_SCENARIOS + tuple(fx.CAPTURES) + fx.ERROR_SCENARIOS


@dataclass
class RecordedRequest:
    path: str
    headers: dict[str, str]
    body: bytes


@dataclass
class FakeUpstreamState:
    requests: list[RecordedRequest] = field(default_factory=list)
    started: threading.Event = field(default_factory=threading.Event)
    finished: threading.Event = field(default_factory=threading.Event)
    cancelled: threading.Event = field(default_factory=threading.Event)
    gate: threading.Event = field(default_factory=threading.Event)
    chunk_delay: float = 0.05
    slow_seconds: float = 5.0

    def reset(self) -> None:
        self.requests.clear()
        for event in (self.started, self.finished, self.cancelled, self.gate):
            event.clear()


def create_fake_upstream(state: FakeUpstreamState) -> FastAPI:
    app = FastAPI()

    # Content types are set through the headers so they match the captures exactly
    # (Starlette would otherwise normalise them).
    def sse(parts: AsyncIterator[bytes], headers: dict[str, str] | None = None) -> Response:
        return StreamingResponse(parts, headers=headers or fx.STREAM_HEADERS)

    def json_response(body: bytes, headers: dict[str, str] | None = None) -> Response:
        return Response(body, headers=headers or fx.JSON_HEADERS)

    def nonstream() -> Response:
        return json_response(json.dumps(fx.nonstream_body(), ensure_ascii=False).encode())

    async def tracked(parts: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        state.started.set()
        completed = False
        try:
            async for part in parts:
                yield part
            completed = True
        finally:
            (state.finished if completed else state.cancelled).set()

    async def from_list(parts: list[bytes], delay: float = 0.0) -> AsyncIterator[bytes]:
        for part in parts:
            yield part
            if delay:
                await asyncio.sleep(delay)

    @app.post("/{scenario}/v1/chat/completions")
    async def chat(scenario: str, request: Request) -> Response:
        body = await request.body()
        state.requests.append(RecordedRequest(request.url.path, dict(request.headers), body))

        if scenario in fx.ERROR_SCENARIOS:
            status, error = fx.error_body(scenario)
            return Response(error, status_code=status, headers=fx.ERROR_HEADERS)

        if scenario == "slow_response":
            deadline = asyncio.get_running_loop().time() + state.slow_seconds
            while asyncio.get_running_loop().time() < deadline:
                if await request.is_disconnected():
                    state.cancelled.set()
                    return Response(status_code=499)
                await asyncio.sleep(0.02)
            state.finished.set()
            return nonstream()

        if scenario == "ok":
            if json.loads(body).get("stream") is True:
                return sse(tracked(from_list(fx.stream_bytes(fx.stream_chunks()))))
            return nonstream()

        if scenario == "no_request_ids":
            headers = {
                k: v
                for k, v in fx.JSON_HEADERS.items()
                if k not in ("x-modelverse-request-id", "x-request-id")
            }
            return json_response(json.dumps(fx.nonstream_body()).encode(), headers)

        if scenario in fx.CAPTURED_NONSTREAMS:
            return json_response(fx.captured_body(scenario), fx.captured_headers(scenario))

        if scenario in fx.CAPTURED_STREAMS:
            events = fx.captured_events(scenario)
            return sse(tracked(from_list(events)), fx.captured_headers(scenario))

        if scenario == "slow_stream":
            parts = fx.stream_bytes(fx.stream_chunks(extra_content_pieces=200))
            return sse(tracked(from_list(parts, state.chunk_delay)))

        if scenario == "gated_stream":
            parts = fx.stream_bytes(fx.stream_chunks())

            async def gated() -> AsyncIterator[bytes]:
                yield parts[0]
                await asyncio.to_thread(state.gate.wait, 10)
                for part in parts[1:]:
                    yield part

            return sse(tracked(gated()))

        if scenario == "abort_stream":
            parts = fx.stream_bytes(fx.stream_chunks())

            async def aborting() -> AsyncIterator[bytes]:
                for part in parts[:3]:
                    yield part
                raise ConnectionAbortedError("fake upstream aborts the stream")

            return sse(tracked(aborting()))

        if scenario == "idle_stream":
            parts = fx.stream_bytes(fx.stream_chunks())

            async def idle() -> AsyncIterator[bytes]:
                yield parts[0]
                await asyncio.sleep(state.slow_seconds)
                for part in parts[1:]:
                    yield part

            return sse(tracked(idle()))

        if scenario == "bad_usage_stream":
            chunks = fx.stream_chunks()
            parts = fx.stream_bytes(chunks)
            broken = dict(chunks[1], usage="not-an-object")
            bad = [
                b"data: {this is not json\n\n",
                fx.sse_event(broken),
                b": keep-alive comment\n\n",
            ]
            return sse(tracked(from_list(parts[:2] + bad + parts[2:])))

        return JSONResponse({"error": {"message": "unknown fake scenario"}}, status_code=500)

    return app
