"""Role-filtered model directory and transactional publishing."""

from collections import defaultdict
from decimal import Decimal
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api.admin import forbidden, no_store, write
from app.api.admin.reads import Reader
from app.api.admin.writes import Empty, NewCustomer, _token
from app.core import catalog as cat
from app.core import directory as scoped
from app.core.admin_operations import AdminOperations
from app.core.errors import GatewayError
from app.db.models import ApiKey, AuditEvent, ModelChannel, PriceVersion

router = APIRouter(prefix="/api/admin", dependencies=[Depends(no_store)])
Price = Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,5})(\.[0-9]{1,2})?$")]
Triple = Annotated[list[Price], Field(min_length=3, max_length=3)]
ACTIONS = {
    "create": {"id", "name", "default_max_tokens", "sale", "cost"},
    "edit": {"id", "name", "default_max_tokens"},
    "prices": {"id", "sale", "cost"},
    "restore": {"id", "version_id"},
    "publish": {"id"},
    "unpublish": {"id"},
    "enable": set(),
    "disable": set(),
    "capacity": {"capacity"},
}


class Change(Empty):
    action: str
    revision: int = Field(strict=True, ge=1)
    confirmed: bool = Field(strict=True)
    reason: str = Field(min_length=1, max_length=200)
    id: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
    name: str | None = Field(None, min_length=1, max_length=200)
    default_max_tokens: int | None = Field(None, strict=True, ge=1, le=393216)
    sale: Triple | None = None
    cost: Triple | None = None
    version_id: UUID | None = None
    capacity: int | None = Field(None, strict=True, ge=1, le=40)

    @model_validator(mode="after")
    def fields(self):
        required = ACTIONS.get(self.action)
        if (
            not self.confirmed
            or required is None
            or self.model_fields_set - {"action", "reason", "revision", "confirmed"} != required
            or any(getattr(self, k) is None for k in required)
        ):
            raise ValueError("invalid fields")
        for text in (self.reason, self.name, self.id):
            if text:
                NewCustomer.safe_name(text)
        return self


def counts(grants, ids):
    return {
        "explicit_keys": sum(bool(g & ids) and "*" not in g for g in grants),
        "wildcard_keys": sum("*" in g for g in grants),
    }


@router.get("/catalog")
async def directory(request: Request, actor: Reader):
    ctx = request.app.state.proxy
    settings = ctx.settings
    if actor.directory_open:
        try:
            async with request.app.state.sessions.begin() as db:
                return await scoped.list_directory(db, actor)
        except (SQLAlchemyError, ValueError):
            raise cat.unavailable() from None
    admin = actor.role == "super_admin"
    financial = actor.role != "operator"
    result = {
        "writable": False,
        "revision": 0,
        "models": [],
        "channel": {"enabled": True, "ready": bool(settings.models), "name": "MoMA"},
    }
    if settings.model_config_source == "yaml":
        for m in settings.models or []:
            item = dict(
                id=m.id,
                name=m.id,
                published=True,
                default_max_tokens=m.default_max_tokens,
                sale=cat.display(cat.config_prices(m, "price")),
                history=[],
            )
            if financial:
                item["cost"] = cat.display(cat.config_prices(m, "cost"))
            result["models"].append(item)
        return result
    try:
        async with request.app.state.sessions.begin() as db:
            await db.get(ModelChannel, cat.CHANNEL, with_for_update={"read": True})
            rows = await cat.read_rows(db, settings)
            c, g, *_ = rows[0]
            result.update(writable=admin, revision=c.revision)
            channel = result["channel"]
            channel.update(name=c.name, enabled=c.enabled, ready=True)
            grants = []
            if admin:
                grants = [
                    {x.lower() for x in group}
                    for group in await db.scalars(
                        select(ApiKey.allowed_models).where(
                            ApiKey.tenant_id == actor.tenant_id, ApiKey.status == "active"
                        )
                    )
                ]
                channel.update(
                    account=c.account,
                    capacity=g.capacity,
                    limit=settings.model_gate_limit,
                    upstream_model=cat.FLASH,
                    **counts(grants, {r[2].normalized for r in rows if r[2].published}),
                )
            history = defaultdict(list)
            query = select(PriceVersion).order_by(PriceVersion.created_at.desc())
            if not financial:
                query = query.where(PriceVersion.kind == "sale")
            for v in await db.scalars(query):
                entry = dict(
                    id=str(v.id),
                    kind=v.kind,
                    version=v.version,
                    prices=cat.display(cat.prices(v)),
                    created_at=v.created_at,
                )
                if admin:
                    entry["reason"] = v.reason
                history[v.model_id].append(entry)
            for _, _, m, s, b in rows:
                item = dict(
                    id=m.public_id,
                    name=m.name,
                    published=m.published,
                    default_max_tokens=m.default_max_tokens,
                    sale=cat.display(cat.prices(s)),
                    history=history[m.id],
                )
                if financial:
                    item["cost"] = cat.display(cat.prices(b))
                if admin:
                    item.update(upstream_model=m.upstream_model, **counts(grants, {m.normalized}))
                result["models"].append(item)
            return result
    except (SQLAlchemyError, ValueError):
        ctx.alerter.notify("catalog_unavailable", {})
        raise cat.unavailable() from None


