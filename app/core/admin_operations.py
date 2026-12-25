"""Web-specific policy on top of the transactional customer/key repository."""

import hashlib
import json
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import GatewayError
from app.db.models import AdminIdempotencyRecord, ApiKey, Customer, User
from app.db.repo import Management, key_settings


def _digest(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def key_version(key: ApiKey) -> str:
    # Neither usage activity nor credentials take part in optimistic concurrency.
    return _digest({"id": str(key.id), "status": key.status, **key_settings(key)})


class AdminOperations:
    """The 8A write context locks and revalidates the actor before any replay lookup."""

    def __init__(self, db: AsyncSession, actor: User, model_ids: list[str]):
        self.db = db
        self.actor = actor
        self.models = {model.lower(): model for model in model_ids}
        self.changes = Management(db, str(actor.id), owner=actor.tenant_id, web=True)

    async def _submission(self, action: str, token: str, payload: dict) -> AdminIdempotencyRecord:
        # The actor row lock serializes all sessions of this actor. The composite PK is
        # a second safeguard; the record is only added alongside a successful operation.
        digest = hashlib.sha256(token.encode()).hexdigest()
        existing = await self.db.get(AdminIdempotencyRecord, (self.actor.id, action, digest))
        if not self.actor.tenant_id:
            raise GatewayError(403, "无权执行此操作", "permission_error", "forbidden")
        payload_digest = _digest({"tenant": str(self.actor.tenant_id), "payload": payload})
        if existing:
            if existing.payload_digest != payload_digest and not (
                self.actor.business_open and existing.payload_digest == _digest(payload)
            ):
                raise GatewayError(
                    409, "提交标识已用于其他参数", "invalid_request_error", "idempotency_conflict"
                )
            target = existing.resource_id
            if action == "directory.change" and self.actor.directory_open:
                from app.db.models import TenantModel

                query = select(TenantModel.id).where(
                    TenantModel.id == target,
                    TenantModel.tenant_id == self.actor.tenant_id,
                    TenantModel.normalized == payload.get("id", "").lower(),
                )
            elif action in ("customer.create", "policy.save"):
                query = select(Customer.id).where(
                    Customer.id == target, Customer.tenant_id == self.actor.tenant_id
                )
                if action == "policy.save" and str(target) != payload["customer"]:
                    raise GatewayError(
                        409, "回执不一致", "invalid_request_error", "receipt_conflict"
                    )
            elif action in ("key.issue", "console.issue", "console.revoke"):
                cid = UUID(payload["customer_id"] if action == "key.issue" else payload["customer"])
                query = select(ApiKey.id).where(
                    ApiKey.id == target,
                    ApiKey.tenant_id == self.actor.tenant_id,
                    ApiKey.customer_id == cid,
                )
                if (
                    self.actor.customer_id
                    and self.actor.customer_id != cid
                    or action == "console.revoke"
                    and str(target) != payload["key"]
                ):
                    raise GatewayError(
                        409, "回执不一致", "invalid_request_error", "receipt_conflict"
                    )
            else:
                return existing
            if not await self.db.scalar(query):
                raise GatewayError(409, "回执不一致", "invalid_request_error", "receipt_conflict")
            return existing
        return AdminIdempotencyRecord(
            actor_id=self.actor.id,
            action=action,
            idempotency_digest=digest,
            payload_digest=payload_digest,
        )

    async def create_customer(self, token: str, name: str) -> dict:
        record = await self._submission("customer.create", token, {"name": name})
        if record.resource_id:
            return {"id": record.resource_id, "name": name, "replayed": True}
        customer = await self.changes.create_customer(name)
        record.resource_id = customer.id
        self.db.add(record)
        return {"id": customer.id, "name": customer.name, "replayed": False}

    def _allowed(self, requested: list[str], current: list[str]) -> list[str]:
        ids = dict.fromkeys(model.lower() for model in requested)
        if "*" in ids:
            if not self.actor.business_open or (
                self.actor.role != "super_admin" and "*" not in current
            ):
                raise GatewayError(
                    403, "仅超级管理员可授予全部模型", "permission_error", "forbidden"
                )
            if len(ids) != 1:
                raise GatewayError(
                    400, "全部模型不能与其他模型混选", "invalid_request_error", "invalid_models"
                )
            return ["*"]
        # Explicit legacy IDs can be kept or removed but cannot be newly added.
        known = (
            {model.lower(): model for model in current} | self.models
            if self.actor.business_open
            else self.models
        )
        if not ids.keys() <= known.keys():
            raise GatewayError(400, "包含未配置的模型", "invalid_request_error", "invalid_models")
        return [known[model] for model in ids]

    async def issue_key(
        self,
        token: str,
        customer_id: UUID,
        name: str,
        allowed_models: list[str],
        rpm_limit: int,
        concurrency_limit: int,
    ) -> dict:
        payload = {
            "customer_id": str(customer_id),
            "name": name,
            "allowed_models": sorted({m.lower() for m in allowed_models}),
            "rpm_limit": rpm_limit,
            "concurrency_limit": concurrency_limit,
        }
        if not await self.db.scalar(
            select(Customer.id).where(
                Customer.tenant_id == self.actor.tenant_id, Customer.id == customer_id
            )
        ):
            raise GatewayError(404, "对象不存在", "invalid_request_error", "not_found")
        record = await self._submission("key.issue", token, payload)
        if record.resource_id:
            return {"id": record.resource_id, "plaintext": None, "replayed": True}
        models = self._allowed(allowed_models, [])
        key, plaintext = await self.changes.issue_key(
            customer_id, name, models, rpm_limit, concurrency_limit
        )
        record.resource_id = key.id
        self.db.add(record)
        return {"id": key.id, "plaintext": plaintext, "replayed": False}

    async def update_key(
        self,
        key_id: UUID,
        version: str,
        allowed_models: list[str] | None = None,
        rpm_limit: int | None = None,
        concurrency_limit: int | None = None,
    ) -> None:
        key = await self.changes.editable_key(key_id)
        if version != key_version(key):
            raise GatewayError(
                409, "配置已变更，请刷新后再试", "invalid_request_error", "stale_version"
            )
        if allowed_models is not None:
            allowed_models = self._allowed(allowed_models, key.allowed_models)
        await self.changes.update_key(
            key,
            rpm_limit=rpm_limit,
            concurrency_limit=concurrency_limit,
            allowed_models=allowed_models,
        )
