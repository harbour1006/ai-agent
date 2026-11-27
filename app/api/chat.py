from fastapi import APIRouter, Request
from starlette.responses import Response

from app.core.auth import check_gateway_key
from app.core.proxy import ProxyContext, handle_chat_completions

router = APIRouter()


@router.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Response:
    ctx: ProxyContext = request.app.state.proxy
    check_gateway_key(request.headers, ctx.settings.gateway_api_key)
    return await handle_chat_completions(request, ctx)
