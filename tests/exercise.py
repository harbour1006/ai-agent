"""Explicit local driver only. No Alembic money tables; never installed by app.main:app."""

import asyncio
import os
from pathlib import Path
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    Column,
    DateTime,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Uuid,
    insert,
    select,
    update,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema

from app.core.billing import Settler, to_micro
from app.core.journal import Usage
from app.core.overview import yuan
from app.db.models import Customer, PurchasePermit, Tenant, utcnow
from app.db.repo import HoldResult, SettleResult

meta = MetaData()


def scope():
    return (Column("tenant", Uuid, nullable=False), Column("customer_id", Uuid, nullable=False))


wallet = Table(
    "exercise_wallet",
    meta,
    *scope(),
    Column("balance", BigInteger, nullable=False),
    Column("reserved", BigInteger, nullable=False),
)
wallet.append_constraint(PrimaryKeyConstraint("tenant", "customer_id"))
holds = Table(
    "exercise_holds",
    meta,
    *scope(),
    Column("request_id", String, primary_key=True),
    Column("key_id", Uuid, nullable=False),
    Column("amount_micro", BigInteger, nullable=False),
    Column("snapshot", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("status", String, nullable=False),
)
entries = Table(
    "exercise_entries",
    meta,
    *scope(),
    Column("request_id", String, primary_key=True),
    Column("amount", BigInteger, nullable=False),
    Column("after", BigInteger, nullable=False),
    Column("created", DateTime(timezone=True), nullable=False),
    Column("usage", JSON, nullable=False),
)


def owned(table, owner, cid):
    return (table.c.tenant == owner) & (table.c.customer_id == cid)


class Exercise:
    def __init__(self, allowed, folder, run_id: UUID):
        self.allowed = dict(allowed)  # customer UUID -> tenant UUID
        self.owners = frozenset(self.allowed.values())
        self.folder = Path(folder).resolve()
        self.namespace = "exercise_" + run_id.hex

    def permits(self, owner, cid):
        return bool(owner and self.allowed.get(cid) == owner)

    def _paths(self, settings, url):
        self.folder.mkdir(mode=0o700, exist_ok=True)
        path = self.folder / (self.namespace + ".journal")
        legacy = Path(settings.settlement_journal_path).resolve()
        if (
            path.resolve() == legacy
            or path.is_symlink()
            or (path.exists() and legacy.exists() and path.samefile(legacy))
        ):
            raise ValueError("journal collision")
        file = self.folder / (self.namespace + "_test.sqlite3")
        if file.is_symlink() or file.resolve() == Path(url.database).resolve():
            raise ValueError
        return path, file

    async def start(self, settings, sessions, service, alerter):
        if (
            not service
            or not self.allowed
            or os.environ.get("MT_B_TENANTS")
            or settings.mock_payment_enabled
        ):
            raise ValueError("incompatible rehearsal")
        self.service = service
        self.primary = sessions

        path, file = await asyncio.to_thread(self._paths, settings, sessions.kw["bind"].url)
        async with sessions() as db:
            engine = db.bind
            actual = dict(
                (
                    await db.execute(
                        select(Customer.id, Tenant.id)
                        .select_from(Customer)
                        .join(Tenant)
                        .join(PurchasePermit, PurchasePermit.tenant_id == Tenant.id)
                        .where(
                            Customer.id.in_(self.allowed), ~Tenant.self_operated, Tenant.onboarded
                        )
                    )
                ).all()
            )
            legacy = await db.scalar(select(Tenant.id).where(Tenant.legacy_verified))
            if legacy and not await db.get(PurchasePermit, legacy):
                raise ValueError("missing legacy reservation")
            if actual != self.allowed:
                raise ValueError("unapproved test account")
        self.pg = engine.dialect.name == "postgresql"
        if self.pg:
            async with engine.begin() as db:
                await db.execute(CreateSchema(self.namespace, if_not_exists=True))
            self.engine = engine.execution_options(schema_translate_map={None: self.namespace})
        else:
            self.engine = create_async_engine("sqlite+aiosqlite:///" + str(file))
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as db:
            await db.run_sync(meta.create_all)
            for event in ("UPDATE", "DELETE"):
                if self.pg:
                    table = self.namespace + ".exercise_entries"
                    await db.exec_driver_sql(f"""
                    CREATE OR REPLACE FUNCTION {self.namespace}.protect()
                    RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
                        RAISE EXCEPTION 'append only'; END $$""")
                    await db.exec_driver_sql(f"""
                    CREATE OR REPLACE TRIGGER protect_{event} BEFORE {event}
                    ON {table} FOR EACH ROW EXECUTE FUNCTION {self.namespace}.protect()""")
                else:
                    await db.exec_driver_sql(f"""
                    CREATE TRIGGER IF NOT EXISTS protect_{event}
                    BEFORE {event} ON exercise_entries BEGIN
                        SELECT RAISE(ABORT,'append only'); END""")
            for cid, owner in self.allowed.items():
                if not await db.scalar(
                    select(wallet.c.customer_id).where(owned(wallet, owner, cid))
                ):
                    await db.execute(
                        insert(wallet).values(
                            tenant=owner, customer_id=cid, balance=10000000, reserved=0
                        )
                    )
                    await db.execute(
                        insert(entries).values(
                            tenant=owner,
                            customer_id=cid,
                            request_id="opening:" + str(cid),
                            amount=10000000,
                            after=10000000,
                            created=utcnow(),
                            usage={},
                        )
                    )
        self.settler = Settler(
            self, alerter, settings.model_copy(update={"settlement_journal_path": path})
        )
        await self.settler.recover()
        # Preserve unknown holds; a test operator must check incomplete requests.

    async def close(self):
        await self.settler.aclose()
        if not self.pg:
            await self.engine.dispose()

    async def account(self, owner, cid):
        if not self.permits(owner, cid):
            raise ValueError
        async with self.sessions() as db:
            row = (await db.execute(select(wallet).where(owned(wallet, owner, cid)))).one()
            history = (
                await db.execute(
                    select(entries)
                    .where(owned(entries, owner, cid), entries.c.amount <= 0)
                    .order_by(entries.c.created.desc())
                    .limit(20)
                )
            ).all()
            return dict(
                balance=yuan(row.balance),
                reserved=yuan(row.reserved),
                available=yuan(row.balance - row.reserved),
                items=[
                    dict(
                        request_id=r.request_id,
                        model=r.usage["model"],
                        charged_micro=-r.amount,
                        outcome=r.usage["outcome"],
                    )
                    for r in history
                ],
            )

    async def hold(self, request_id, cid, amount, *, snapshot):
        owner = self.allowed[cid]
        if amount < 0 or snapshot["owner"] != str(owner):
            raise ValueError
        async with self.sessions.begin() as db:
            row = (
                await db.execute(
                    update(wallet)
                    .where(
                        owned(wallet, owner, cid), wallet.c.balance - wallet.c.reserved >= amount
                    )
                    .values(reserved=wallet.c.reserved + amount)
                    .returning(wallet.c.balance, wallet.c.reserved)
                )
            ).one_or_none()
            if not row:
                return HoldResult(False, 0)
            await db.execute(
                insert(holds).values(
                    request_id=request_id,
                    tenant=owner,
                    customer_id=cid,
                    key_id=UUID(snapshot["key"]),
                    amount_micro=amount,
                    created_at=utcnow(),
                    snapshot=snapshot,
                    status="held",
                )
            )
            return HoldResult(True, row.balance - row.reserved + amount)

    async def recovery_owner(self, rid, cid, kid):
        if cid not in self.allowed:
            return False
        async with self.sessions() as db:
            return bool(
                await db.scalar(
                    select(holds.c.request_id).where(
                        owned(holds, self.allowed[cid], cid),
                        holds.c.request_id == rid,
                        holds.c.key_id == kid,
                    )
                )
            )

    async def settle(self, rid, cid, charge, values):
        owner = self.allowed[cid]
        usage = Usage.model_validate(values)
        if (
            usage.request_id != rid
            or usage.customer_id != cid
            or charge < 0
            or charge != to_micro(usage.amount)
        ):
            raise ValueError("identity or charge mismatch")
        async with self.sessions.begin() as db:
            match = (
                owned(holds, owner, cid)
                & (holds.c.request_id == rid)
                & (holds.c.key_id == usage.key_id)
            )
            row = (await db.execute(select(holds).where(match).with_for_update())).one()
            snap = row.snapshot
            if (
                str(usage.sale_version_id) != snap["sale"]
                or str(usage.cost_version_id) != snap["cost"]
                or usage.channel_id != str(owner)
                or usage.model.lower() != snap["model"]
                or (usage.sent_model and usage.sent_model.lower() != snap["sent_model"])
                or usage.config_revision != snap["revision"]
                or any(str(getattr(usage, k)) != v for k, v in snap["prices"].items())
            ):
                raise ValueError("snapshot mismatch")
            if row.status == "settled":
                old = (
                    await db.execute(
                        select(entries).where(
                            owned(entries, owner, cid), entries.c.request_id == rid
                        )
                    )
                ).one()
                if old.amount != -charge or old.usage != usage.model_dump(mode="json"):
                    raise ValueError("different replay")
                return SettleResult(0, None, True)
            if (
                await db.execute(
                    update(holds).where(match, holds.c.status == "held").values(status="settled")
                )
            ).rowcount != 1:
                raise ValueError
            after = (
                await db.execute(
                    update(wallet)
                    .where(owned(wallet, owner, cid), wallet.c.reserved >= row.amount_micro)
                    .values(
                        balance=wallet.c.balance - charge,
                        reserved=wallet.c.reserved - row.amount_micro,
                    )
                    .returning(wallet.c.balance)
                )
            ).scalar_one()
            await db.execute(
                insert(entries).values(
                    request_id=rid,
                    tenant=owner,
                    customer_id=cid,
                    amount=-charge,
                    after=after,
                    created=utcnow(),
                    usage=usage.model_dump(mode="json"),
                )
            )
            return SettleResult(charge, after)
