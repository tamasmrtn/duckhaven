"""What finished statements do to a view's owner and lineage."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from api.models.lineage import LineageEdge
from api.models.query import Query
from api.models.user import User
from api.models.view_owner import ViewOwner
from api.services.lineage.ingest import WorkspaceCatalogs, record_execution_lineage
from api.services.views import ViewChange, record_view_changes, view_changes


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("CREATE VIEW c.s.v AS SELECT 1", [ViewChange("create", "c", "s", "v")]),
        ("CREATE OR REPLACE VIEW v (a) AS SELECT 1", [ViewChange("create", None, None, "v")]),
        ("CREATE VIEW IF NOT EXISTS s.v AS SELECT 1", []),
        ("CREATE TEMP VIEW v AS SELECT 1", []),
        ("DROP VIEW IF EXISTS s.v CASCADE", [ViewChange("drop", None, "s", "v")]),
        ('ALTER VIEW s.v RENAME TO "W x"', [ViewChange("rename", None, "s", "v", "W x")]),
        ("DROP SCHEMA c.s CASCADE", [ViewChange("drop_schema", "c", "s")]),
        ("ALTER TABLE s.t RENAME TO u", []),
        ("CREATE TABLE view_log AS SELECT 1", []),
    ],
)
def test_the_view_changes_a_statement_makes(sql, expected):
    assert view_changes(sql) == expected


CATALOG = uuid.uuid4()
CONTEXT = WorkspaceCatalogs(catalogs=[], ids={"lake": CATALOG}, default_slug="lake")


@pytest.fixture
async def ana(db_session) -> User:
    user = User(email="ana@test.local", password_hash="x", name="Ana", role="user")
    db_session.add(user)
    await db_session.commit()
    return user


async def _run(db_session, user: User, sql: str) -> None:
    now = datetime.now(UTC)
    query = Query(
        workspace_id=uuid.uuid4(),
        user_id=user.id,
        sql=sql,
        status="done",
        active_catalog="lake",
        started_at=now,
        finished_at=now,
    )
    db_session.add(query)
    await db_session.flush()
    await record_execution_lineage(db_session, query, context=CONTEXT)
    await record_view_changes(db_session, query, CONTEXT)
    await db_session.commit()


async def _owners(db_session) -> list[tuple[str, str]]:
    rows = await db_session.execute(sa.select(ViewOwner.schema_name, ViewOwner.view_name))
    return sorted(tuple(r) for r in rows)


async def _edges(db_session) -> set[tuple[str, str]]:
    rows = await db_session.execute(sa.select(LineageEdge.source_table, LineageEdge.target_table))
    return {tuple(r) for r in rows}


async def test_a_view_is_owned_by_who_made_it_until_it_is_dropped(db_session, ana):
    await _run(db_session, ana, "CREATE VIEW s.v AS SELECT * FROM s.t")
    assert await _owners(db_session) == [("s", "v")]

    await _run(db_session, ana, "DROP VIEW S.V")
    assert await _owners(db_session) == []


async def test_dropping_a_schema_forgets_its_views(db_session, ana):
    await _run(db_session, ana, "CREATE VIEW s.v AS SELECT * FROM s.t")

    await _run(db_session, ana, "DROP SCHEMA s CASCADE")

    assert await _owners(db_session) == []


async def test_a_renamed_view_takes_its_owner_and_lineage_with_it(db_session, ana):
    await _run(db_session, ana, "CREATE VIEW s.v AS SELECT * FROM s.t")

    await _run(db_session, ana, "ALTER VIEW s.v RENAME TO v2")

    assert await _owners(db_session) == [("s", "v2")]
    assert await _edges(db_session) == {("t", "v2")}


async def test_dbt_replacing_a_view_leaves_lineage_on_its_name(db_session, ana):
    """dbt makes the successor beside it, renames the view aside and the successor in."""
    await _run(db_session, ana, "CREATE VIEW s.v AS SELECT * FROM s.t")
    await _run(db_session, ana, "CREATE TABLE s.report AS SELECT * FROM s.v")

    await _run(db_session, ana, "CREATE VIEW s.v__dbt_tmp AS SELECT * FROM s.u")
    await _run(db_session, ana, "ALTER VIEW s.v RENAME TO v__dbt_backup")
    await _run(db_session, ana, "ALTER VIEW s.v__dbt_tmp RENAME TO v")
    await _run(db_session, ana, "DROP VIEW s.v__dbt_backup")

    assert await _edges(db_session) == {("t", "v"), ("u", "v"), ("v", "report")}
    assert await _owners(db_session) == [("s", "v")]
