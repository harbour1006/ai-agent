"""Customer and virtual credential changes authenticated by the 8A web session."""

import re
from contextlib import asynccontextmanager
from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.exc import SQLAlchemyError

from app.api.admin import missing, no_store, write
from app.core.admin_operations import AdminOperations
from app.core.catalog import routes
from app.core.errors import GatewayError
from app.core.keys import KEY_PREFIX
from app.db.repo import ManagementConflict, NotFoundError

router = APIRouter(prefix="/api/admin", dependencies=[Depends(no_store)])
Limit = Annotated[int, Field(strict=True, gt=0, le=2_147_483_647)]
ModelId = Annotated[str, Field(min_length=1)]


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NewCustomer(Empty):
    name: str = Field(min_length=1, max_length=200)

    @field_validator("name")
    @classmethod
    def safe_name(cls, value: str) -> str:
        if not value.isprintable() or re.search(rf"{KEY_PREFIX}[A-Za-z0-9_-]{{32}}", value):
            raise ValueError("Invalid name")
        return value


class NewKey(NewCustomer):
    customer_id: UUID
    allowed_models: list[ModelId] = Field(min_length=1)
    rpm_limit: Limit = 60
    concurrency_limit: Limit = 5


class KeyEdit(Empty):
    version: str = Field(min_length=1, max_length=128)
    allowed_models: list[ModelId] | None = None
    rpm_limit: Limit | None = None
    concurrency_limit: Limit | None = None

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        changes = self.model_fields_set - {"version"}
        if not changes or any(getattr(self, field) is None for field in changes):
            raise ValueError("Expected non-null changes")
        return self


def _token(request: Request) -> str:
    values = request.headers.getlist("idempotency-key")
    if len(values) != 1 or not re.fullmatch(r"[!-+\--~]{1,128}", values[0]):
        raise GatewayError(
            400, "缺少有效的提交标识", "invalid_request_error", "invalid_idempotency_key"
        )
    return values[0]


@asynccontextmanager
async def _operation(request: Request):
    try:
        async with write(request) as (db, actor):
            models = (
                await routes(request, db)
                if request.url.path.endswith("/api-keys") or request.method == "PATCH"
                else []
            )
            yield AdminOperations(db, actor, [model.id for model in models])
    except NotFoundError:
        raise missing() from None
    except ManagementConflict as exc:
        if str(exc) == "customer_policy_conflict":
            raise GatewayError(
                409, "超出客户授权或有效 Key 数量上限", "invalid_request_error", str(exc)
            ) from None
        message = "客户已停用" if str(exc) == "customer_disabled" else "此 Key 已吊销"
        raise GatewayError(409, message, "invalid_request_error", str(exc)) from None
    except (SQLAlchemyError, RuntimeError):
        # Never expose SQL parameters or the result of an uncommitted issuance.
        raise GatewayError(
            500, "操作未确认，请刷新核实", "server_error", "admin_write_failed"
        ) from None


@router.post("/customers")
async def create_customer(request: Request, body: NewCustomer):
    async with _operation(request) as operations:
        return await operations.create_customer(_token(request), body.name)


@router.post("/customers/{customer_id}/disable")
async def disable(request: Request, customer_id: UUID, body: Empty):
    async with _operation(request) as operations:
        await operations.changes.set_customer_status(customer_id, False)
    return {"ok": True}


@router.post("/customers/{customer_id}/enable")
async def enable(request: Request, customer_id: UUID, body: Empty):
    async with _operation(request) as operations:
        await operations.changes.set_customer_status(customer_id, True)
    return {"ok": True}


@router.post("/api-keys")
async def issue_key(request: Request, body: NewKey):
    async with _operation(request) as operations:
        return await operations.issue_key(_token(request), **body.model_dump())


@router.patch("/api-keys/{key_id}")
async def edit_key(request: Request, key_id: UUID, body: KeyEdit):
    async with _operation(request) as operations:
        await operations.update_key(key_id, **body.model_dump())
    return {"ok": True}


@router.post("/api-keys/{key_id}/revoke")
async def revoke(request: Request, key_id: UUID, body: Empty):
    async with _operation(request) as operations:
        await operations.changes.revoke_key(key_id)
    return {"ok": True}
