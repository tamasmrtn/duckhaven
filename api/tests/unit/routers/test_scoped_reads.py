"""Surfaces that describe tables or quote data follow the same grants as the data:
maintenance health and recommendations, and the error of someone else's run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from conftest import seed_workspace
from sqlalchemy import event, update

from api.config import settings
from api.models.catalog import Catalog, WorkspaceCatalog
from api.models.catalog_grant import CatalogGrant
from api.models.maintenance import MaintenanceRecommendation, TableHealthSample
from api.models.query import Query, Schedule
from api.models.sql_session import SqlSession
from api.models.storage_backend import StorageBackend
from api.models.user import Credential, User
from api.models.workspace import WorkspaceMember
from api.services.auth import generate_pat, hash_password, hash_token

ERROR = "Could not convert string 'jane@example.com' to INT32"
SQL = "SELECT * FROM analytics.payroll"


async def _user(db, name: str, role: str = "user") -> User:
    user = User(
        email=f"{name}@scoped.local", password_hash=hash_password("pw"), name=name, role=role
    )
    db.add(user)
    await db.commit()
    return user


@pytest_asyncio.fixture
async def owner(db_session):
    return await _user(db_session, "owner")


@pytest_asyncio.fixture
async def member(db_session, workspace):
    user = await _user(db_session, "member")
    db_session.add(WorkspaceMember(workspace_id=workspace[0].id, user_id=user.id, role="writer"))
    await db_session.commit()
    return user


@pytest_asyncio.fixture
async def workspace(db_session, owner):
    """A workspace whose catalog is scoped, with tables ``payroll`` and ``events``."""
    ws, catalog = await seed_workspace(db_session, user_id=owner.id)
    await db_session.execute(update(WorkspaceCatalog).values(access_mode="scoped"))
    await db_session.commit()
    return ws, catalog


@pytest_asyncio.fixture
async def as_member(client, member):
    await client.post("/auth/login", json={"email": member.email, "password": "pw"})
    return client


async def _grant(db, catalog, user, schema=None, table=None, tier="reader") -> None:
    db.add(
        CatalogGrant(
            user_id=user.id, catalog_id=catalog.id, schema_name=schema, table_name=table, tier=tier
        )
    )
    await db.commit()


async def _maintain(db, ws, catalog, table: str) -> MaintenanceRecommendation:
    db.add(
        TableHealthSample(
            workspace_id=ws.id,
            catalog_id=catalog.id,
            schema_name="analytics",
            table_name=table,
            score=40,
            total_data_bytes=10,
        )
    )
    rec = MaintenanceRecommendation(
        workspace_id=ws.id,
        catalog_id=catalog.id,
        schema_name="analytics",
        table_name=table,
        kind="compact_small_files",
        severity="warning",
        confidence="high",
        rationale="Small files",
        status="open",
    )
    db.add(rec)
    await db.commit()
    return rec


async def _seen(client, ws) -> tuple[list[str], list[str], int]:
    """Tables in the health page, tables in the recommendations, and the rollup's count."""
    health = (await client.get(f"/workspaces/{ws.slug}/health")).json()
    recs = (await client.get("/maintenance/recommendations", params={"limit": 1})).json()
    names = [r["table_name"] for r in recs["items"]]
    while recs["has_more"]:
        params = {"limit": 1, "cursor": recs["cursor"]}
        recs = (await client.get("/maintenance/recommendations", params=params)).json()
        names += [r["table_name"] for r in recs["items"]]
    rollup = (await client.get("/maintenance/health")).json()["summary"]["table_count"]
    assert health["summary"]["table_count"] == len(health["tables"])
    return sorted(t["table_name"] for t in health["tables"]), sorted(names), rollup


@pytest.mark.parametrize(
    ("node", "tables"),
    [
        (None, []),
        ({"tier": "metadata"}, ["events", "payroll"]),
        ({"schema": "analytics"}, ["events", "payroll"]),
        ({"schema": "analytics", "table": "events"}, ["events"]),
        ({"schema": "other"}, []),
    ],
)
async def test_maintenance_covers_the_tables_a_member_may_discover(
    as_member, db_session, workspace, member, node, tables
):
    ws, catalog = workspace
    for table in ("events", "payroll"):
        await _maintain(db_session, ws, catalog, table)
    if node is not None:
        await _grant(db_session, catalog, member, **node)

    assert await _seen(as_member, ws) == (tables, tables, len(tables))


