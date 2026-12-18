"""Tests for the principals seeded on API startup."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from api.config import settings
from api.models.user import User
from api.models.workspace import WorkspaceMember
from api.services.assistant.identity import ASSISTANT_EMAIL
from api.services.bootstrap import ensure_assistant_service_account


async def _assistant_account(db) -> User | None:
    result = await db.execute(select(User).where(User.email == ASSISTANT_EMAIL))
    return result.scalar_one_or_none()


@pytest.fixture
def assistant_on(monkeypatch):
    monkeypatch.setattr(settings, "assistant_enabled", True)


@pytest.mark.asyncio
async def test_creates_the_assistant_service_account(db_session, assistant_on) -> None:
    await ensure_assistant_service_account(db_session)

    account = await _assistant_account(db_session)
    assert account is not None
    assert account.auth_provider == "service_account"
    assert account.password_hash is None
    # Zero-permission and unattached: enabling the assistant grants no data access
    # on its own, it only creates the principal an admin then grants.
    assert account.role == "user"
    memberships = (
        await db_session.execute(
            select(func.count())
            .select_from(WorkspaceMember)
            .where(WorkspaceMember.user_id == account.id)
        )
    ).scalar_one()
    assert memberships == 0


@pytest.mark.asyncio
async def test_does_not_create_the_account_when_the_assistant_is_off(
    db_session, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "assistant_enabled", False)
    await ensure_assistant_service_account(db_session)

    assert await _assistant_account(db_session) is None


@pytest.mark.asyncio
async def test_creating_the_account_is_idempotent(db_session, assistant_on) -> None:
    await ensure_assistant_service_account(db_session)
    await ensure_assistant_service_account(db_session)

    count = (
        await db_session.execute(
            select(func.count()).select_from(User).where(User.email == ASSISTANT_EMAIL)
        )
    ).scalar_one()
    assert count == 1


@pytest.mark.asyncio
async def test_leaves_a_disabled_account_disabled(db_session, assistant_on) -> None:
    # Disabling the account is a deliberate kill switch; a restart must not undo it.
    await ensure_assistant_service_account(db_session)
    account = await _assistant_account(db_session)
    account.is_active = False
    await db_session.commit()

    await ensure_assistant_service_account(db_session)

    account = await _assistant_account(db_session)
    assert account.is_active is False
