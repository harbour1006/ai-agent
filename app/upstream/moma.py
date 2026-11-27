"""MoMA upstream specifics (see docs/UPSTREAM_NOTES.md)."""

from collections.abc import Mapping

from pydantic import SecretStr
from starlette.datastructures import Headers

# Response headers carrying the upstream request id used for reconciliation, in order of
# preference. The newer response shape has no x-modelverse-request-id (UPSTREAM_NOTES, two-shape
# comparison), so x-request-id is the fallback.
MODELVERSE_REQUEST_ID_HEADER = "x-modelverse-request-id"
UPSTREAM_X_REQUEST_ID_HEADER = "x-request-id"


def upstream_request_ids(headers: Mapping[str, str]) -> tuple[str | None, str | None]:
    """Return (upstream request id, raw x-request-id). Either may be None."""
    x_request_id = headers.get(UPSTREAM_X_REQUEST_ID_HEADER)
    return headers.get(MODELVERSE_REQUEST_ID_HEADER) or x_request_id, x_request_id


# Client request headers passed through to the upstream (PRD §8). Everything else is dropped,
# in particular the client's Authorization header.
FORWARDED_REQUEST_HEADERS = ("enableReasoningContent",)


def build_upstream_headers(upstream_api_key: SecretStr, incoming: Headers) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {upstream_api_key.get_secret_value()}",
        "Content-Type": "application/json",
        # Avoid gzip so the SSE bytes we relay are exactly what the upstream produced.
        "Accept-Encoding": "identity",
    }
    for name in FORWARDED_REQUEST_HEADERS:
        value = incoming.get(name)
        if value is not None:
            headers[name] = value
    return headers
