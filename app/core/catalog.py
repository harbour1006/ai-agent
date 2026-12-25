"""One approved MoMA route. The channel revision serializes catalogue changes."""

import re
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from sqlalchemy import insert, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased

from app.config import DEFAULT_UPSTREAM_ACCOUNT, ModelConfig, load_models
from app.core.errors import GatewayError
from app.core.keys import KEY_PREFIX
from app.core.tenancy import business_audit_scope
from app.db.models import AuditEvent, GateGroup, GatewayModel, ModelChannel, PriceVersion

FLASH = "deepseek-v4.1-flash"
ACCOUNT = DEFAULT_UPSTREAM_ACCOUNT
CHANNEL = "moma"
URL = "https://zhenze-huhehaote.cmecloud.cn/v1/chat/completions"
FIELDS = ("input", "cached", "output")


class Snapshot(ModelConfig, frozen=True):
    billing_metadata: dict
    enabled: bool
    published: bool


def endpoint(settings):
    fake = settings.model_fake_url
    if not fake:
        if settings.mock_payment_enabled or settings.app_env == "test":
            raise ValueError("fake endpoint required")
        return "standard", URL
    url = make_url(settings.database_url.get_secret_value())
    name = Path(url.database or "").name
    isolated = (
        url.drivername == "sqlite+aiosqlite" and name.endswith(("_test.sqlite3", "_test.db"))
    ) or (url.host == "127.0.0.1" and name.endswith("_test") and not url.query)
    if not (
        settings.mock_payment_enabled or (settings.app_env == "test" and isolated)
    ) or not re.fullmatch(
        r"http://127\.0\.0\.1:[1-9]\d{0,4}/[a-zA-Z0-9_-]+/v1/chat/completions", fake
    ):
        raise ValueError("invalid fake environment")
    return "fake", fake


def credentials_ready(settings):
    key = settings.upstream_keys().get(ACCOUNT)
    return key is not None and bool(key.get_secret_value().strip())


def validate_prices(sale, cost):
    for prices in (sale, cost):
        if prices[1] > prices[0] or any(
            not p.is_finite() or p < 0 or p > Decimal("999999.99") or p.as_tuple().exponent < -2
            for p in prices
        ):
            raise ValueError("invalid price")
    if any(a <= 0 or a < b for a, b in zip(sale, cost, strict=True)):
        raise ValueError("sale below cost or zero")


def prices(version):
    return [getattr(version, k) for k in FIELDS]


def config_prices(route, prefix):
    return [getattr(route, prefix + "_" + k) for k in FIELDS]


def display(values):
    return [format(v, ".2f") for v in values]


def unavailable():
    return GatewayError(503, "模型配置暂不可用", "server_error", "model_unavailable")


async def read_rows(db, settings):
    sale, cost = aliased(PriceVersion), aliased(PriceVersion)
    query = (
        select(ModelChannel, GateGroup, GatewayModel, sale, cost)
        .select_from(ModelChannel)
        .outerjoin(
            GateGroup, (GateGroup.account == ModelChannel.account) & (GateGroup.group == FLASH)
        )
        .outerjoin(GatewayModel, GatewayModel.channel_id == ModelChannel.id)
        .outerjoin(sale, sale.id == GatewayModel.sale_id)
        .outerjoin(cost, cost.id == GatewayModel.cost_id)
        .order_by(GatewayModel.normalized)
    )
    rows = (await db.execute(query)).all()
    tag, _ = endpoint(settings)
    if not rows or not credentials_ready(settings):
        raise ValueError("uninitialized")
    for c, g, m, s, b in rows:
        if not (
            c.id == CHANNEL
            and c.account == ACCOUNT
            and c.endpoint == tag
            and g
            and 1 <= g.capacity <= settings.model_gate_limit
            and m
            and m.upstream_model.lower() == FLASH
            and m.account == ACCOUNT
            and m.gate_group == FLASH
            and s
            and b
        ):
            raise ValueError("incomplete configuration")
        validate_prices(prices(s), prices(b))
    return rows


async def routes(request, db=None, *, include_disabled=False):
    ctx = request.app.state.proxy
    settings = ctx.settings
    if settings.model_config_source == "yaml":
        return settings.models or []
    try:
        if db is None:
            async with request.app.state.sessions() as session:
                rows = await read_rows(session, settings)
        else:
            await db.get(ModelChannel, CHANNEL, with_for_update=True)
            rows = await read_rows(db, settings)
        _, url = endpoint(settings)
        result = []
        for c, g, m, s, b in rows:
            if m.published and (include_disabled or c.enabled):
                result.append(
                    Snapshot(
                        id=m.public_id,
                        upstream_url=url,
                        upstream_model=m.upstream_model,
                        upstream_account=c.account,
                        gate_group=g.group,
                        max_concurrency=g.capacity,
                        default_max_tokens=m.default_max_tokens,
                        enabled=c.enabled,
                        published=m.published,
                        price_input=s.input,
                        price_cached=s.cached,
                        price_output=s.output,
                        cost_input=b.input,
                        cost_cached=b.cached,
                        cost_output=b.output,
                        billing_metadata=dict(
                            config_revision=c.revision,
                            channel_id=c.id,
                            sale_version_id=s.id,
                            cost_version_id=b.id,
                        ),
                    )
                )
        return result
    except (ValueError, SQLAlchemyError):
        ctx.alerter.notify("catalog_unavailable", {})
        raise unavailable() from None


