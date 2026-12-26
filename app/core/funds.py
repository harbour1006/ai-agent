"""Administrative money operations. No transaction spans the confirmation dialog."""

import hmac
import re
import secrets
import time
from datetime import UTC
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select

from app.core.admin_operations import AdminOperations, _digest
from app.core.errors import GatewayError
from app.core.keys import KEY_PREFIX
from app.core.overview import yuan
from app.core.tenancy import business_scope
from app.db.models import BalanceHold, Customer, CustomerBalance, LedgerEntry, utcnow
from app.db.repo import post_manual

# Single instance: restart invalidates outstanding previews, never committed receipts.
_SIGNING_SECRET = secrets.token_bytes(32)


def conflict(message="账户状态已变化或预览已失效，请重新预览"):
    return GatewayError(409, message, "invalid_request_error", "funds_conflict")


def check_micro(value):
    if not -(2**63) <= value < 2**63:
        raise GatewayError(400, "金额超出范围", "invalid_request_error", "amount_overflow")
    return value


class Adjustment(BaseModel, extra="forbid"):
    action: Literal["credit", "debit", "reverse"]
    reason: str = Field(min_length=1, max_length=200)
    customer_id: UUID | None = None
    entry_id: UUID | None = None
    amount: str | None = Field(None, max_length=20, pattern=r"^[0-9]{1,13}(\.[0-9]{1,6})?$")

    @model_validator(mode="after")
    def valid(self):
        if (
            not self.reason.isprintable()
            or not self.reason.strip()
            or re.search(
                rf"{re.escape(KEY_PREFIX)}[\w-]{{32}}|Bearer\s+\S+|sk-[\w-]{{16}}",
                self.reason,
                re.I,
            )
        ):
            raise ValueError("invalid reason")
        self.reason = self.reason.strip()
        if self.action == "reverse":
            if not self.entry_id or self.model_fields_set & {"customer_id", "amount"}:
                raise ValueError("expected original only")
        elif (
            not self.customer_id
            or "entry_id" in self.model_fields_set
            or not self.amount
            or not 0 < self.micro() < 2**63
        ):
            raise ValueError("expected positive amount")
        return self

    def micro(self):
        return int(Decimal(self.amount).scaleb(6)) if self.amount else None

    def payload(self):
        return dict(
            action=self.action,
            customer=str(self.customer_id),
            entry=str(self.entry_id),
            micro=self.micro(),
            reason=self.reason,
        )


class Submission(Adjustment):
    confirmed: bool = Field(strict=True)
    risk_confirmed: bool = Field(False, strict=True)
    preview_token: str = Field(min_length=1, max_length=100)


def account(customer, balance, mock):
    return dict(
        customer_id=customer.id,
        name=customer.name,
        status=customer.status,
        balance=yuan(balance.balance_micro) if balance else None,
        reserved=yuan(balance.reserved_micro) if balance else None,
        available=yuan(balance.balance_micro - balance.reserved_micro) if balance else None,
        checked_at=utcnow(),
        mock_enabled=mock,
    )


async def inspect_account(db, cid, mock, *, lock=False):
    if lock:
        # FOR SHARE blocks status edits but permits the FK KEY SHARE acquired by
        # concurrent holds/settlements after they have updated the balance row.
        if not await db.scalar(
            select(Customer.id)
            .where(Customer.id == cid, Customer.tenant_id.in_(business_scope()))
            .with_for_update(read=True)
        ):
            raise GatewayError(404, "客户不存在", "invalid_request_error", "not_found")
        await db.get(CustomerBalance, cid, with_for_update=True)
    # Two independent scalar subqueries: no fan-out, one statement snapshot.
    ledger = (
        select(func.sum(LedgerEntry.amount_micro))
        .where(LedgerEntry.customer_id == cid)
        .scalar_subquery()
    )
    holds = (
        select(func.sum(BalanceHold.amount_micro))
        .where(BalanceHold.customer_id == cid, BalanceHold.status == "held")
        .scalar_subquery()
    )
    row = (
        await db.execute(
            select(Customer, CustomerBalance, ledger, holds)
            .outerjoin(CustomerBalance)
            .where(Customer.id == cid, Customer.tenant_id.in_(business_scope()))
        )
    ).one_or_none()
    if not row:
        raise GatewayError(404, "客户不存在", "invalid_request_error", "not_found")
    customer, balance, total, held = row
    view = account(customer, balance, mock)
    view["consistent"] = bool(
        balance and balance.balance_micro == (total or 0) and balance.reserved_micro == (held or 0)
    )
    return view, balance


