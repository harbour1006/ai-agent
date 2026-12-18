"""Disposable local backend for Playwright. Never connect to the configured business DB."""

import asyncio
import os
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import uvicorn
from alembic import command
from alembic.config import Config

from app.config import Settings
from app.main import create_app
from scripts.gwctl import main_async

if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        url = f"sqlite+aiosqlite:///{folder}/portal.sqlite3"
        config = Config("alembic.ini")
        config.attributes["configure_logging"] = False
        config.set_main_option("sqlalchemy.url", url)
        command.upgrade(config, "head")
        with patch("getpass.getpass", return_value=os.environ.pop("E2E_PASS")):
            for args in (
                "user bootstrap-admin --username admin --email admin@example.org",
                "customer create --name 演示企业",
            ):
                if asyncio.run(main_async(args.split() + ["--operator", "e2e"], url)):
                    raise RuntimeError("seed failed")
        settings = Settings(
            _env_file=None,
            database_url=url,
            web_origin="http://127.0.0.1:15173",
            settlement_journal_path=Path(folder) / "journal",
            mock_payment_enabled=False,
            upstream_api_key=secrets.token_hex(),
            upstream_api_keys={},
            models=[],
            alert_webhook_url=None,
        )
        uvicorn.run(create_app(settings), host="127.0.0.1", port=18088, access_log=False)
