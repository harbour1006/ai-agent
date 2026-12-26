"""Opt-in aggregate access policy. Changes serialize with every issuer on Customer."""

from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api.admin import Manager, forbidden, missing, no_store, write
from app.api.admin.writes import Empty, Limit, NewCustomer, _token
from app.core.admin_operations import AdminOperations
from app.core.audit import record_audit
from app.core.directory import confirmed, grant_type
from app.core.errors import GatewayError
from app.core.tenancy import grant_ids
from app.db.models import KEY_ACTIVE, ApiKey, Customer, CustomerPolicy
from app.db.repo import key_settings


async def policy_guard():
    try:
        yield
    except (RuntimeError, SQLAlchemyError):
        raise GatewayError(
            503, "策略操作未确认，请刷新核实", "server_error", "policy_unavailable"
        ) from None


router = APIRouter(
    prefix="/api/admin/customers", dependencies=[Depends(no_store), Depends(policy_guard)]
)


def conflict(message="授权策略已变化，请刷新后重试"):
    return GatewayError(409, message, "invalid_request_error", "customer_policy_conflict")


class Confirmation(Empty):
    confirmed: bool = Field(strict=True)

    @field_validator("confirmed")
    @classmethod
    def confirm(cls, value):
        if not value:
            raise ValueError("must confirm")
        return value


class PolicyChange(Confirmation):
    allow_balance: bool | None = Field(None, strict=True)
    allow_topup: bool | None = Field(None, strict=True)
    revision: int = Field(strict=True, ge=0, le=2147483646)
    self_service: bool = Field(strict=True)
    allowed_models: list[str] = Field(min_length=1)
    rpm_limit: Limit
    concurrency_limit: Limit
    max_keys: Limit
    reason: str = Field(min_length=1, max_length=200)

    @field_validator("reason")
    @classmethod
    def reason_valid(cls, value):
        return NewCustomer.safe_name(value)


async def active_keys(db, cid, tenant_id):
    return (
        await db.scalars(
            select(ApiKey)
            .where(
                ApiKey.tenant_id == tenant_id,
                ApiKey.customer_id == cid,
                ApiKey.status == KEY_ACTIVE,
            )
            .order_by(ApiKey.created_at, ApiKey.id)
        )
    ).all()


def settings(policy):
    if not policy:
        return dict(
            revision=0,
            self_service=False,
            allowed_models=[],
            rpm_limit=60,
            concurrency_limit=5,
            max_keys=3,
        )
    return {
        k: getattr(policy, k)
        for k in PolicyChange.model_fields
        if k not in ("confirmed", "reason", "allow_balance", "allow_topup")
    }


@router.get("/{customer_id}/access-policy")
async def read_policy(request: Request, actor: Manager, customer_id: UUID):
    available_models = await grant_ids(actor, request)
    async with request.app.state.sessions() as db:
        if not await db.scalar(
            select(Customer.id).where(
                Customer.id == customer_id, Customer.tenant_id == actor.tenant_id
            )
        ):
            raise missing()
        policy = await db.scalar(
            select(CustomerPolicy).where(
                CustomerPolicy.tenant_id == actor.tenant_id,
                CustomerPolicy.customer_id == customer_id,
            )
        )
        keys = await active_keys(db, customer_id, actor.tenant_id)
        permissions = {}
        if actor.funds_open and actor.directory_open:
            grant = await db.get(grant_type(db), customer_id)
            permissions = dict(
                allow_balance=bool(grant and grant.allow_balance),
                allow_topup=bool(grant and grant.allow_topup),
            )
        return dict(
            **permissions,
            **(
                {"confirmed": await confirmed(db, actor.tenant_id, policy)}
                if actor.directory_open
                else {}
            ),
            configured=policy is not None,
            **settings(policy),
            active_keys=len(keys),
            keys=[dict(id=k.id, name=k.name, **key_settings(k)) for k in keys],
            available_models=available_models,
        )


@router.post("/{customer_id}/access-policy")
async def update_policy(request: Request, customer_id: UUID, body: PolicyChange):
    async with write(request) as (db, actor):
        if actor.role != "super_admin":
            raise forbidden()
        if not await db.scalar(
            select(Customer.id).where(
                Customer.id == customer_id, Customer.tenant_id == actor.tenant_id
            )
        ):
            raise missing()
        permission_fields = {"allow_balance", "allow_topup"}
        if (
            not (actor.funds_open and actor.directory_open)
            and body.model_fields_set & permission_fields
        ):
            raise forbidden()
        record = await AdminOperations(db, actor, [])._submission(
            "policy.save",
            _token(request),
            dict(customer=str(customer_id), **body.model_dump(exclude_none=True)),
        )
        if record.resource_id:
            return {"replayed": True, "revision": body.revision + 1}
        # Same catalogue -> customer lock order as administration and CLI Key issuance.
        available = {m.lower(): m for m in await grant_ids(actor, request, db)}
        customer = await db.scalar(
            select(Customer)
            .where(Customer.id == customer_id, Customer.tenant_id == actor.tenant_id)
            .with_for_update()
        )
        if not customer:
            raise missing()
        if customer.status != "active":
            raise conflict("客户已停用")
        policy = await db.scalar(
            select(CustomerPolicy).where(
                CustomerPolicy.tenant_id == actor.tenant_id,
                CustomerPolicy.customer_id == customer_id,
            )
        )
        before = settings(policy)
        if body.revision != before["revision"]:
            raise conflict()
        known = (
            {m.lower(): m for m in before["allowed_models"]} | available
            if actor.business_open
            else available
        )
        ids = list(dict.fromkeys(m.lower() for m in body.allowed_models))
        if "*" in ids or any(m not in known for m in ids):
            raise conflict("不能授权未上架或未知模型")
        if not policy:
            policy = CustomerPolicy(tenant_id=actor.tenant_id, customer_id=customer_id)
        policy.allowed_models = [known[m] for m in ids]
        policy.revision = body.revision + 1
        policy.self_service = body.self_service
        policy.rpm_limit = body.rpm_limit
        policy.concurrency_limit = body.concurrency_limit
        policy.max_keys = body.max_keys
        keys = await active_keys(db, customer_id, actor.tenant_id)
        if len(keys) > policy.max_keys or any(
            not policy.permits(k.allowed_models, k.rpm_limit, k.concurrency_limit) for k in keys
        ):
            raise conflict("有效 Key 数量、模型或限额与新策略冲突，请先调整已有 Key")
        record.resource_id = customer_id
        db.add_all([policy, record])
        if actor.directory_open:
            if not db.info["exercise"].permits(actor.tenant_id, customer_id):
                raise forbidden()
            await db.flush()
            grant = await db.get(grant_type(db), customer_id)
            if grant:
                grant.revision = policy.revision
                grant.epoch += 1
            else:
                grant = grant_type(db)(
                    tenant_id=actor.tenant_id, customer_id=customer_id, revision=policy.revision
                )
                db.add(grant)
            if actor.funds_open:
                grant.allow_balance = bool(body.allow_balance)
                grant.allow_topup = bool(body.allow_topup)
        record_audit(
            db,
            str(actor.id),
            "policy.save",
            "customer",
            customer_id,
            {
                "source": "web",
                "before": before,
                "after": settings(policy)
                | body.model_dump(include=permission_fields, exclude_none=True),
                "reason": body.reason,
                "active_keys": len(keys),
            },
        )
        return {"replayed": False, "revision": policy.revision}