async def test_maintenance_in_an_open_catalog_covers_every_table(as_member, db_session, workspace):
    ws, catalog = workspace
    await db_session.execute(update(WorkspaceCatalog).values(access_mode="open"))
    await _maintain(db_session, ws, catalog, "events")
    assert await _seen(as_member, ws) == (["events"], ["events"], 1)


async def test_a_detached_catalogs_maintenance_is_gone(as_member, db_session, workspace, member):
    ws, catalog = workspace
    await _grant(db_session, catalog, member, tier="writer")
    rec = await _maintain(db_session, ws, catalog, "events")
    link = await db_session.get(WorkspaceCatalog, (ws.id, catalog.id))
    await db_session.delete(link)
    await db_session.commit()

    assert await _seen(as_member, ws) == ([], [], 0)
    resp = await as_member.post(f"/maintenance/recommendations/{rec.id}/dismiss")
    assert resp.status_code == 404


async def test_a_tables_health_needs_a_grant_on_it(as_member, db_session, workspace, member):
    ws, catalog = workspace
    await _maintain(db_session, ws, catalog, "events")
    base = f"/workspaces/{ws.slug}/catalogs/{catalog.slug}/schemas/analytics/tables/events"

    assert (await as_member.get(f"{base}/health")).status_code == 404
    await _grant(db_session, catalog, member, tier="metadata")
    assert (await as_member.get(f"{base}/health")).status_code == 200


async def test_a_tables_health_leaves_out_another_catalogs_table_of_that_name(
    as_member, db_session, workspace, member, owner
):
    ws, catalog = workspace
    backend = StorageBackend(kind="object_store", name="b", root_uri="/b", created_by=owner.id)
    db_session.add(backend)
    await db_session.flush()
    other = Catalog(
        slug="other",
        name="Other",
        polaris_name="other",
        storage_backend_id=backend.id,
        created_by=owner.id,
    )
    db_session.add(other)
    await db_session.flush()
    db_session.add(
        WorkspaceCatalog(
            workspace_id=ws.id, catalog_id=other.id, is_default=False, attached_by=owner.id
        )
    )
    await _grant(db_session, catalog, member)
    ours = await _maintain(db_session, ws, catalog, "events")
    await _maintain(db_session, ws, other, "events")

    url = f"/workspaces/{ws.slug}/catalogs/{catalog.slug}/schemas/analytics/tables/events/health"
    recs = (await as_member.get(url)).json()["recommendations"]
    assert [r["id"] for r in recs] == [str(ours.id)]
    # Both are in the workspace's health, not whichever was scanned last.
    assert (await _seen(as_member, ws))[0] == ["events", "events"]


@pytest.mark.parametrize("action", ["dismiss", "apply"])
@pytest.mark.parametrize(("tier", "allowed"), [(None, False), ("reader", False), ("writer", True)])
async def test_acting_on_a_recommendation_needs_write_on_the_table(
    as_member, db_session, workspace, member, monkeypatch, action, tier, allowed
):
    ws, catalog = workspace
    rec = await _maintain(db_session, ws, catalog, "events")
    if tier is not None:
        await _grant(db_session, catalog, member, schema="analytics", tier=tier)
    started = []

    async def start(db, **kwargs):
        started.append(kwargs["recommendation"].id)

    async def permitted(*args):
        return True

    monkeypatch.setattr("api.services.maintenance.apply.start_apply", start)
    monkeypatch.setattr("api.services.rbac.has_permission", permitted)

    resp = await as_member.post(f"/maintenance/recommendations/{rec.id}/{action}")

    assert (resp.status_code < 300) is allowed, resp.text
    if not allowed:
        assert resp.status_code == 404
        assert started == []


async def _failed(db, ws, user, **columns) -> Query:
    query = Query(
        workspace_id=ws.id,
        user_id=user.id if user is not None else None,
        sql=SQL,
        status="failed",
        error=ERROR,
        active_catalog="test_ws",
        active_schema="analytics",
        **columns,
    )
    db.add(query)
    await db.commit()
    return query


async def _errors(client, ws, query) -> tuple[str, str]:
    """The error as History lists it, and as the run's own page has it."""
    listed = (await client.get(f"/workspaces/{ws.slug}/queries")).json()["items"]
    [row] = [r for r in listed if r["id"] == str(query.id)]
    return row["error"], (await client.get(f"/queries/{query.id}")).json()["error"]


