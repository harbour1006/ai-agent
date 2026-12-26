"""gwctl entry points for consumption, margin and estimated upstream balance."""

from __future__ import annotations

import argparse
import re
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.margin import BEIJING, MarginReport, UsageTotals, margin_report
from app.core.upstream_balance import estimate_balance, record_snapshot, validate_account

if TYPE_CHECKING:
    from app.config import OperationsSettings


def _amount(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,13}(?:\.[0-9]{1,6})?", value):
        raise argparse.ArgumentTypeError("expected nonnegative yuan with up to six decimals")
    return int(Decimal(value) * 1_000_000)


def register_reports(groups) -> None:
    report = groups.add_parser("report").add_subparsers(dest="action", required=True)
    margin = report.add_parser("margin", description="Inclusive dates, Asia/Shanghai")
    margin.add_argument("--from", dest="date_from", type=date.fromisoformat, required=True)
    margin.add_argument("--to", dest="date_to", type=date.fromisoformat, required=True)
    margin.add_argument("--customer", type=UUID)
    margin.add_argument("--model")
    upstream = groups.add_parser("upstream").add_subparsers(dest="action", required=True)
    snapshot = upstream.add_parser("snapshot")
    snapshot.add_argument("--account", required=True)
    snapshot.add_argument("--amount", required=True, type=_amount, help="observed balance in yuan")
    snapshot.add_argument("--operator", required=True)
    snapshot.add_argument("--at", type=datetime.fromisoformat, help="ISO timestamp with offset")
    upstream.add_parser("estimate").add_argument("--account", required=True)


def _cost(usage: UsageTotals) -> None:
    print(
        f"requests={usage.requests} estimated={usage.estimated} "
        f"pending_review={usage.pending_review}"
    )
    print(
        f"known_cost={usage.known_cost:.8f} missing_cost={usage.missing_cost} "
        f"cost_coverage={usage.requests - usage.missing_cost}/{usage.requests}"
    )
    if usage.missing_cost:
        print("成本缺失，结果不完整。")


def _margin(report: MarginReport) -> None:
    u = report.usage
    _cost(u)
    print(
        f"prompt_tokens={u.prompt_tokens} cached_tokens={u.cached_tokens} "
        f"completion_tokens={u.completion_tokens} tokens={u.prompt_tokens + u.completion_tokens}"
    )
    print(
        f"unsettled={u.unsettled} pre_billing_or_unknown={u.unverified} "
        f"unmatched_entries={report.unmatched_entries}"
    )
    print(
        f"charged_micro={report.charged_micro} reversed_micro={report.reversed_micro} "
        f"net={report.net:.6f}"
    )
    profit = "不完整" if report.profit is None else f"{report.profit:.8f}"
    rate = "不适用" if report.rate is None else f"{report.rate:.2f}%"
    print(f"estimated_margin={profit} margin_rate={rate}")
    print(
        f"收入按入账日，成本按发起日（北京时间）。cross_day_charges={report.cross_day_charges} "
        f"cross_day_reversals={report.cross_day_reversals}"
    )


async def run_report(
    args: argparse.Namespace, sessions: async_sessionmaker, settings: OperationsSettings
) -> int:
    print(f"environment={settings.environment} currency=CNY")
    if args.group == "report":
        if args.date_to < args.date_from or args.date_to == date.max:
            raise ValueError("invalid report date range")
        start = datetime.combine(args.date_from, time.min, BEIJING)
        end = datetime.combine(args.date_to + timedelta(days=1), time.min, BEIJING)
        async with sessions() as session:
            report = await margin_report(
                session,
                start.astimezone(UTC),
                end.astimezone(UTC),
                customer=args.customer,
                model=args.model,
                billing_effective_at=settings.billing_effective_at,
            )
        _margin(report)
        return 0

    from app.core.tenancy import operating_owner

    if operating_owner.get():
        if args.account != "default":
            raise ValueError("unknown account")
    elif settings.model_config_source == "database":
        from app.core.catalog import ACCOUNT, CHANNEL
        from app.db.models import ModelChannel

        async with sessions() as session:
            channel = await session.get(ModelChannel, CHANNEL)
            if not channel or channel.account != args.account or channel.account != ACCOUNT:
                raise ValueError("upstream balance requires a single matching configured account")
    else:
        validate_account(args.account, settings.models_file)
    now = datetime.now(UTC)
    if args.action == "snapshot":
        async with sessions.begin() as session:
            snapshot_id = await record_snapshot(
                session, args.account, args.amount, args.at or now, args.operator
            )
        print(f"snapshot_id={snapshot_id}")
        return 0

    async with sessions() as session:
        estimate = await estimate_balance(session, args.account, now)
    print(f"account={args.account} as_of={now.isoformat()}")
    print(
        "非官方实时余额。假设历史调用归属同一账号，未计站外调用，价格档位未确认；充值后请重新录入快照。"
    )
    _cost(estimate.usage)
    if estimate.observed_at is None:
        print("无快照，仅报告全部历史估算消耗。")
        return 0
    print(
        f"observed_at={estimate.observed_at.isoformat()} balance_micro={estimate.balance_micro} "
        f"estimated_remaining={estimate.remaining:.8f}（仅扣已知成本）"
    )
    threshold = settings.upstream_low_balance_threshold
    if threshold is not None and estimate.remaining < threshold:
        from app.core.ops_alerts import send_alert

        await send_alert(
            settings,
            "upstream_low_balance",
            {"environment": settings.environment, "missing_cost": estimate.usage.missing_cost},
        )
    return 0
