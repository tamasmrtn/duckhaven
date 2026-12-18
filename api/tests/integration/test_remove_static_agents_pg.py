"""Migration 0074 removes static agents on real Postgres.

The unit test (``test_migration_0074``) runs the statements on SQLite, which does
not enforce foreign keys. Here they are enforced: deleting an agent fails outright
if a reference without an ``ON DELETE`` rule is left pointing at it, so this is
where the order of the migration's statements is actually tested.

The integration schema comes from ``create_all``, which already has the columns
NOT NULL; the test relaxes them first to stand in for the schema before 0074.
Needs only ``DATABASE_URL``.
"""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy.exc import IntegrityError

from api.models.agent import Agent
from api.models.agent_grant import AgentGrant
from api.models.query import Query, SavedQuery
from api.models.sql_session import SqlSession
from api.models.user import Credential, User
from api.models.workspace import Workspace

pytestmark = pytest.mark.integration

MIGRATION = (
    Path(__file__).resolve().parents[2] / "alembic" / "versions" / "0074_remove_static_agents.py"
)


def _upgrade(sync_conn) -> None:
    spec = importlib.util.spec_from_file_location("migration_0074", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.op = Operations(MigrationContext.configure(sync_conn))
    module.upgrade()


async def test_static_agents_go_and_their_history_stays(db_session, admin_user: User):
    async with db_session.bind.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE agents ALTER COLUMN provider DROP NOT NULL"))
        await conn.execute(sa.text("ALTER TABLE agents ALTER COLUMN lifecycle DROP NOT NULL"))

    static = Agent(name="operator-box", status="unavailable", provider=None, lifecycle=None)
    elastic = Agent(name="elastic-1", status="healthy", provider="docker", lifecycle="running")
    ws = Workspace(slug="analytics", name="Analytics")
    db_session.add_all([static, elastic, ws])
    await db_session.flush()
    ws.default_agent_id = static.id
    static_session = SqlSession(workspace_id=ws.id, agent_id=static.id, status="open")
    elastic_session = SqlSession(workspace_id=ws.id, agent_id=elastic.id, status="open")
    db_session.add_all([static_session, elastic_session])
    await db_session.flush()
    db_session.add_all(
        [
            Query(workspace_id=ws.id, sql="SELECT 1", status="done", agent_id=static.id),
            Query(workspace_id=ws.id, sql="SELECT 2", status="done", agent_id=elastic.id),
            Query(
                workspace_id=ws.id,
                sql="SELECT 3",
                status="running",
                agent_id=static.id,
                session_id=static_session.id,
                origin="session",
            ),
            Query(
                workspace_id=ws.id,
                sql="SELECT 4",
                status="running",
                agent_id=elastic.id,
                session_id=elastic_session.id,
                origin="session",
            ),
            SavedQuery(
                workspace_id=ws.id,
                name="nightly",
                sql="SELECT 1",
                default_agent_id=static.id,
                created_by=admin_user.id,
                updated_by=admin_user.id,
            ),
            AgentGrant(agent_id=static.id, user_id=admin_user.id, tier="use"),
            AgentGrant(agent_id=elastic.id, user_id=admin_user.id, tier="use"),
            Credential(agent_id=static.id, kind="agent_session", token="dh_sess_static"),
            Credential(agent_id=elastic.id, kind="agent_session", token="dh_sess_elastic"),
            Credential(
                kind="agent_bootstrap",
                token="dh_boot_unbound",
                expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
            ),
        ]
    )
    await db_session.commit()
    elastic_id, ws_id = elastic.id, ws.id
    static_session_id, elastic_session_id = static_session.id, elastic_session.id

    async with db_session.bind.begin() as conn:
        await conn.run_sync(_upgrade)

    db_session.expunge_all()
    assert (await db_session.scalars(sa.select(Agent.id))).all() == [elastic_id]
    # History stays, showing an unknown agent where the static one ran it.
    ran_on = dict((await db_session.execute(sa.select(Query.sql, Query.agent_id))).all())
    assert ran_on == {
        "SELECT 1": None,
        "SELECT 2": elastic_id,
        "SELECT 3": None,
        "SELECT 4": elastic_id,
    }
    # What was still running on it failed, as a disconnect would have failed it.
    status = dict((await db_session.execute(sa.select(Query.sql, Query.status))).all())
    assert status == {
        "SELECT 1": "done",
        "SELECT 2": "done",
        "SELECT 3": "failed",
        "SELECT 4": "running",
    }
    sessions = dict((await db_session.execute(sa.select(SqlSession.id, SqlSession.status))).all())
    assert sessions == {static_session_id: "failed", elastic_session_id: "open"}
    assert await db_session.scalar(sa.select(SavedQuery.default_agent_id)) is None
    # The workspace picks compute automatically from now on.
    assert (await db_session.get(Workspace, ws_id)).default_agent_id is None
    # Its grants and session went with it; the elastic agent's stayed.
    assert (await db_session.scalars(sa.select(AgentGrant.agent_id))).all() == [elastic_id]
    assert (await db_session.scalars(sa.select(Credential.token))).all() == ["dh_sess_elastic"]


async def test_an_agent_without_a_provider_cannot_be_written_after_the_upgrade(db_session):
    async with db_session.bind.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE agents ALTER COLUMN provider DROP NOT NULL"))
        await conn.execute(sa.text("ALTER TABLE agents ALTER COLUMN lifecycle DROP NOT NULL"))
        await conn.run_sync(_upgrade)

    with pytest.raises(IntegrityError):
        async with db_session.bind.begin() as conn:
            await conn.execute(
                sa.text(
                    "INSERT INTO agents (id, name, status, access_mode) "
                    "VALUES (gen_random_uuid(), 'byo', 'unavailable', 'open')"
                )
            )
