"""Offline commands. No gateway startup, upstream credentials or settlement replay."""

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.config import OperationsSettings
from app.core.audit import validate_operator
from app.core.logging import configure_logging
from app.core.upstream_detail import BEIJING
from app.db.session import create_engine, create_session_factory


def register_operations(groups):
    from scripts.reports import register_reports

    register_reports(groups)
    commands = groups.add_parser("reconcile").add_subparsers(dest="action", required=True)
    run = commands.add_parser("run")
    run.add_argument("--date", type=date.fromisoformat, help="Beijing day (default yesterday)")
    run.add_argument("--file", type=Path)
    run.add_argument("--operator", required=True)
    commands.add_parser("show").add_argument("run_id", type=UUID)
    review = commands.add_parser("review")
    review.add_argument("finding_id", type=UUID)
    review.add_argument("--operator", required=True)
    review.add_argument("--reason", required=True)
    review.add_argument("--conclusion", choices=("follow_up", "no_adjustment"), default="follow_up")


async def run_operation(args, url):
    from app.core.reconciliation_run import execute, review, show
    from scripts.reports import run_report

    configure_logging()
    engine = None
    try:
        settings = OperationsSettings(database_url=url)
        engine = create_engine(url)
        sessions = create_session_factory(engine)
        if args.group != "reconcile":
            return await run_report(args, sessions, settings)
        env = settings.environment
        if args.action == "show":
            result = await show(sessions, args.run_id, env)
        elif args.action == "review":
            result = await review(
                sessions,
                args.finding_id,
                env,
                validate_operator(args.operator),
                args.reason,
                args.conclusion,
            )
        else:
            day = args.date or datetime.now(BEIJING).date() - timedelta(days=1)
            result = await execute(
                sessions, settings, day, validate_operator(args.operator), args.file
            )
        print(json.dumps(result, ensure_ascii=False, default=str, sort_keys=True))
        return result.get("exit_code", 0)
    except (SQLAlchemyError, OSError, TimeoutError) as exc:
        print(f"database unavailable or execution failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    except (ValueError, OverflowError):
        print("invalid configuration, arguments or unknown record", file=sys.stderr)
        return 2
    finally:
        if engine is not None:
            await engine.dispose()
