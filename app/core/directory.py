"""Tenant-scoped directory. Legacy models and version tables are never queried here."""

from collections import defaultdict
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.core import audit, catalog
from app.core.errors import GatewayError
from app.db.models import (
    ApiKey,
    CustomerPolicy,
    ExerciseKey,
    PurchasePermit,
    TenantDirectory,
    TenantModel,
    TenantPrice,
    TestGrant,
)


class Route(catalog.Snapshot):
    tenant: UUID
    permit_generation: int
    model_generation: int
    physical_revision: int
    binding_version: int
    model_uuid: UUID


def grant_type(db):
    from app.db.models import FundsGrant

    return FundsGrant if db.info.get("operating") else TestGrant


def key_type(db):
    from app.db.models import OperatingKey

    return OperatingKey if db.info.get("operating") else ExerciseKey


async def confirmed(db, owner, policy):
    if not policy or policy.tenant_id != owner:
        return False
    grant = await db.get(grant_type(db), policy.customer_id)
    return bool(grant and grant.tenant_id == owner and grant.revision == policy.revision)


async def purpose(db, owner, ids):
    k = key_type(db)
    return set(await db.scalars(select(k.key_id).where(k.tenant_id == owner, k.key_id.in_(ids))))


async def advance(db, cid):
    grant = await db.get(grant_type(db), cid)
    if grant:
        grant.epoch += 1


async def lock_directory(db, tid, *, write=False):
    directory = await db.get(TenantDirectory, tid, with_for_update={"read": not write})
    if not directory:
        raise catalog.unavailable()
    return directory


async def rows(db, tid):
    models = (
        await db.scalars(
            select(TenantModel).where(TenantModel.tenant_id == tid).order_by(TenantModel.normalized)
        )
    ).all()
    history = defaultdict(list)
    for price in await db.scalars(
        select(TenantPrice)
        .where(TenantPrice.tenant_id == tid)
        .order_by(TenantPrice.version.desc(), TenantPrice.created_at.desc())
    ):
        history[price.model_id].append(price)
    result = []
    for m in models:
        versions = history[m.id]
        s, b = (next((v for v in versions if v.kind == k), None) for k in ("sale", "cost"))
        if not s or not b:
            raise catalog.unavailable()
        catalog.validate_prices(catalog.prices(s), catalog.prices(b))
        result.append((m, s, b, versions))
    return result


async def list_directory(db, actor):
    tid = actor.tenant_id
    service = db.info["exercise"].service
    p = await db.get(PurchasePermit, tid, with_for_update={"read": True})
    directory = await lock_directory(db, tid)
    try:
        await service.resolve(db, tid)
        ready = True
    except GatewayError:
        ready = False
    admin = actor.role == "super_admin"
    financial = actor.role in ("finance", "super_admin")
    result = dict(
        revision=directory.revision,
        writable=admin,
        models=[],
        channel=dict(name="MoMA", enabled=p.enabled and p.permitted, ready=ready),
    )
    grants = []
    if admin:
        grants = [
            {x.lower() for x in ids}
            for ids in await db.scalars(
                select(ApiKey.allowed_models).where(
                    ApiKey.tenant_id == tid, ApiKey.status == "active"
                )
            )
        ]
    for m, s, b, versions in await rows(db, tid):
        item = dict(
            id=m.public_id,
            name=m.name,
            published=m.published,
            default_max_tokens=m.default_max_tokens,
            sale=catalog.display(catalog.prices(s)),
            history=[],
        )
        if financial:
            item["cost"] = catalog.display(catalog.prices(b))
        if admin:
            item.update(
                upstream_model=catalog.FLASH,
                explicit_keys=sum(m.normalized in grant for grant in grants),
                wildcard_keys=0,
            )
        for v in versions:
            if v.kind == "sale" or financial:
                entry = dict(
                    id=str(v.id),
                    kind=v.kind,
                    version=v.version,
                    prices=catalog.display(catalog.prices(v)),
                    created_at=v.created_at,
                )
                if admin:
                    entry["reason"] = v.reason
                item["history"].append(entry)
        result["models"].append(item)
    return result


