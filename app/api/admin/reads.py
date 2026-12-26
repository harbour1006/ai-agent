"""8B admin reads. Authorization precedes object lookup and filter validation."""

import re
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.api.admin import Manager, forbidden, missing, no_store
from app.api.auth import current_user
from app.core import overview
from app.core.admin_operations import key_version
from app.core.keys import KEY_PREFIX
from app.core.margin import utc
from app.core.tenancy import grant_ids
from app.db import admin_queries as queries
from app.db.models import ApiKey, Customer, User

router = APIRouter(prefix="/api/admin", dependencies=[Depends(no_store)])


async def reader(request: Request) -> User:
    actor = await current_user(request)
    if actor.role not in ("super_admin", "operator", "finance"):
        raise forbidden()
    return actor


def period(
    first: Annotated[date | None, Query(alias="from")] = None,
    last: Annotated[date | None, Query(alias="to")] = None,
) -> overview.Period:
    return overview.Period.resolve(first, last)


Reader = Annotated[User, Depends(reader)]
Range = Annotated[overview.Period, Depends(period)]


class Paging(BaseModel):
    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: int = Field(default=20, ge=1, le=100)
    q: str = Field(default="", max_length=200)

    @field_validator("q")
    @classmethod
    def validate_query(cls, value: str) -> str:
        if re.search(re.escape(KEY_PREFIX) + r"[\w-]{32}", value) or "\0" in value:
            raise ValueError("invalid search")
        return value


class CustomerFilters(Paging):
    status: Literal["", "active", "disabled"] = ""


class KeyFilters(Paging):
    status: Literal["", "active", "revoked"] = ""
    customer_id: UUID | None = None


def key_item(key: ApiKey, customer_name: str, customer_status: str) -> dict:
    return {
        "id": key.id,
        "name": key.name,
        "customer_id": key.customer_id,
        "customer_name": customer_name,
        "customer_status": customer_status,
        "masked_key": f"{key.key_prefix}…{key.key_last4}",
        "status": key.status,
        "allowed_models": key.allowed_models,
        "rpm_limit": key.rpm_limit,
        "concurrency_limit": key.concurrency_limit,
        "created_at": utc(key.created_at),
        "last_used_at": utc(key.last_used_at) if key.last_used_at else None,
        "revoked_at": utc(key.revoked_at) if key.revoked_at else None,
        "version": key_version(key),
    }


@router.get("/overview")
async def dashboard(request: Request, actor: Reader, interval: Range):
    async with request.app.state.sessions() as db:
        return await overview.overview(
            db,
            interval,
            owner=actor.tenant_id,
            include_keys=actor.role in ("super_admin", "operator"),
        )


def customer_view(actor, row):
    if actor.business_open:
        return overview.customer_item(*row)
    item = row[0]
    return dict(id=item.id, name=item.name, status=item.status, created_at=utc(item.created_at))


@router.get("/customers")
async def customers(request: Request, actor: Reader, params: Annotated[CustomerFilters, Query()]):
    async with request.app.state.sessions() as db:
        total, rows = await queries.page_rows(
            db,
            queries.customers(actor.tenant_id, funds=actor.business_open),
            Customer,
            **params.model_dump(),
        )
        return {
            "items": [customer_view(actor, row) for row in rows],
            "total": total,
            "page": params.page,
            "page_size": params.page_size,
        }


@router.get("/customers/{customer_id}")
async def customer(request: Request, actor: Reader, customer_id: UUID):
    async with request.app.state.sessions() as db:
        row = (
            await db.execute(
                queries.customers(actor.tenant_id, funds=actor.business_open).where(
                    Customer.id == customer_id
                )
            )
        ).one_or_none()
        if row is None:
            raise missing()
        return customer_view(actor, row)


@router.get("/customers/{customer_id}/usage")
async def customer_usage(request: Request, actor: Reader, customer_id: UUID, interval: Range):
    async with request.app.state.sessions() as db:
        if (
            await db.scalar(
                select(Customer.id).where(
                    Customer.tenant_id == actor.tenant_id, Customer.id == customer_id
                )
            )
            is None
        ):
            raise missing()
        return await overview.summary(db, interval, customer_id=customer_id)


@router.get("/model-options")
async def models(request: Request, actor: Manager):
    return {"models": await grant_ids(actor, request)}


@router.get("/api-keys")
async def api_keys(request: Request, actor: Manager, params: Annotated[KeyFilters, Query()]):
    async with request.app.state.sessions() as db:
        if params.customer_id and not await db.scalar(
            select(Customer.id).where(
                Customer.tenant_id == actor.tenant_id, Customer.id == params.customer_id
            )
        ):
            raise missing()
        total, rows = await queries.page_rows(
            db,
            queries.keys(actor.tenant_id, params.customer_id),
            ApiKey,
            **params.model_dump(exclude={"customer_id"}),
        )
        if actor.directory_open:
            from app.core.directory import purpose

            marked = await purpose(db, actor.tenant_id, [r[0].id for r in rows])
        return {
            "items": [
                key_item(*row)
                | (
                    {
                        ("ef_callable" if actor.funds_open else "exercise_callable"): row[0].id
                        in marked
                    }
                    if actor.directory_open
                    else {}
                )
                for row in rows
            ],
            "total": total,
            "page": params.page,
            "page_size": params.page_size,
        }


@router.get("/api-keys/{key_id}/usage")
async def key_usage(request: Request, actor: Manager, key_id: UUID, interval: Range):
    async with request.app.state.sessions() as db:
        if (
            await db.scalar(
                select(ApiKey.id).where(ApiKey.tenant_id == actor.tenant_id, ApiKey.id == key_id)
            )
            is None
        ):
            raise missing()
        return await overview.summary(db, interval, key_id=key_id)
