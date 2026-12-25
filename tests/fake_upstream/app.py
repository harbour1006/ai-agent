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
from starlette.types import ASGIApp, Receive, Scope, Send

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
    "hold_stream",  # first chunk, then waits until the test releases it (state.hold)
    "steady_stream",  # a short stream with small delays (concurrency tests)
    "abort_mid_event",  # one event and half of the next, then the connection breaks
    "no_usage_stream",  # a complete stream ([DONE]) whose chunks carry no usage at all
    "no_usage_nonstream",  # a 200 body without usage
    "slow_no_usage_stream",  # like slow_stream, but without usage (as measured in E3)
    "bad_json_nonstream",  # 200 with a body that is not JSON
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
    hold: threading.Semaphore = field(default_factory=lambda: threading.Semaphore(0))
    chunk_delay: float = 0.05
    slow_seconds: float = 5.0
    # Requests currently being served, and the maximum seen (concurrency gate tests).
    in_flight: int = 0
    max_in_flight: int = 0
    webhooks: list[dict] = field(default_factory=list)

    def reset(self) -> None:
        self.requests.clear()
        for event in (self.started, self.finished, self.cancelled, self.gate):
            event.clear()
        self.hold = threading.Semaphore(0)
        self.chunk_delay = 0.05
        self.slow_seconds = 5.0
        self.in_flight = self.max_in_flight = 0
        self.webhooks.clear()

    def bodies(self) -> list[dict]:
        return [json.loads(r.body) for r in self.requests if r.body]


class _InFlightCounter:
    """Pure ASGI: counts chat requests from start until the response is sent or aborted."""

    def __init__(self, app: ASGIApp, state: FakeUpstreamState) -> None:
        self.app = app
        self.state = state

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].endswith("/chat/completions"):
            await self.app(scope, receive, send)
            return
        self.state.in_flight += 1
        self.state.max_in_flight = max(self.state.max_in_flight, self.state.in_flight)
        try:
            await self.app(scope, receive, send)
        finally:
            self.state.in_flight -= 1


def create_fake_upstream(state: FakeUpstreamState) -> FastAPI:
    app = FastAPI()

    app.add_middleware(_InFlightCounter, state=state)

    @app.post("/webhook")
    async def webhook(request: Request) -> Response:
        state.webhooks.append(json.loads(await request.body()))
        return JSONResponse({"errcode": 0, "errmsg": "ok"})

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
            state.started.set()
            deadline = asyncio.get_running_loop().time() + state.slow_seconds
            while asyncio.get_running_loop().time() < deadline:
                if await request.is_disconnected():
                    state.cancelled.set()
                    return Response(status_code=499)
                await asyncio.sleep(0.02)
            state.finished.set()
            return nonstream()

        if scenario == "catalog_hold":
            if json.loads(body).get("stream") is True:
                scenario = "hold_stream"
            else:
                await asyncio.to_thread(state.hold.acquire, True, 20)
                return nonstream()
        if scenario == "cache_e2":
            # UPSTREAM_NOTES E1/E2: 1830 inputs including 1792 cache hits.
            result = fx.nonstream_body()
            result["usage"].update(
                prompt_tokens=1830,
                completion_tokens=30,
                total_tokens=1860,
                prompt_cache_hit_tokens=1792,
                prompt_cache_miss_tokens=38,
                prompt_tokens_details={"cached_tokens": 1792},
                completion_tokens_details={"reasoning_tokens": 0},
            )
            return json_response(json.dumps(result).encode())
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

        if scenario == "hold_stream":
            parts = (
                fx.captured_events("captured_stream_a")
                if request.url.path.startswith("/catalog_hold/")
                else fx.stream_bytes(fx.stream_chunks())
            )

            async def held() -> AsyncIterator[bytes]:
                yield parts[0]
                await asyncio.to_thread(state.hold.acquire, True, 20)
                for part in parts[1:]:
                    yield part

            return sse(tracked(held()))

        if scenario == "steady_stream":
            parts = fx.stream_bytes(fx.stream_chunks())
            return sse(tracked(from_list(parts, state.chunk_delay)))

        if scenario == "abort_mid_event":
            parts = fx.stream_bytes(fx.stream_chunks())

            async def broken() -> AsyncIterator[bytes]:
                yield parts[0] + parts[1][:20]
                raise ConnectionAbortedError("fake upstream aborts mid-event")

            return sse(tracked(broken()))

        if scenario in ("no_usage_stream", "slow_no_usage_stream"):
            extra = 200 if scenario.startswith("slow") else 0
            chunks = [_without_usage(c) for c in fx.stream_chunks(extra_content_pieces=extra)]
            delay = state.chunk_delay if extra else 0.0
            return sse(tracked(from_list(fx.stream_bytes(chunks), delay)))

        if scenario == "no_usage_nonstream":
            body = _without_usage(fx.nonstream_body())
            return json_response(json.dumps(body, ensure_ascii=False).encode())

        if scenario == "bad_json_nonstream":
            return json_response(b"<html>upstream maintenance</html>")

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


def _without_usage(obj: dict) -> dict:
    return {k: v for k, v in obj.items() if k != "usage"}