async def publish(db, actor, cmd, record):
    tid = actor.tenant_id
    if cmd.action in ("capacity", "disable", "enable"):
        raise GatewayError(403, "请通过采购管理操作", "permission_error", "forbidden")
    p = await db.get(PurchasePermit, tid, with_for_update={"read": True})
    directory = await lock_directory(db, tid, write=True)
    if directory.revision != cmd.revision:
        raise GatewayError(409, "目录已变化，请刷新", "invalid_request_error", "stale_revision")
    data = next((row for row in await rows(db, tid) if row[0].normalized == cmd.id.lower()), None)
    if cmd.action == "create":
        if data:
            raise GatewayError(409, "模型已存在", "invalid_request_error", "conflict")
        m = TenantModel(
            tenant_id=tid,
            public_id=cmd.id,
            normalized=cmd.id.lower(),
            name=cmd.name,
            default_max_tokens=cmd.default_max_tokens,
        )
        db.add(m)
        await db.flush()
        s = b = None
        versions = []
    elif data:
        m, s, b, versions = data
    else:
        raise GatewayError(404, "对象不存在", "invalid_request_error", "not_found")
    if cmd.action in ("create", "restore", "prices"):
        restore = None
        if cmd.action == "restore":
            target = next((v for v in versions if v.id == cmd.version_id), None)
            if not target:
                raise GatewayError(404, "对象不存在", "invalid_request_error", "not_found")
            restore = target.kind
            sale = catalog.prices(target if restore == "sale" else s)
            cost = catalog.prices(target if restore == "cost" else b)
        else:
            sale, cost = list(map(Decimal, cmd.sale)), list(map(Decimal, cmd.cost))
        catalog.validate_prices(sale, cost)
        changed = False
        for kind, values, old in [("sale", sale, s), ("cost", cost, b)]:
            if old and catalog.prices(old) == values and restore != kind:
                continue
            db.add(
                TenantPrice(
                    tenant_id=tid,
                    **catalog.version(m, kind, values, old, str(actor.id), cmd.reason),
                )
            )
            changed = True
        if not changed:
            raise ValueError
    elif cmd.action == "edit":
        m.name = cmd.name
        m.default_max_tokens = cmd.default_max_tokens
        m.generation += 1
    else:
        desired = cmd.action == "publish"
        if desired:
            await db.info["exercise"].service.resolve(db, p.tenant_id)
        if desired == m.published:
            raise ValueError
        m.published = desired
        m.generation += 1
    directory.revision += 1
    record.resource_id = m.id
    db.add(record)
    audit.record_audit(
        db,
        str(actor.id),
        "catalog." + cmd.action,
        "model",
        m.id,
        {"source": "web", "reason": cmd.reason, "revision": directory.revision},
    )
    return {"replayed": False}


async def routes(db, tid, *, management=False):
    service = db.info["exercise"].service
    try:
        await db.get(PurchasePermit, tid, with_for_update={"read": True})
        directory = await lock_directory(db, tid)
        try:
            p, ref = await service.resolve(db, tid)
        except GatewayError:
            if management:
                return []
            raise
        return [
            Route(
                id=m.public_id,
                tenant=tid,
                model_uuid=m.id,
                upstream_account="moma-" + p.subject.hex,
                gate_group=catalog.FLASH,
                upstream_model=catalog.FLASH,
                upstream_url=service.url,
                enabled=True,
                published=True,
                default_max_tokens=m.default_max_tokens,
                price_input=s.input,
                price_cached=s.cached,
                price_output=s.output,
                cost_input=b.input,
                cost_cached=b.cached,
                cost_output=b.output,
                max_concurrency=service.capacity(p),
                physical_revision=p.revision,
                permit_generation=p.generation,
                model_generation=m.generation,
                binding_version=ref.version,
                billing_metadata=dict(
                    config_revision=directory.revision,
                    channel_id=str(tid),
                    sale_version_id=s.id,
                    cost_version_id=b.id,
                ),
            )
            for m, s, b, _ in await rows(db, tid)
            if m.published
        ]
    except (SQLAlchemyError, ValueError):
        raise catalog.unavailable() from None


