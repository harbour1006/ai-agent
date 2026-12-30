"""Restricted identity-only release. No exercise imports or automatic migrations."""

import asyncio
import os
import sys
from pathlib import Path

import asyncpg
import uvicorn


def configure():
    url = Path("/run/private/dsn").read_text().strip()
    os.environ.update(
        DATABASE_URL=url,
        MODELS="[]",
        MOCK_PAYMENT_ENABLED="false",
        SETTLEMENT_JOURNAL_PATH="/journal/settlement.jsonl",
    )
    if any(
        k.startswith(("UPSTREAM_", "MT_", "PORTAL_", "ALERT_", "MODEL_FAKE")) for k in os.environ
    ):
        raise SystemExit("unexpected runtime settings")
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def guard(url, install):
    db = await asyncpg.connect(url, timeout=5)
    try:
        async with db.transaction(readonly=True):
            identity = await db.fetchrow(
                "SELECT current_database(), oid FROM pg_database WHERE datname=current_database()"
            )
            if list(identity) != [os.environ["DB_NAME"], int(os.environ["DB_OID"])]:
                raise SystemExit("wrong database")
            if install:
                if await db.fetchval(
                    "SELECT EXISTS(SELECT FROM pg_class WHERE relnamespace='public'::regnamespace)"
                ):
                    raise SystemExit("not empty")
            else:
                if [r[0] for r in await db.fetch("SELECT version_num FROM alembic_version")] != [
                    "0015"
                ]:
                    raise SystemExit("unexpected revision")
                if await db.fetchval("SELECT EXISTS(SELECT FROM operating_scopes)"):
                    raise SystemExit("operational database refused")
    finally:
        await db.close()


def main():
    url = configure()
    args = sys.argv[1:]
    install = args == ["initialize"]
    asyncio.run(guard(url, install))
    if install:
        from alembic import command
        from alembic.config import Config

        command.upgrade(Config("alembic.ini"), "0015")
    elif args[:1] == ["user"] and args[1:2] in (["bootstrap-platform"], ["first-admin-code"]):
        import runpy

        runpy.run_module("scripts.gwctl", run_name="__main__")
    elif not args:
        uvicorn.run(
            "app.main:app",
            host="0.0.0.0",
            port=8000,
            workers=1,
            access_log=False,
            proxy_headers=False,
            server_header=False,
        )
    else:
        raise SystemExit("unsupported operation")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("release command failed") from None
