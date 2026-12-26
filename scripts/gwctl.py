"""Gateway management CLI (STAGE-2-TASKS.md T2.2). No HTTP management API exists.

Reads DATABASE_URL from the environment / .env. Examples:

    uv run python scripts/gwctl.py customer create --operator alice --name "Acme"
    uv run python scripts/gwctl.py customer list
    uv run python scripts/gwctl.py customer disable --operator alice <customer_id>
    uv run python scripts/gwctl.py key issue --operator alice --customer <customer_id> --name api \\
        --models deepseek-v4.1-flash [--rpm 60] [--concurrency 5]
    uv run python scripts/gwctl.py key list [--customer <customer_id>]
    uv run python scripts/gwctl.py key update --operator alice <key_id> [--rpm N] [--models a,b]
    uv run python scripts/gwctl.py key revoke --operator alice <key_id>
    uv run python scripts/gwctl.py usage summary --customer <customer_id> \
        --from 2026-12-01 --to 2026-12-31

    uv run python scripts/gwctl.py balance show --customer <customer_id>
    uv run python scripts/gwctl.py balance credit --customer <customer_id> --amount 100 \
        --reason "offline transfer #123" --operator alice
    uv run python scripts/gwctl.py balance debit --customer <customer_id> --amount 0.5 \
        --reason "..." --operator alice
    uv run python scripts/gwctl.py balance verify
    uv run python scripts/gwctl.py topup create --operator alice --customer <id> --amount 10.00
    uv run python scripts/gwctl.py payments reconcile --from 2026-12-01 --to 2026-12-31
    uv run python scripts/gwctl.py ledger list --customer <customer_id> [--from D --to D]
    uv run python scripts/gwctl.py ledger reverse <entry_id> --reason "..." --operator alice

Dates are calendar days in Beijing time (Asia/Shanghai), both inclusive. Amounts are yuan with
at most 6 decimals (whole micro-yuan); internally everything is integer micro-yuan.

The plaintext key is printed exactly once, by "key issue", and is never stored.
"""

import argparse
import asyncio
import json
import sys
import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import (  # noqa: E402
    DEFAULT_KEY_CONCURRENCY_LIMIT,
    DEFAULT_KEY_RPM_LIMIT,
    DatabaseSettings,
    OperationsSettings,
    Settings,
    load_models,
)
from app.core.audit import list_audit, validate_operator  # noqa: E402
from app.core.errors import GatewayError  # noqa: E402
from app.db.repo import BalanceRepository, NotFoundError, Repository  # noqa: E402
from app.db.session import create_engine, create_session_factory  # noqa: E402


def _models(value: str) -> list[str]:
    models = [m.strip() for m in value.split(",") if m.strip()]
    if not models:
        raise argparse.ArgumentTypeError("at least one model id (or *) is required")
    return models