async def test_whoever_ran_a_query_sees_its_error(as_member, db_session, workspace, member):
    query = await _failed(db_session, workspace[0], member)
    assert await _errors(as_member, workspace[0], query) == (ERROR, ERROR)


async def test_a_run_the_assistant_made_for_someone_is_theirs(
    as_member, db_session, workspace, member
):
    account = await _user(db_session, "account")
    query = await _failed(db_session, workspace[0], account, on_behalf_of_id=member.id)
    assert await _errors(as_member, workspace[0], query) == (ERROR, ERROR)


async def test_another_members_error_follows_the_grants(
    as_member, db_session, workspace, member, owner
):
    ws, catalog = workspace
    query = await _failed(db_session, ws, owner)

    listed, opened = await _errors(as_member, ws, query)
    assert "jane" not in listed + opened
    assert listed == "Open the run to see its error."
    assert "access to the data" in opened

    await _grant(db_session, catalog, member, schema="analytics", table="payroll")
    listed, opened = await _errors(as_member, ws, query)
    assert "jane" not in listed
    assert opened == ERROR

    # Hiding it is for the response only.
    await db_session.refresh(query)
    assert query.error == ERROR


async def test_errors_are_shown_where_no_catalog_is_scoped(as_member, db_session, workspace, owner):
    query = await _failed(db_session, workspace[0], owner)
    await db_session.execute(update(WorkspaceCatalog).values(access_mode="open"))
    await db_session.commit()
    assert await _errors(as_member, workspace[0], query) == (ERROR, ERROR)


async def test_schedule_and_session_lists_hide_the_same_errors(
    as_member, db_session, workspace, owner, monkeypatch
):
    monkeypatch.setattr(settings, "sql_sessions_enabled", True)
    ws, _catalog = workspace
    schedule = Schedule(workspace_id=ws.id, cron="0 * * * *", created_by=owner.id)
    session = SqlSession(workspace_id=ws.id, user_id=owner.id, status="open")
    db_session.add_all([schedule, session])
    await db_session.commit()
    await _failed(db_session, ws, None, schedule_id=schedule.id, origin="scheduled")
    await _failed(db_session, ws, owner, session_id=session.id, origin="session")

    for url in (
        f"/workspaces/{ws.slug}/schedule-runs",
        f"/workspaces/{ws.slug}/schedules/{schedule.id}/runs",
        f"/sql/sessions/{session.id}/statements",
    ):
        resp = await as_member.get(url)
        assert resp.status_code == 200, resp.text
        assert [r["error"] for r in resp.json()["items"]] == ["Open the run to see its error."]


async def test_acting_for_someone_does_not_show_another_persons_error(
    client, db_session, workspace, member, owner
):
    """The assistant's own account ran both; only the run for this person is theirs."""
    ws, catalog = workspace
    account = await _user(db_session, "account")
    db_session.add(WorkspaceMember(workspace_id=ws.id, user_id=account.id, role="reader"))
    await _grant(db_session, catalog, account)
    token = generate_pat()
    db_session.add(
        Credential(
            user_id=account.id,
            on_behalf_of_id=member.id,
            kind="pat",
            token_hash=hash_token(token),
            expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
        )
    )
    await db_session.commit()
    theirs = await _failed(db_session, ws, account, on_behalf_of_id=member.id)
    anothers = await _failed(db_session, ws, account, on_behalf_of_id=owner.id)

    headers = {"Authorization": f"Bearer {token}"}
    assert (await client.get(f"/queries/{theirs.id}", headers=headers)).json()["error"] == ERROR
    hidden = (await client.get(f"/queries/{anothers.id}", headers=headers)).json()["error"]
    assert "jane" not in hidden


async def test_a_page_of_runs_costs_the_same_however_many_failed(
    as_member, db_engine, db_session, workspace, member, owner
):
    ws, _catalog = workspace

    async def statements() -> int:
        seen: list[str] = []

        def record(conn, cursor, statement, *args):
            seen.append(statement)

        event.listen(db_engine.sync_engine, "before_cursor_execute", record)
        try:
            await as_member.get(f"/workspaces/{ws.slug}/queries")
        finally:
            event.remove(db_engine.sync_engine, "before_cursor_execute", record)
        return len(seen)

    await _failed(db_session, ws, member)
    own_only = await statements()
    await _failed(db_session, ws, owner)
    with_one = await statements()
    for _ in range(5):
        await _failed(db_session, ws, owner)

    assert await statements() == with_one <= own_only + 2