async def lookup(db, digest):
    from app.db.models import Customer, Tenant
    from app.db.repo import Principal

    runtime = db.info["exercise"]
    k, c, t, g, x, policy = ApiKey, Customer, Tenant, grant_type(db), key_type(db), CustomerPolicy
    row = (
        await db.execute(
            select(k, policy, g.epoch, t.revision)
            .select_from(k)
            .join(c, (k.customer_id == c.id) & (k.tenant_id == c.tenant_id))
            .join(t, t.id == k.tenant_id)
            .join(
                x,
                (x.key_id == k.id)
                & (x.tenant_id == k.tenant_id)
                & (x.customer_id == k.customer_id),
            )
            .join(g, (g.customer_id == k.customer_id) & (g.tenant_id == k.tenant_id))
            .join(
                policy,
                (policy.customer_id == k.customer_id)
                & (policy.tenant_id == k.tenant_id)
                & (g.revision == policy.revision),
            )
            .where(
                k.key_hash == digest,
                k.status == "active",
                c.status == "active",
                t.status == "active",
                t.onboarded,
                ~t.self_operated,
                t.id.in_(runtime.owners),
            )
        )
    ).one_or_none()
    if not row:
        return None
    key, p, epoch, revision = row
    if not runtime.permits(key.tenant_id, key.customer_id) or not p.permits(
        key.allowed_models, key.rpm_limit, key.concurrency_limit
    ):
        return None
    return Principal(
        key.id,
        key.customer_id,
        key.key_hash,
        tuple(key.allowed_models),
        key.rpm_limit,
        key.concurrency_limit,
        tenant_id=key.tenant_id,
        authorization_epoch=(epoch, p.revision, revision),
        customer_models=tuple(m.lower() for m in p.allowed_models),
        customer_rpm=p.rpm_limit,
        customer_concurrency=p.concurrency_limit,
    )


async def authenticate(request, ctx):
    from app.core.auth import bearer_token, invalid_api_key
    from app.core.keys import hash_key

    runtime = ctx.exercise
    if runtime:
        if "tenant_id" in request.query_params:
            raise GatewayError(400, "Invalid scope", "invalid_request_error", "invalid_request")
        token = bearer_token(request.headers)
        if not token:
            raise invalid_api_key()
        try:
            async with runtime.primary.begin() as db:
                principal = await lookup(db, hash_key(token))
                if principal:
                    from sqlalchemy import update

                    from app.db.models import utcnow

                    await db.execute(
                        update(ApiKey)
                        .where(
                            ApiKey.tenant_id == principal.tenant_id, ApiKey.id == principal.key_id
                        )
                        .values(last_used_at=utcnow())
                    )
                    return principal
        except SQLAlchemyError:
            raise catalog.unavailable() from None
    return await ctx.authenticator.authenticate(request.headers)


async def scoped_routes(request, principal, *, include_disabled=False):
    if not principal.tenant_id:
        return await catalog.routes(request, include_disabled=include_disabled)
    try:
        async with request.app.state.exercise.primary.begin() as db:
            return await routes(db, principal.tenant_id)
    except (SQLAlchemyError, GatewayError):
        request.app.state.proxy.alerter.scoped(principal.tenant_id).notify(
            "catalog_unavailable", {}
        )
        raise catalog.unavailable() from None


def hold_snapshot(principal, route):
    return dict(
        owner=str(route.tenant),
        channel=route.billing_metadata["channel_id"],
        key=str(principal.key_id),
        model=route.id.lower(),
        model_uuid=str(route.model_uuid),
        sent_model=route.upstream_model,
        authorization=list(principal.authorization_epoch),
        binding=route.binding_version,
        permit=route.permit_generation,
        pool=route.gate_key,
        model_generation=route.model_generation,
        default_max_tokens=route.default_max_tokens,
        revision=route.billing_metadata["config_revision"],
        sale=str(route.billing_metadata["sale_version_id"]),
        cost=str(route.billing_metadata["cost_version_id"]),
        prices={
            k: str(getattr(route, k))
            for k in (
                "price_input",
                "price_cached",
                "price_output",
                "cost_input",
                "cost_cached",
                "cost_output",
            )
        },
    )


async def final_credential(runtime, principal, route, request_id):
    """Linearization point: reauthorize under the same lock used by management writes."""
    from app.core.auth import invalid_api_key
    from app.core.invitations import lock_admin

    service = runtime.service
    try:
        async with runtime.primary.begin() as db:
            await lock_admin(db)
            current = await lookup(db, principal.key_hash)
            if current != principal or not current.allows(route.id):
                raise invalid_api_key()
            p, ref = await service.resolve(db, principal.tenant_id)
            m = await db.scalar(
                select(TenantModel).where(
                    TenantModel.tenant_id == principal.tenant_id,
                    TenantModel.id == route.model_uuid,
                    TenantModel.published,
                )
            )
            if (
                not m
                or m.generation != route.model_generation
                or p.generation != route.permit_generation
                or ref.version != route.binding_version
                or service.pool(p) != route.gate_key
                or service.url != route.upstream_url
            ):
                raise catalog.unavailable()
            if db.info.get("operating"):
                await runtime.dispatch(db, request_id, principal)
            return service.credential(p, ref)
    except SQLAlchemyError:
        raise catalog.unavailable() from None
