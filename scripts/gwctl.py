"""Gateway management CLI (STAGE-2-TASKS.md T2.2). No HTTP management API exists.

Reads DATABASE_URL from the environment / .env. Examples:

    uv run python scripts/gwctl.py customer create --name "Acme"
    uv run python scripts/gwctl.py customer list
    uv run python scripts/gwctl.py customer disable <customer_id>
    uv run python scripts/gwctl.py key issue --customer <customer_id> --name prod \\
        --models deepseek-v4.1-flash [--rpm 60] [--concurrency 5]
    uv run python scripts/gwctl.py key list [--customer <customer_id>]
    uv run python scripts/gwctl.py key update <key_id> [--rpm N] [--concurrency N] [--models a,b]
    uv run python scripts/gwctl.py key revoke <key_id>

The plaintext key is printed exactly once, by "key issue", and is never stored.
"""

import argparse
import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import (  # noqa: E402
    DEFAULT_KEY_CONCURRENCY_LIMIT,
    DEFAULT_KEY_RPM_LIMIT,
    DEFAULT_MODELS_FILE,
    DatabaseSettings,
    load_models,
)
from app.db.repo import NotFoundError, Repository  # noqa: E402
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gwctl", description="Model gateway management")
    groups = parser.add_subparsers(dest="group", required=True)

    customer = groups.add_parser("customer").add_subparsers(dest="action", required=True)
    customer.add_parser("create").add_argument("--name", required=True)
    customer.add_parser("list")
    for action in ("disable", "enable"):
        customer.add_parser(action).add_argument("customer_id", type=uuid.UUID)

    key = groups.add_parser("key").add_subparsers(dest="action", required=True)
    issue = key.add_parser("issue")
    issue.add_argument("--customer", type=uuid.UUID, required=True)
    issue.add_argument("--name", required=True)
    issue.add_argument("--models", type=_models, required=True, help="comma separated, or *")
    issue.add_argument("--rpm", type=_positive, default=DEFAULT_KEY_RPM_LIMIT)
    issue.add_argument("--concurrency", type=_positive, default=DEFAULT_KEY_CONCURRENCY_LIMIT)
    key.add_parser("list").add_argument("--customer", type=uuid.UUID)
    update = key.add_parser("update")
    update.add_argument("key_id", type=uuid.UUID)
    update.add_argument("--rpm", type=_positive)
    update.add_argument("--concurrency", type=_positive)
    update.add_argument("--models", type=_models)
    key.add_parser("revoke").add_argument("key_id", type=uuid.UUID)
    return parser


def _warn_unknown_models(models: list[str] | None) -> None:
    if not models:
        return
    known = {m.id.lower() for m in load_models(DEFAULT_MODELS_FILE)}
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


async def run(args: argparse.Namespace, repo: Repository) -> int:
    match (args.group, args.action):
        case ("customer", "create"):
            customer = await repo.create_customer(args.name)
            print(f"customer created: {customer.id}  name={customer.name}")
        case ("customer", "list"):
            for c in await repo.list_customers():
                print(f"{c.id}  {c.status:<8} name={c.name}  created={c.created_at}")
        case ("customer", "disable" | "enable"):
            await repo.set_customer_status(args.customer_id, enabled=args.action == "enable")
            print(f"customer {args.customer_id} {args.action}d")
        case ("key", "issue"):
            _warn_unknown_models(args.models)
            key, plaintext = await repo.issue_key(
                args.customer, args.name, args.models, args.rpm, args.concurrency
            )
            print(_key_line(key))
            print("\nAPI key (shown only once, store it now):")
            print(plaintext)
        case ("key", "list"):
            for key in await repo.list_keys(args.customer):
                print(_key_line(key))
        case ("key", "update"):
            _warn_unknown_models(args.models)
            key = await repo.update_key(
                args.key_id,
                rpm_limit=args.rpm,
                concurrency_limit=args.concurrency,
                allowed_models=args.models,
            )
            print(_key_line(key))
        case ("key", "revoke"):
            await repo.revoke_key(args.key_id)
            print(f"key {args.key_id} revoked")
    return 0


async def main_async(argv: list[str] | None = None, database_url: str | None = None) -> int:
    args = build_parser().parse_args(argv)
    url = database_url or DatabaseSettings().database_url.get_secret_value()  # type: ignore[call-arg]
    engine = create_engine(url)
    try:
        return await run(args, Repository(create_session_factory(engine)))
    except NotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
