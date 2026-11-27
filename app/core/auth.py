"""Temporary single gateway key (stage 1 only, local/intranet development).

Replaced by virtual keys in stage 2.
"""

import hmac

from pydantic import SecretStr
from starlette.datastructures import Headers

from app.core.errors import GatewayError


def check_gateway_key(headers: Headers, expected: SecretStr) -> None:
    scheme, _, token = headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise GatewayError(
            401,
            "You didn't provide an API key. Provide it in the Authorization header "
            "(Authorization: Bearer <API_KEY>).",
            "invalid_request_error",
            "missing_api_key",
        )
    if not hmac.compare_digest(token.encode(), expected.get_secret_value().encode()):
        raise GatewayError(
            401, "Incorrect API key provided.", "invalid_request_error", "invalid_api_key"
        )