def _positive(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _operator(value: str) -> str:
    try:
        return validate_operator(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gwctl", description="Model gateway management")
    parser.add_argument("--tenant", dest="target_tenant", help="approved enterprise scope (code)")
    parser.add_argument("--inventory", action="store_true", help="offline full inventory only")
    groups = parser.add_subparsers(dest="group", required=True)

    for name in ("mt-b-preflight", "mt-b-apply"):
        stage = groups.add_parser(name)
        stage.add_argument("--environment", choices=("test", "rehearsal"), required=True)
        stage.add_argument("--journal", type=Path, required=True)
        if name == "mt-b-apply":
            stage.add_argument("--manifest", type=Path, required=True)
            stage.add_argument("--approved-digest", required=True)
            stage.add_argument("--operator", type=_operator, required=True)
            stage.add_argument("--apply", action="store_true", required=True)
        else:
            stage.add_argument("--dry-run", action="store_true", required=True)

    for name in (
        "mt-c-register",
        "mt-cd-apply",
        "mt-cd-preflight",
        "mt-ef-preflight",
        "mt-ef-apply",
    ):
        stage = groups.add_parser(name)
        if name != "mt-c-register":
            stage.add_argument("--journal", type=Path, required=True)
        if not name.endswith("preflight"):
            stage.add_argument("--manifest", type=Path, required=True)
            stage.add_argument("--approved-digest", required=True)
            stage.add_argument("--operator", type=_operator, required=True)
            stage.add_argument("--apply", action="store_true", required=True)
        else:
            stage.add_argument("--dry-run", action="store_true", required=True)
    mapping = groups.add_parser("mt-apply")
    mapping.add_argument("--environment", choices=("test", "rehearsal"), required=True)
    mapping.add_argument("--journal", type=Path, required=True)
    mapping.add_argument("--manifest", type=Path, required=True)
    mapping.add_argument("--approved-digest", required=True)
    mapping.add_argument("--operator", type=_operator, required=True)
    mapping.add_argument("--apply", action="store_true", required=True)
    preflight = groups.add_parser("mt-preflight")
    preflight.add_argument("--environment", choices=("test", "rehearsal"), required=True)
    preflight.add_argument("--journal", type=Path, required=True)
    preflight.add_argument("--dry-run", action="store_true", required=True)

    imp = (
        groups.add_parser("models")
        .add_subparsers(dest="action", required=True)
        .add_parser("import")
    )
    imp.add_argument("--file", required=True)
    imp.add_argument("--operator", type=_operator)
    imp.add_argument("--reason")
    imp.add_argument("--revision", type=int)
    mode = imp.add_mutually_exclusive_group(required=True)
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    write = argparse.ArgumentParser(add_help=False)
    write.add_argument("--operator", type=_operator, required=True, help="declared operator ID")

    user = groups.add_parser("user").add_subparsers(dest="action", required=True)
    bootstrap = user.add_parser("bootstrap-platform", parents=[write])
    bootstrap.add_argument("--username", required=True)
    bootstrap.add_argument("--email", required=True)
    recover = user.add_parser("recover-admin", parents=[write])
    recover.add_argument("--username", required=True)
    scope = recover.add_mutually_exclusive_group(required=True)
    scope.add_argument("--platform", action="store_true")
    scope.add_argument("--tenant")
    recover.add_argument("--reason", required=True, type=_operator)
    recover.add_argument("--restore-inactive", action="store_true")
    code = user.add_parser("first-admin-code", parents=[write])
    for field in ("tenant", "username", "email"):
        code.add_argument("--" + field, required=True)
    code.add_argument("--revision", type=int, required=True)

    customer = groups.add_parser("customer").add_subparsers(dest="action", required=True)
    customer.add_parser("create", parents=[write]).add_argument("--name", required=True)
    customer.add_parser("list")
    for action in ("disable", "enable"):
        customer.add_parser(action, parents=[write]).add_argument("customer_id", type=uuid.UUID)

    key = groups.add_parser("key").add_subparsers(dest="action", required=True)
    issue = key.add_parser("issue", parents=[write])
    issue.add_argument("--customer", type=uuid.UUID, required=True)
    issue.add_argument("--name", required=True)
    issue.add_argument("--models", type=_models, required=True, help="comma separated, or *")
    issue.add_argument("--rpm", type=_positive, default=DEFAULT_KEY_RPM_LIMIT)
    issue.add_argument("--concurrency", type=_positive, default=DEFAULT_KEY_CONCURRENCY_LIMIT)
    key.add_parser("list").add_argument("--customer", type=uuid.UUID)
    update = key.add_parser("update", parents=[write])
    update.add_argument("key_id", type=uuid.UUID)
    update.add_argument("--rpm", type=_positive)
    update.add_argument("--concurrency", type=_positive)
    update.add_argument("--models", type=_models)
    key.add_parser("revoke", parents=[write]).add_argument("key_id", type=uuid.UUID)

    usage = groups.add_parser("usage").add_subparsers(dest="action", required=True)
    summary = usage.add_parser("summary")
    summary.add_argument("--customer", type=uuid.UUID, required=True)
    summary.add_argument("--from", dest="date_from", type=date.fromisoformat, required=True)
    summary.add_argument("--to", dest="date_to", type=date.fromisoformat, required=True)

    topup = groups.add_parser("topup").add_subparsers(dest="action", required=True)
    create = topup.add_parser("create", parents=[write])
    create.add_argument("--customer", type=uuid.UUID, required=True)
    create.add_argument(
        "--amount", required=True, help="yuan, 1.00 to 50000.00, at most 2 decimals"
    )

    payments = groups.add_parser("payments").add_subparsers(dest="action", required=True)
    reconcile = payments.add_parser("reconcile")
    reconcile.add_argument("--from", dest="date_from", type=date.fromisoformat, required=True)
    reconcile.add_argument("--to", dest="date_to", type=date.fromisoformat, required=True)

    balance = groups.add_parser("balance").add_subparsers(dest="action", required=True)
    balance.add_parser("show").add_argument("--customer", type=uuid.UUID, required=True)
    for action in ("credit", "debit"):
        adjust = balance.add_parser(action, parents=[write])
        adjust.add_argument("--customer", type=uuid.UUID, required=True)
        adjust.add_argument("--amount", type=yuan_to_micro, required=True, help="yuan, > 0")
        adjust.add_argument("--reason", type=_text, required=True)
    balance.add_parser("verify")

    ledger = groups.add_parser("ledger").add_subparsers(dest="action", required=True)
    listing = ledger.add_parser("list")
    listing.add_argument("--customer", type=uuid.UUID, required=True)
    listing.add_argument("--from", dest="date_from", type=date.fromisoformat)
    listing.add_argument("--to", dest="date_to", type=date.fromisoformat)
    reverse = ledger.add_parser("reverse", parents=[write])
    reverse.add_argument("entry_id", type=uuid.UUID)
    reverse.add_argument("--reason", type=_text, required=True)

    audit = groups.add_parser("audit").add_subparsers(dest="action", required=True)
    events = audit.add_parser("list")
    events.add_argument("--from", dest="date_from", type=date.fromisoformat)
    events.add_argument("--to", dest="date_to", type=date.fromisoformat)
    events.add_argument("--operator", type=_operator)
    events.add_argument("--object-type", type=_text)
    events.add_argument("--object-id", type=_text)

    from scripts.operations import register_operations

    register_operations(groups)
    return parser


def yuan_to_micro(value: str) -> int:
    """'12.5' -> 12500000. Positive, at most 6 decimals, parsed as Decimal (never float)."""
    try:
        amount = Decimal(value.strip())
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from None
    if not amount.is_finite() or amount <= 0:
        raise argparse.ArgumentTypeError("amount must be a positive number of yuan")
    micro = amount * 1_000_000
    if micro != micro.to_integral_value():
        raise argparse.ArgumentTypeError("amount may have at most 6 decimal places")
    return int(micro)


def micro_to_yuan(micro: int) -> str:
    return f"{Decimal(micro) / 1_000_000:.6f}"


def _text(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be empty")
    return value.strip()


BEIJING = ZoneInfo("Asia/Shanghai")


def beijing_day_range(date_from: date, date_to: date) -> tuple[datetime, datetime]:
    """[date_from 00:00, date_to + 1 day 00:00) in Beijing time, as UTC datetimes."""
    if date_to < date_from:
        raise ValueError("--to is before --from")
    start = datetime.combine(date_from, time.min, BEIJING)
    end = datetime.combine(date_to + timedelta(days=1), time.min, BEIJING)
    return start.astimezone(UTC), end.astimezone(UTC)


def _warn_unknown_models(models: list[str] | None, settings) -> None:
    if not models:
        return
    known = {m.id.lower() for m in load_models(settings.models_file)}
    unknown = [m for m in models if m != "*" and m.lower() not in known]
    if unknown:
        print(f"warning: not in config/models.yaml: {', '.join(unknown)}", file=sys.stderr)


def _key_line(key) -> str:  # noqa: ANN001
    models = ",".join(key.allowed_models or []) or "-"
    return (
        f"{key.id}  {key.status:<8} {key.key_prefix}…{key.key_last4}  customer={key.customer_id}"
        f"  name={key.name}  models={models}  rpm={key.rpm_limit}"
        f"  concurrency={key.concurrency_limit}  last_used={key.last_used_at or '-'}"
    )


def _entry_line(entry) -> str:  # noqa: ANN001
    extra = entry.request_id or (
        f"reverses={entry.reverses_entry_id}" if entry.reverses_entry_id else ""
    )
    if entry.entry_type == "topup":
        extra = f"order_id={entry.topup_order_id}"
    who = f"  operator={entry.operator}  reason={entry.reason}" if entry.operator else ""
    return (
        f"{entry.id}  {entry.created_at.astimezone(BEIJING):%Y-%m-%d %H:%M:%S}  "
        f"{entry.entry_type:<8} {micro_to_yuan(entry.amount_micro):>14}  "
        f"balance={micro_to_yuan(entry.balance_after_micro)}  {extra}{who}"
    )


async def run_balance(args: argparse.Namespace, balances: BalanceRepository) -> int:
    match (args.group, args.action):
        case ("balance", "show"):
            view = await balances.balance(args.customer)
            print(f"customer={args.customer}")
            print(f"balance    {micro_to_yuan(view.balance_micro)} yuan")
            print(f"reserved   {micro_to_yuan(view.reserved_micro)} yuan")
            print(f"available  {micro_to_yuan(view.available_micro)} yuan")
        case ("balance", "credit" | "debit"):
            amount = args.amount if args.action == "credit" else -args.amount
            entry = await balances.adjust(args.customer, amount, args.reason, args.operator)
            print(_entry_line(entry))
        case ("balance", "verify"):
            mismatches = await balances.verify_legacy()
            for m in mismatches:
                print(
                    f"MISMATCH customer={m.customer_id}  balance={m.balance_micro} "
                    f"ledger_sum={m.ledger_sum_micro}  reserved={m.reserved_micro} "
                    f"held_sum={m.held_sum_micro}  (micro-yuan)"
                )
            print("balances consistent" if not mismatches else f"{len(mismatches)} mismatches")
            return 1 if mismatches else 0
        case ("ledger", "list"):
            start = end = None
            if args.date_from or args.date_to:
                if not (args.date_from and args.date_to):
                    raise ValueError("--from and --to go together")
                start, end = beijing_day_range(args.date_from, args.date_to)
            for entry in await balances.ledger(args.customer, start, end):
                print(_entry_line(entry))
        case ("ledger", "reverse"):
            entry = await balances.reverse(args.entry_id, args.reason, args.operator)
            print(_entry_line(entry))
    return 0


async def run(args: argparse.Namespace, repo: Repository) -> int:
    match (args.group, args.action):
        case ("customer", "create"):
            customer = await repo.create_customer(args.name, operator=args.operator)
            print(f"customer created: {customer.id}  name={customer.name}")
        case ("customer", "list"):
            for c in await repo.list_customers():
                print(f"{c.id}  {c.status:<8} name={c.name}  created={c.created_at}")
        case ("customer", "disable" | "enable"):
            await repo.set_customer_status(
                args.customer_id, enabled=args.action == "enable", operator=args.operator
            )
            print(f"customer {args.customer_id} {args.action}d")
        case ("key", "issue"):
            key, plaintext = await repo.issue_key(
                args.customer,
                args.name,
                args.models,
                args.rpm,
                args.concurrency,
                operator=args.operator,
            )
            print(_key_line(key))
            print("\nAPI key (shown only once, store it now):")
            print(plaintext)
        case ("key", "list"):
            for key in await repo.list_keys(args.customer):
                print(_key_line(key))
        case ("key", "update"):
            key = await repo.update_key(
                args.key_id,
                rpm_limit=args.rpm,
                concurrency_limit=args.concurrency,
                allowed_models=args.models,
                operator=args.operator,
            )
            print(_key_line(key))
        case ("key", "revoke"):
            await repo.revoke_key(args.key_id, operator=args.operator)
            print(f"key {args.key_id} revoked")
        case ("usage", "summary"):
            start, end = beijing_day_range(args.date_from, args.date_to)
            s = await repo.usage_summary(args.customer, start, end)
            print(f"customer={args.customer}  {args.date_from} .. {args.date_to} (Beijing time)")
            print(f"requests           {s.requests}")
            print(f"prompt_tokens      {s.prompt_tokens}")
            print(f"cached_tokens      {s.cached_tokens}")
            print(f"completion_tokens  {s.completion_tokens}  (includes reasoning)")
            print(f"reasoning_tokens   {s.reasoning_tokens}")
            print(f"amount             {s.amount} yuan")
            print(f"cost_amount        {s.cost_amount} yuan")
            print(f"estimated          {s.estimated}")
            print(f"needs_reconcile    {s.needs_reconcile}")
    return 0


async def run_payments(args: argparse.Namespace, database_url: str | None) -> int:
    # Any injected URL must go through the same isolation checks as the environment URL.
    try:
        settings = Settings(database_url=database_url) if database_url else Settings()
    except ValueError:
        # A validation error can include environment values, including secrets.
        print("error: invalid mock payment configuration", file=sys.stderr)
        return 2
    if not settings.mock_payment_enabled:
        print("error: mock payments disabled", file=sys.stderr)
        return 2

    engine = create_engine(settings.database_url.get_secret_value())
    sessions = create_session_factory(engine)
    try:
        from app.core.tenancy import verified

        async with sessions() as db:
            if not await verified(db):
                print("模拟支付经营范围未核验或已停用", file=sys.stderr)
                return 1
        if args.group == "topup":
            from app.api.topups import payment_url
            from app.core.payments import Payments

            order = await Payments(sessions, settings).create(
                args.customer, None, args.amount, operator=args.operator
            )
            print(f"order_id={order.id}")
            print(f"payment_url={payment_url(settings, order)}")
            return 0

        from app.core.payment_report import reconcile_payments

        start, end = beijing_day_range(args.date_from, args.date_to)
        async with sessions() as session:
            report = await reconcile_payments(session, start, end)
        print(f"{args.date_from} .. {args.date_to} (Beijing time)")
        for name in ("transactions", "orders", "topups", "reversals"):
            total = getattr(report, name)
            print(f"{name} count={total.count} amount_micro={total.amount_micro}")
        for detail in report.reversal_details:
            print(f"REVERSAL {detail}")
        for difference in report.differences:
            print(f"MISMATCH {difference}")
        print(f"differences={len(report.differences)}")
        return 1 if report.differences else 0
    except GatewayError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return 2 if exc.status_code < 500 else 1
    except (ValueError, OverflowError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        await engine.dispose()


async def main_async(argv: list[str] | None = None, database_url: str | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.group in ("mt-ef-apply", "mt-ef-preflight"):
        from scripts.mt_ef import execute

        return await execute(args, database_url)
    if args.group in ("mt-c-register", "mt-cd-apply", "mt-cd-preflight"):
        from scripts.mt_cd import execute

        return await execute(args, database_url)
    if args.group in ("mt-b-apply", "mt-b-preflight"):
        from scripts.mt_enterprise import execute

        return await execute(args, database_url)
    if args.group == "mt-apply":
        from scripts.mt_apply import apply_copy

        return await asyncio.to_thread(apply_copy, args, database_url)
    if args.group == "mt-preflight":
        from scripts.mt_preflight import run_preflight

        return await run_preflight(args, database_url)
    if args.inventory or (
        args.target_tenant
        and args.group
        in ("balance", "ledger", "payments", "report", "upstream", "audit", "reconcile")
    ):
        from scripts.ef_operations import dispatch

        result = await dispatch(args, database_url)
        if result is not None:
            return result
    if args.target_tenant and args.group in ("topup", "payments", "user"):
        print("该命令不支持全局 --tenant", file=sys.stderr)
        return 1
    if args.group in ("topup", "payments"):
        return await run_payments(args, database_url)
    url = database_url or DatabaseSettings().database_url.get_secret_value()  # type: ignore[call-arg]
    if args.group == "models" and not args.target_tenant:
        print("请显式指定已核验自营范围", file=sys.stderr)
        return 1
    owner = None
    rehearsal = False
    if args.group != "user":
        from sqlalchemy import select
        from sqlalchemy.engine import make_url

        from app.core import tenancy
        from app.db.models import Customer, Tenant

        enterprise = args.group in ("customer", "key")
        if not tenancy.isolated(make_url(url)) or (enterprise and not args.target_tenant):
            print("缺少隔离经营绑定或 --tenant", file=sys.stderr)
            return 1
        check = create_engine(url)
        try:
            async with create_session_factory(check)() as db:
                owner = await tenancy.verified(db)
                if args.target_tenant:
                    tenant = await db.scalar(
                        select(Tenant).where(Tenant.code == args.target_tenant)
                    )
                    if tenant and enterprise and await tenancy.rehearsal(db, tenant) is not None:
                        owner = tenant.id
                        rehearsal = True
                    elif not tenant or tenant.id != owner:
                        owner = None
                cid = getattr(args, "customer", None)
                if not owner or (
                    cid
                    and not await db.scalar(
                        select(Customer.id).where(Customer.id == cid, Customer.tenant_id == owner)
                    )
                ):
                    print("经营范围未核验、已停用或对象不存在", file=sys.stderr)
                    return 1
        finally:
            await check.dispose()
    if args.group in ("reconcile", "report", "upstream"):
        from scripts.operations import run_operation

        return await run_operation(args, url)
    engine = create_engine(url)
    sessions = create_session_factory(engine)
    try:
        if rehearsal:
            if args.group == "key":
                print("仅验证授权，暂不可调用", file=sys.stderr)
            return await run(args, Repository(sessions, management_owner=owner))
        if args.group == "key" and args.action in ("issue", "update") and args.models:
            config = OperationsSettings(database_url=url)
            if config.model_config_source == "database":
                from app.core.catalog import CHANNEL, read_rows
                from app.db.models import ModelChannel
                from app.db.repo import Management, lock_key_writer

                async with sessions.begin() as db:
                    await lock_key_writer(db)
                    await db.get(ModelChannel, CHANNEL, with_for_update=True)
                    try:
                        rows = await read_rows(db, Settings(database_url=url))
                    except ValueError:
                        raise ValueError("model configuration unavailable") from None
                    known = {m.normalized for c, _, m, _, _ in rows if m.published and c.enabled}
                    changes = Management(db, args.operator, owner=owner)
                    if args.action == "update":
                        key = await changes.editable_key(args.key_id)
                        known.update(x.lower() for x in key.allowed_models)
                    if args.models != ["*"] and any(x.lower() not in known for x in args.models):
                        raise ValueError("unknown or unavailable model")
                    if args.action == "issue":
                        key, plaintext = await changes.issue_key(
                            args.customer, args.name, args.models, args.rpm, args.concurrency
                        )
                    else:
                        key = await changes.update_key(
                            key,
                            rpm_limit=args.rpm,
                            concurrency_limit=args.concurrency,
                            allowed_models=args.models,
                        )
                print(_key_line(key))
                if args.action == "issue":
                    print("API key (shown only once, store it now):")
                    print(plaintext)
                return 0
            _warn_unknown_models(args.models, config)
        if args.group == "models":
            from app.core.catalog import import_models

            try:
                config = Settings(database_url=url, model_config_source="database")
                async with sessions.begin() as db:
                    await import_models(db, config, args)
                return 0
            except Exception:
                print("error: 导入失败，请核对文件、环境、价格、修订号与操作参数", file=sys.stderr)
                return 1
        if args.group == "user":
            from scripts.identity import run_identity

            return await run_identity(args, sessions)
        if args.group == "audit":
            if args.date_from and args.date_to and args.date_from > args.date_to:
                raise ValueError("--to is before --from")
            start = (
                datetime.combine(args.date_from, time.min, BEIJING).astimezone(UTC)
                if args.date_from
                else None
            )
            end = (
                datetime.combine(args.date_to + timedelta(days=1), time.min, BEIJING).astimezone(
                    UTC
                )
                if args.date_to
                else None
            )
            async with sessions() as session:
                events = await list_audit(
                    session,
                    start=start,
                    end=end,
                    operator=args.operator,
                    object_type=args.object_type,
                    object_id=args.object_id,
                )
            for event in events:
                # SQLite strips tzinfo from UTC timestamps.
                timestamp = event.created_at
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=UTC)
                print(
                    json.dumps(
                        {
                            "id": str(event.id),
                            "created_at": timestamp.astimezone(BEIJING).isoformat(),
                            "operator": event.operator,
                            "action": event.action,
                            "object_type": event.object_type,
                            "object_id": event.object_id,
                            "result": event.result,
                            "details": event.details,
                        },
                        ensure_ascii=False,
                    )
                )
            return 0
        if args.group in ("balance", "ledger"):
            return await run_balance(args, BalanceRepository(sessions))
        return await run(args, Repository(sessions, management_owner=owner))
    except (NotFoundError, ValueError, OverflowError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
