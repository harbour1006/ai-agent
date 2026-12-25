"""GET /v1/models: only the models the calling key may use (STAGE-2-TASKS.md T2.4)."""

from fastapi import APIRouter, Request

from app.core.directory import authenticate, scoped_routes
from app.core.proxy import ProxyContext

router = APIRouter()


@router.get("/v1/models")
async def list_models(request: Request) -> dict:
    ctx: ProxyContext = request.app.state.proxy
    principal = await authenticate(request, ctx)
    return {
        "object": "list",
        "data": [
            {"id": m.id, "object": "model", "created": 0, "owned_by": "gateway"}
            for m in await scoped_routes(request, principal)
            if principal.allows(m.id)
        ],
    }
