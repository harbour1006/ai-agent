"""Single-call EF sample. Write only synthetic billing facts, never headers or chat text."""

import json
import os
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import Request
from starlette.responses import JSONResponse

from tests.fixtures import upstream as fx


async def export_sample(request: Request):
    # The EF launcher generates the local bindings after the fake starts.
    credential = next(
        (
            c
            for c in json.loads(os.environ["MT_C_INFERENCE"])
            if request.headers.get("authorization") == "Bearer " + c["secret"]
        ),
        None,
    )
    body = await request.json()
    if not credential or body.get("model") != "deepseek-v4.1-flash" or body.get("stream"):
        return JSONResponse({}, status_code=400)
    rid = str(uuid4())
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    # E response shape, synthetic 37/50 metering with unambiguous zero think/cache.
    response = json.loads(fx.captured_body("captured_nonstream_e"))
    response.update(id=f"chatcmpl-{uuid4()}", created=int(now.timestamp()))
    response["choices"][0].update(finish_reason="length")
    response["choices"][0]["message"].update(reasoning_content="", content="test")
    response["usage"].update(
        completion_tokens=50, total_tokens=87, completion_tokens_details={"reasoning_tokens": 0}
    )
    row = dict(
        requestId=rid,
        inferenceName=body["model"],
        startTime=now.strftime("%F %T"),
        promptTokens=37,
        completionTokens=50,
        totalTokens=87,
        thinkTokens=0,
        implicitlyCacheTokens=0,
        explicitCacheTokens=0,
        statusCode=200,
        callResult=True,
    )
    root = Path(os.environ["PORTAL_TEST_DIR"])
    with (root / f"{UUID(credential['tenant'])}.jsonl").open("a", encoding="utf-8") as out:
        print(json.dumps(dict(subject=credential["subject"], row=row)), file=out)
    headers = {**fx.captured_headers("captured_nonstream_e"), "x-request-id": rid}
    return JSONResponse(response, headers=headers)
