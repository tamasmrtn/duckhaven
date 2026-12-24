"""Withdrawing access while a SQL session statement is being submitted, on Postgres.

SQLite ignores ``FOR UPDATE``, so only here can a test show that the close waits for a
statement checked under the old access. Needs only ``DATABASE_URL``, not Polaris.
"""

from __future__ import annotations

import asyncio

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker

from api.models.query import Query
from api.models.sql_session import SqlSession
from api.models.workspace import Workspace
from api.services.sql_sessions.service import close_revoked_sessions, used_by

pytestmark = pytest.mark.integration


async def test_the_close_waits_for_a_statement_being_submitted(db_session, admin_user):
    workspace = Workspace(slug="ops", name="Ops")
    db_session.add(workspace)
    await db_session.flush()
    session = SqlSession(workspace_id=workspace.id, user_id=admin_user.id, status="open")
    db_session.add(session)
    await db_session.commit()

    sessionmaker = async_sessionmaker(db_session.bind, expire_on_commit=False)
    async with sessionmaker() as statement, sessionmaker() as revoke:
        # What `run_statement` does: lock the session, check access, insert, commit.
        await statement.get(SqlSession, session.id, with_for_update=True)
        closing = asyncio.create_task(
            close_revoked_sessions(
                revoke, used_by(admin_user.id), SqlSession.workspace_id == workspace.id
            )
        )
        await asyncio.sleep(0.5)
        assert not closing.done()
        statement.add(
            Query(
                workspace_id=workspace.id,
                user_id=admin_user.id,
                sql="SELECT 1",
                status="running",
                origin="session",
                session_id=session.id,
            )
        )
        await statement.commit()
        assert await asyncio.wait_for(closing, 10) == 1

    row = (await db_session.execute(sa.select(Query.status, Query.error))).one()
    assert tuple(row) == ("failed", "session closed: access revoked")
    await db_session.refresh(session)
    assert (session.status, session.close_reason) == ("closed", "access_revoked")