def version(model, kind, values, previous, operator, reason):
    return dict(
        id=uuid4(),
        model_id=model.id,
        kind=kind,
        version=previous.version + 1 if previous else 1,
        operator=operator,
        reason=reason,
        **dict(zip(FIELDS, values, strict=True)),
    )


def new_model(public, name, tokens, published=False):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}", public) or not 1 <= tokens <= 393216:
        raise ValueError("invalid model")
    if re.search(rf"{KEY_PREFIX}[A-Za-z0-9_-]{{32}}", public):
        raise ValueError("invalid public id")
    return GatewayModel(
        id=uuid4(),
        public_id=public,
        normalized=public.lower(),
        name=name,
        default_max_tokens=tokens,
        account=ACCOUNT,
        channel_id=CHANNEL,
        gate_group=FLASH,
        upstream_model=FLASH,
        published=published,
        revision=1,
    )


async def set_prices(db, m, old, sale, cost, operator, reason, restore=None):
    validate_prices(sale, cost)
    changes = {}
    for k, values, prev in zip(("sale", "cost"), (sale, cost), old, strict=True):
        if prev and prices(prev) == values and restore != k:
            continue
        v = version(m, k, values, prev, operator, reason)
        await db.execute(insert(PriceVersion).values(**v))
        setattr(m, k + "_id", v["id"])
        changes[k] = {
            "before": display(prices(prev)) if prev else None,
            "after": display(values),
            "version": str(v["id"]),
        }
    return changes


async def import_models(db, settings, args):
    tag, url = endpoint(settings)
    items = load_models(Path(args.file))
    if not items or not credentials_ready(settings):
        raise ValueError("empty import or missing account")
    caps = {r.max_concurrency or settings.gate_default_concurrency for r in items}
    if len(caps) != 1 or max(caps) > settings.model_gate_limit:
        raise ValueError("gate conflict")
    capacity = caps.pop()
    c = await db.get(ModelChannel, CHANNEL, with_for_update=args.apply)
    initial = c is None
    existing = {}
    if initial:
        c = ModelChannel(
            id=CHANNEL, name="MoMA", account=ACCOUNT, endpoint=tag, enabled=True, revision=0
        )
        g = GateGroup(account=ACCOUNT, group=FLASH, capacity=capacity, revision=1)
    else:
        rows = await read_rows(db, settings)
        g = rows[0][1]
        for _, _, m, s, b in rows:
            existing[m.normalized] = (m, s, b)
    diff = {}
    if initial or g.capacity != capacity:
        diff["capacity"] = [None if initial else g.capacity, capacity]
    pending = []
    for r in items:
        if (
            r.upstream_url != url
            or r.upstream_account != ACCOUNT
            or r.upstream_model.lower() != FLASH
            or r.gate_key != ACCOUNT + ":" + FLASH
        ):
            raise ValueError("unapproved route")
        sale, cost = config_prices(r, "price"), config_prices(r, "cost")
        validate_prices(sale, cost)
        m, s, b = existing.get(r.id.lower(), (None, None, None))
        if m and (m.public_id != r.id or m.upstream_model != r.upstream_model):
            raise ValueError("immutable mapping conflict")
        if not m:
            m = new_model(r.id, r.id, r.default_max_tokens, True)
            m.upstream_model = r.upstream_model
        if (
            not s
            or prices(s) != sale
            or prices(b) != cost
            or m.default_max_tokens != r.default_max_tokens
        ):
            diff["model:" + r.id] = {
                "tokens": [m.default_max_tokens if s else None, r.default_max_tokens],
                "sale": [display(prices(s)) if s else None, display(sale)],
                "cost": [display(prices(b)) if b else None, display(cost)],
                "published": m.published,
            }
            pending.append((m, s, b, sale, cost, r.default_max_tokens))
    print(
        {"revision": c.revision, "diff": diff, "endpoint": tag, "account": ACCOUNT, "group": FLASH}
    )
    if not args.apply or not diff:
        return
    if not initial and args.revision != c.revision or initial and args.revision not in (None, 0):
        raise ValueError("stale revision")
    if not args.operator or not args.reason or not args.reason.strip() or len(args.reason) > 200:
        raise ValueError("operator and reason required")
    if not args.reason.isprintable() or re.search(rf"{KEY_PREFIX}[A-Za-z0-9_-]{{32}}", args.reason):
        raise ValueError("invalid reason")
    c.revision += 1
    if initial:
        db.add_all([c, g])
        await db.flush()
    elif g.capacity != capacity:
        g.revision += 1
        g.capacity = capacity
    for m, s, b, sale, cost, tokens in pending:
        if s:
            m.revision += 1
        m.default_max_tokens = tokens
        diff["model:" + m.public_id]["versions"] = await set_prices(
            db, m, (s, b), sale, cost, args.operator, args.reason
        )
        db.add(m)
    db.add(
        AuditEvent(
            identity_scope=business_audit_scope(db),
            operator=args.operator,
            action="models.import",
            object_type="channel",
            object_id=c.id,
            details={"revision": c.revision, "diff": diff, "reason": args.reason, "source": "cli"},
        )
    )
