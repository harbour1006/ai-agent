"""0007 preserves business and identity data and cannot silently discard replay history."""

from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy.exc import IntegrityError

from app.db.models import AdminIdempotencyRecord, User
from tests.conftest import Db
from tests.test_migrations import _config


def test_admin_migration(db: Db):
    config = _config(db.url)
    actor_id = uuid4()

    async def add_actor(repo):
        async with repo._sessions.begin() as session:
            session.add(
                User(
                    id=actor_id,
                    username="admin",
                    username_normalized="admin",
                    email="admin@example.org",
                    email_normalized="admin@example.org",
                    display_name="admin",
                    status="invited",
                    role="operator",
                )
            )

    command.downgrade(config, "0006")
    try:
        db.run(add_actor)
        issued = db.legacy_key()
        balance = db.balance(issued.customer_id)
        ledger = [entry.id for entry in db.ledger(issued.customer_id)]
    finally:
        command.upgrade(config, "head")
    assert db.balance(issued.customer_id) == balance
    assert [entry.id for entry in db.ledger(issued.customer_id)] == ledger
    assert db.run(lambda repo: repo.is_key_usable(issued.key_id))

    async def insert(repo):
        async with repo._sessions.begin() as session:
            assert (await session.get(User, actor_id)).username == "admin"
            session.add(
                AdminIdempotencyRecord(
                    actor_id=actor_id,
                    action="key.issue",
                    idempotency_digest="a" * 64,
                    payload_digest="b" * 64,
                    resource_id=issued.key_id,
                )
            )

    db.run(insert)
    with pytest.raises(IntegrityError):
        db.run(insert)
    with pytest.raises(RuntimeError, match="non-empty admin_idempotency_records"):
        command.downgrade(config, "0006")
    with pytest.raises(IntegrityError):
        db.run(insert)
    # SQLite DDL from newer revisions may have committed before 0007 refused.
    command.upgrade(config, "head")