def ledger_item(entry, reversed_by, finance, source=None):
    result = dict(
        id=entry.id,
        customer_id=entry.customer_id,
        entry_type=entry.entry_type,
        amount=yuan(entry.amount_micro),
        balance_after=yuan(entry.balance_after_micro),
        created_at=entry.created_at.replace(tzinfo=UTC),
        request_id=entry.request_id,
        order_id=entry.topup_order_id,
        reverses_entry_id=entry.reverses_entry_id,
        reversed_by=reversed_by,
    )
    if finance:
        result.update(reason=entry.reason, operator=entry.operator, source=source or "unknown")
    return result


def signature(actor, cmd, view, balance, issued):
    fingerprint = _digest(
        [
            str(actor.id),
            str(actor.tenant_id),
            str(actor.session_id) if actor.funds_open else "legacy",
            cmd.payload(),
            str(view["customer_id"]),
            view["name"],
            view["status"],
            view["balance"],
            view["reserved"],
            str(balance.updated_at),
            issued,
        ]
    )
    return str(issued) + "." + hmac.digest(_SIGNING_SECRET, fingerprint.encode(), "sha256").hex()


async def scoped_entry(db, actor, eid):
    return await db.scalar(
        select(LedgerEntry)
        .join(Customer, Customer.id == LedgerEntry.customer_id)
        .where(Customer.tenant_id == actor.tenant_id, LedgerEntry.id == eid)
    )


async def adjust(db, actor, cmd, mock, token=None):
    committing = isinstance(cmd, Submission)
    if committing:
        if not cmd.confirmed:
            raise conflict("请确认资金操作")
        record = await AdminOperations(db, actor, [])._submission(
            "funds.post", token, cmd.payload()
        )
        if record.resource_id:
            prior = await scoped_entry(db, actor, record.resource_id)
            if not prior:
                raise conflict("原回执缺失，请核查")
            return dict(entry=ledger_item(prior, None, True, "web"), replayed=True)
    original = None
    if cmd.action == "reverse":
        original = await scoped_entry(db, actor, cmd.entry_id)
        if not original:
            raise GatewayError(404, "流水不存在", "invalid_request_error", "not_found")
        if original.entry_type not in ("charge", "credit", "debit", "topup") or (
            original.entry_type == "topup" and not mock
        ):
            raise conflict("该流水不允许冲正")
        cid = original.customer_id
        delta = check_micro(-original.amount_micro)
    else:
        cid = cmd.customer_id
        delta = cmd.micro() if cmd.action == "credit" else -cmd.micro()
    view, balance = await inspect_account(db, cid, mock, lock=committing)
    if not view["consistent"]:
        raise conflict("账户缺失或账实不符，暂停操作，请核查")
    if original and await db.scalar(
        select(LedgerEntry.id).where(LedgerEntry.reverses_entry_id == original.id)
    ):
        raise conflict("该流水已冲正")
    after = check_micro(balance.balance_micro + delta)
    available = check_micro(after - balance.reserved_micro)
    negative = after < 0 or available < 0
    now = int(time.time())
    if not committing:
        return dict(
            **view,
            delta=yuan(delta),
            balance_after=yuan(after),
            available_after=yuan(available),
            negative=negative,
            original=ledger_item(original, None, True) if original else None,
            preview_token=signature(actor, cmd, view, balance, now),
        )
    stamp = cmd.preview_token.partition(".")[0]
    if (
        not re.fullmatch("[0-9]{1,12}", stamp)
        or not 0 <= now - int(stamp) < 300
        or not hmac.compare_digest(
            cmd.preview_token.encode(), signature(actor, cmd, view, balance, int(stamp)).encode()
        )
    ):
        raise conflict()
    if negative and not cmd.risk_confirmed:
        raise conflict("请确认负余额风险")
    details = dict(
        reason=cmd.reason,
        balance_before=view["balance"],
        balance_after=yuan(after),
        reserved=view["reserved"],
        available_before=view["available"],
        available_after=yuan(available),
        risk_confirmed=cmd.risk_confirmed,
        customer_status=view["status"],
    )
    entry = await post_manual(
        db, cid, delta, cmd.reason, str(actor.id), original, web_details=details
    )
    record.resource_id = entry.id
    db.add(record)
    return dict(entry=ledger_item(entry, None, True, "web"), replayed=False)
