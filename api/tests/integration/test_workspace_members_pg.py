"""Adding a workspace member against real Postgres (#617).

The unit tests run on SQLite, which enforces neither the foreign key nor the
primary key the way Postgres does, and they cannot race two requests over two
connections. Both used to surface as a 500. Needs only ``DATABASE_URL``, not Polaris.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from api.deps import get_db, get_polaris_client
from api.main import api_app
from api.models.audit import AuditEvent
from api.models.user import User
from api.models.workspace import Workspace, WorkspaceMember
from api.services.auth import hash_password

from .conftest import ADMIN_EMAIL, ADMIN_PASSWORD

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def owner_client(db_session, admin_user: User) -> AsyncIterator[AsyncClient]:
    """The real app on the Postgres schema, signed in as the owner of workspace ``ops``."""
    ws = Workspace(slug="ops", name="Ops")
    db_session.add(ws)
    await db_session.flush()
    db_session.add(WorkspaceMember(workspace_id=ws.id, user_id=admin_user.id, role="owner"))
    await db_session.commit()

    sessionmaker = async_sessionmaker(db_session.bind, expire_on_commit=False)

    async def override_get_db() -> AsyncIterator:
        async with sessionmaker() as session:
            yield session

    api_app.dependency_overrides[get_db] = override_get_db
    # Adding a member never reaches Polaris (the grant mirror is a no-op).
    api_app.dependency_overrides[get_polaris_client] = lambda: None
    async with AsyncClient(transport=ASGITransport(app=api_app), base_url="http://test") as c:
        resp = await c.post("/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
        assert resp.status_code == 200, resp.text
        yield c
    api_app.dependency_overrides.clear()


async def _new_user(db_session) -> User:
    user = User(
        email=f"member-{uuid4().hex[:8]}@integration.test",
        password_hash=hash_password("pw"),
        name="Member",
        role="user",
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


async def _add_events(db_session) -> int:
    return await db_session.scalar(
        sa.select(sa.func.count())
        .select_from(AuditEvent)
        .where(AuditEvent.action == "workspace_member.add")
    )


async def test_a_second_add_is_409_not_a_primary_key_500(owner_client, db_session):
    member = await _new_user(db_session)
    body = {"user_id": str(member.id), "role": "reader"}
    assert (await owner_client.post("/workspaces/ops/members", json=body)).status_code == 201

    again = await owner_client.post("/workspaces/ops/members", json=body)

    assert again.status_code == 409
    assert again.json()["error"] == "conflict"


async def test_an_unknown_user_is_404_not_a_foreign_key_500(owner_client, db_session):
    resp = await owner_client.post(
        "/workspaces/ops/members", json={"user_id": str(uuid4()), "role": "reader"}
    )

    assert resp.status_code == 404
    assert resp.json()["message"] == "User not found"


async def test_two_simultaneous_adds_leave_one_member_and_one_conflict(owner_client, db_session):
    """Both requests pass the existence check; the loser hits the primary key at commit."""
    member = await _new_user(db_session)
    body = {"user_id": str(member.id), "role": "reader"}

    results = await asyncio.gather(
        *(owner_client.post("/workspaces/ops/members", json=body) for _ in range(2))
    )

    assert sorted(r.status_code for r in results) == [201, 409]
    rows = await db_session.scalar(
        sa.select(sa.func.count())
        .select_from(WorkspaceMember)
        .where(WorkspaceMember.user_id == member.id)
    )
    assert rows == 1
    # The owner's own row was seeded directly, so the one add is the only event.
    assert await _add_events(db_session) == 1
