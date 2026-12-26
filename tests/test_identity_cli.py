import asyncio
import getpass
import secrets
from datetime import timedelta

import pytest
from alembic import command
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.core.passwords import hash_password, normalize, validate_identity, verify_password
from app.db.models import AuditEvent, User, UserInvitation, UserSession, utcnow
from scripts import identity
from scripts.gwctl import main_async
from tests.conftest import Db
from tests.test_migrations import _config


def _bootstrap(name: str = "Root") -> list[str]:
    return [
        "user",
        "bootstrap-platform",
        "--username",
        name,
        "--email",
        f"{name}@example.org",
        "--operator",
        "tester",
    ]


def _recover(name: str = "root") -> list[str]:
    return [
        "user",
        "recover-admin",
        "--platform",
        "--reason",
        "test",
        "--username",
        name,
        "--operator",
        "tester",
    ]


async def test_password_policy():
    password = secrets.token_hex(6)
    encoded = await hash_password(password)
    assert encoded.startswith("$argon2id$") and encoded != await hash_password(password)
    assert await verify_password(password, encoded)
    assert not await verify_password(password, None)
    assert not await verify_password(password, "invalid")
    long = password + "密" * 116
    assert await verify_password(long, await hash_password(long))
    for value in (password[:-1], long + "码"):
        with pytest.raises(ValueError):
            await hash_password(value)
    assert normalize(" ＲoOt ") == "root"
    for name, address in [(" ", "a@b"), ("a＠b", "a@b"), ("a", "a@@b"), ("a", "b")]:
        with pytest.raises(ValueError):
            validate_identity(name, address)


async def test_bootstrap_serialized(db: Db, monkeypatch, capsys):
    password = secrets.token_urlsafe(24)
    monkeypatch.setattr(getpass, "getpass", lambda _: password)
    results = await asyncio.gather(*(main_async(_bootstrap(name), db.url) for name in ("A", "B")))
    assert sorted(results) == [0, 1]
    assert await main_async(_bootstrap(), db.url) == 1
    output = str(capsys.readouterr())
    assert password not in output and "$argon2" not in output
    assert password not in db.dump_text()

    async def check(repo):
        async with repo._sessions() as session:
            admin = (await session.scalars(select(User))).one()
            event = (await session.scalars(select(AuditEvent))).one()
            assert admin.role == "platform_admin" and admin.status == "active"
            assert await verify_password(password, admin.password_hash)
            assert event.operator == "tester" and event.object_id == str(admin.id)
            assert event.action == "user.bootstrap_admin" and event.details == {"source": "cli"}

    db.run(check)


async def test_confirmation_and_audit_failure(db: Db, monkeypatch):
    answers = iter([secrets.token_urlsafe(), secrets.token_urlsafe()])
    monkeypatch.setattr(getpass, "getpass", lambda _: next(answers))
    assert await main_async(_bootstrap(), db.url) == 1
    password = secrets.token_urlsafe()
    monkeypatch.setattr(getpass, "getpass", lambda _: password)

    def fail(*args):
        raise SQLAlchemyError()

    with monkeypatch.context() as patch:
        patch.setattr(identity, "record_audit", fail)
        assert await main_async(_bootstrap(), db.url) == 1
    assert await main_async(_bootstrap(), db.url) == 0


async def test_local_recovery(db: Db, monkeypatch):
    password = secrets.token_urlsafe()
    monkeypatch.setattr(getpass, "getpass", lambda _: password)
    assert await main_async(_bootstrap(), db.url) == 0

    async def seed(repo):
        async with repo._sessions.begin() as session:
            admin = (await session.scalars(select(User))).one()
            expires = utcnow() + timedelta(hours=1)
            session.add(
                UserSession(user_id=admin.id, token_hash=secrets.token_hex(32), expires_at=expires)
            )
            session.add(
                UserInvitation(
                    user_id=admin.id,
                    created_by=admin.id,
                    purpose="reset",
                    token_hash=secrets.token_hex(32),
                    expires_at=expires,
                )
            )

    db.run(seed)
    old, password = password, secrets.token_urlsafe()
    monkeypatch.setattr("builtins.input", lambda _: "other")
    assert await main_async(_recover(), db.url) == 1
    monkeypatch.setattr("builtins.input", lambda _: "root")
    assert await main_async(_recover("other"), db.url) == 1
    assert await main_async(_recover(), db.url) == 0

    async def check(repo):
        async with repo._sessions.begin() as session:
            admin = (await session.scalars(select(User))).one()
            assert await verify_password(password, admin.password_hash)
            assert not await verify_password(old, admin.password_hash)
            assert (await session.scalars(select(UserSession))).one().revoked_at
            assert (await session.scalars(select(UserInvitation))).one().revoked_at
            assert sorted(await session.scalars(select(AuditEvent.action))) == [
                "user.bootstrap_admin",
                "user.recover_admin",
            ]
            session.add(
                User(
                    username="other",
                    username_normalized="other",
                    email="other@example.org",
                    email_normalized="other@example.org",
                    role="platform_admin",
                    status="active",
                    display_name="other",
                    password_hash=await hash_password(secrets.token_urlsafe()),
                )
            )

    db.run(check)
    assert await main_async(_recover(), db.url) == 1


@pytest.mark.empty_scope
def test_upgrade_preserves_business_data(db: Db, monkeypatch):
    from tests.mt_seed import self_mapping

    config = _config(db.url)
    config.attributes["verify_mt_copy"] = self_mapping
    config.attributes["verify_mt_b"] = self_mapping
    config.attributes["verify_mt_cd"] = self_mapping
    config.attributes["verify_mt_ef"] = self_mapping
    command.downgrade(config, "0005")
    try:
        issued = db.legacy_key()
        balance = db.balance(issued.customer_id)
        ledger = [entry.id for entry in db.ledger(issued.customer_id)]
    finally:
        command.upgrade(config, "head")
    assert db.balance(issued.customer_id) == balance
    assert [entry.id for entry in db.ledger(issued.customer_id)] == ledger
    db.revoke(issued.key_id)
    password = secrets.token_urlsafe()
    monkeypatch.setattr(getpass, "getpass", lambda _: password)
    assert asyncio.run(main_async(_bootstrap(), db.url)) == 0
    try:
        with pytest.raises(RuntimeError, match="non-empty identity"):
            command.downgrade(config, "0005")
    finally:
        command.upgrade(config, "head")
