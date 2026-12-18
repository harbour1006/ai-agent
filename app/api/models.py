"""GET /v1/models: only the models the calling key may use (STAGE-2-TASKS.md T2.4)."""

from fastapi import APIRouter, Request

from app.core.catalog import routes
from app.core.proxy import ProxyContext

router = APIRouter()


@router.get("/v1/models")
async def list_models(request: Request) -> dict:
    ctx: ProxyContext = request.app.state.proxy
    principal = await ctx.authenticator.authenticate(request.headers)
    return {
        "object": "list",
        "data": [
            {"id": m.id, "object": "model", "created": 0, "owned_by": "gateway"}
            for m in await routes(request)
            if principal.allows(m.id)
        ],
    }