def conflict():
    return GatewayError(
        409, "目录已变更或模型冲突，请重新加载", "invalid_request_error", "catalog_conflict"
    )


async def apply(db, rows, cmd, operator, limit):
    c, g, *_ = rows[0]
    diff = {}
    action = cmd.action
    if action == "capacity":
        if cmd.capacity > limit:
            raise ValueError("limit")
        diff["capacity"] = [g.capacity, cmd.capacity]
        g.capacity = cmd.capacity
        g.revision += 1
    elif action in ("enable", "disable"):
        diff["enabled"] = [c.enabled, action == "enable"]
        c.enabled = action == "enable"
    else:
        row = next((r for r in rows if r[2].normalized == cmd.id.lower()), None)
        if action == "create":
            if row:
                raise conflict()
            m = cat.new_model(cmd.id, cmd.name, cmd.default_max_tokens)
            s = b = None
            diff.update(name=m.name, default_max_tokens=m.default_max_tokens, published=False)
        else:
            if not row:
                raise conflict()
            _, _, m, s, b = row
            m.revision += 1
        if action == "edit":
            diff.update(
                name=[m.name, cmd.name],
                default_max_tokens=[m.default_max_tokens, cmd.default_max_tokens],
            )
            m.name = cmd.name
            m.default_max_tokens = cmd.default_max_tokens
        elif action in ("publish", "unpublish"):
            diff["published"] = [m.published, action == "publish"]
            m.published = action == "publish"
        else:
            restore = None
            if action == "restore":
                target = await db.get(PriceVersion, cmd.version_id)
                if not target or target.model_id != m.id:
                    raise conflict()
                restore = target.kind
                sale = cat.prices(target if restore == "sale" else s)
                cost = cat.prices(target if restore == "cost" else b)
                diff["restored_from"] = str(target.id)
            else:
                sale = list(map(Decimal, cmd.sale))
                cost = list(map(Decimal, cmd.cost))
            diff.update(
                await cat.set_prices(db, m, (s, b), sale, cost, operator, cmd.reason, restore)
            )
            db.add(m)
    if not diff:
        raise ValueError("no changes")
    c.revision += 1
    return diff


@router.post("/catalog")
async def publish(request: Request, cmd: Change):
    ctx = request.app.state.proxy
    settings = ctx.settings
    try:
        async with write(request) as (db, actor):
            if actor.role != "super_admin" or settings.model_config_source != "database":
                raise forbidden()
            record = await AdminOperations(db, actor, [])._submission(
                "directory.change" if actor.directory_open else "catalog.change",
                _token(request),
                cmd.model_dump(mode="json"),
            )
            if record.resource_id:
                return {"replayed": True}
            if actor.directory_open:
                return await scoped.publish(db, actor, cmd, record)
            c = await db.get(ModelChannel, cat.CHANNEL, with_for_update=True)
            if not c or c.revision != cmd.revision:
                raise conflict()
            rows = await cat.read_rows(db, settings)
            diff = await apply(db, rows, cmd, str(actor.id), settings.model_gate_limit)
            record.resource_id = uuid4()
            db.add_all(
                [
                    record,
                    AuditEvent(
                        identity_scope=str(actor.tenant_id),
                        id=record.resource_id,
                        operator=str(actor.id),
                        action="catalog." + cmd.action,
                        object_type="model" if cmd.id else "channel",
                        object_id=cmd.id or c.id,
                        details={
                            "source": "web",
                            "reason": cmd.reason,
                            "revision": c.revision,
                            "diff": diff,
                        },
                    ),
                ]
            )
            capacity, revision = rows[0][1].capacity, c.revision
        ctx.gate.configure(cat.ACCOUNT + ":" + cat.FLASH, capacity, revision)
        return {"replayed": False}
    except ValueError:
        raise GatewayError(
            400, "请检查售价、成本、缓存价或并发上限", "invalid_request_error", "invalid_catalog"
        ) from None
    except (SQLAlchemyError, RuntimeError):
        raise GatewayError(
            500, "发布未确认，请刷新核实", "server_error", "catalog_write_failed"
        ) from None
