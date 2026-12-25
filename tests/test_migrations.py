"""The Alembic migration matches the ORM models (PostgreSQL only; SQLite reflection is too
coarse for a meaningful comparison)."""

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig

from tests.conftest import ROOT


def _config(url: str) -> AlembicConfig:
    config = AlembicConfig(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    config.attributes["configure_logging"] = False
    return config


def test_models_match_migrations(database_url: str) -> None:
    if not database_url.startswith("postgresql"):
        pytest.skip("drift check runs against PostgreSQL (set TEST_DATABASE_URL)")
    command.check(_config(database_url))  # raises if autogenerate would emit operations


@pytest.mark.empty_scope
def test_downgrade_and_upgrade_round_trip(database_url: str, db) -> None:  # noqa: ANN001
    config = _config(database_url)
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    from tests.mt_seed import self_tenant

    async def bind(repo):
        async with repo._sessions.begin() as session:
            session.add(self_tenant())

    db.run(bind)
    db.issue_key()  # schema usable again
