"""Taking access away ends the SQL sessions opened with it.

A session keeps what it built (attached catalogs, temp tables, views), so refusing its
next statement by name is not enough: the session itself has to end.
"""

import pytest
import pytest_asyncio
from conftest import seed_workspace
from sqlalchemy import event, select

from api.config import settings
from api.models.agent import Agent
from api.models.agent_grant import AgentGrant
from api.models.catalog import Catalog, WorkspaceCatalog
from api.models.catalog_grant import CatalogGrant
from api.models.query import Query
from api.models.sql_session import SqlSession
from api.models.storage_backend import StorageBackend
from api.models.user import User
from api.models.workspace import WorkspaceMember
from api.services.agent_registry import registry
from api.services.auth import hash_password
from api.services.sql_sessions import service as session_service


class _Socket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(text)


async def _user(db, name: str, role: str = "user") -> User:
    user = User(
        email=f"{name}@revoke.local", password_hash=hash_password("pw"), name=name, role=role
    )
    db.add(user)
    await db.commit()
    return user


@pytest.fixture(autouse=True)
def _sessions_enabled(monkeypatch):
    monkeypatch.setattr(settings, "sql_sessions_enabled", True)
    monkeypatch.setattr(settings, "sql_statement_wait_timeout_s", 0.0)


@pytest_asyncio.fixture
async def owner(db_session):
    return await _user(db_session, "owner", role="admin")


@pytest_asyncio.fixture
async def member(db_session):
    return await _user(db_session, "member")


@pytest_asyncio.fixture
async def owner_client(client, owner):
    await client.post("/auth/login", json={"email": owner.email, "password": "pw"})
    return client


@pytest_asyncio.fixture
async def workspace(db_session, owner, member):
    ws, _ = await seed_workspace(db_session, user_id=owner.id)
    db_session.add(WorkspaceMember(workspace_id=ws.id, user_id=member.id, role="writer"))
    await db_session.commit()
    return ws


@pytest_asyncio.fixture
async def sales(db_session, workspace, owner):
    """A second catalog, attached in scoped mode, that ``member`` may write."""
    return await _attach_sales(db_session, workspace, owner)


async def _attach_sales(db, workspace, owner) -> Catalog:
    backend = StorageBackend(kind="object_store", name="sales", root_uri="/s", created_by=owner.id)
    db.add(backend)
    await db.flush()
    catalog = Catalog(
        slug="sales",
        name="Sales",
        polaris_name="sales",
        storage_backend_id=backend.id,
        created_by=owner.id,
    )
    db.add(catalog)
    await db.flush()
    db.add(
        WorkspaceCatalog(
            workspace_id=workspace.id,
            catalog_id=catalog.id,
            is_default=False,
            attached_by=owner.id,
            access_mode="scoped",
        )
    )
    await db.commit()
    return catalog


async def _grant(db, catalog, user, tier="writer") -> CatalogGrant:
    grant = CatalogGrant(user_id=user.id, catalog_id=catalog.id, tier=tier, created_by=user.id)
    db.add(grant)
    await db.commit()
    return grant


@pytest_asyncio.fixture
async def agent(db_session):
    agent = Agent(provider="null", lifecycle="running", name="revoke-agent", status="healthy")
    db_session.add(agent)
    await db_session.commit()
    socket = _Socket()
    registry.register(agent.id, socket)  # type: ignore[arg-type]
    agent.socket = socket
    yield agent
    registry.unregister(agent.id)


async def _session(db, workspace, agent, user, *, status="open", active="test_ws") -> SqlSession:
    session = SqlSession(
        workspace_id=workspace.id,
        agent_id=agent.id if agent is not None else None,
        user_id=user.id,
        status=status,
        active_catalog=active,
    )
    db.add(session)
    await db.commit()
    return session


async def _is_live(db, session) -> bool:
    await db.refresh(session)
    return session.status in ("pending", "opening", "open")


async def test_detaching_a_catalog_ends_the_workspaces_sessions(
    owner_client, db_session, workspace, sales, agent, owner, member
):
    sessions = [
        await _session(db_session, workspace, agent, owner),
        await _session(db_session, workspace, agent, member, status="opening"),
        await _session(db_session, workspace, None, member, status="pending"),
    ]
    running = Query(
        workspace_id=workspace.id,
        agent_id=agent.id,
        user_id=owner.id,
        sql="SELECT 1",
        status="running",
        origin="session",
        session_id=sessions[0].id,
    )
    db_session.add(running)
    await db_session.commit()

    resp = await owner_client.delete(f"/workspaces/{workspace.slug}/catalogs/sales")
    assert resp.status_code == 204, resp.text

    for session in sessions:
        assert not await _is_live(db_session, session)
        assert (session.status, session.close_reason) == ("closed", "access_revoked")
    await db_session.refresh(running)
    assert (running.status, running.error) == ("failed", "session closed: access revoked")
    closed = [text for text in agent.socket.sent if "close_session" in text.lower()]
    assert [str(s.id) in "".join(closed) for s in sessions] == [True, True, False]


async def test_detaching_a_catalog_leaves_other_workspaces_and_ended_sessions(
    owner_client, db_session, workspace, sales, agent, owner
):
    elsewhere, _ = await seed_workspace(
        db_session, user_id=owner.id, slug="elsewhere", name="Elsewhere"
    )
    other = await _session(db_session, elsewhere, agent, owner)
    ended = await _session(db_session, workspace, agent, owner, status="expired")

    await owner_client.delete(f"/workspaces/{workspace.slug}/catalogs/sales")

    assert await _is_live(db_session, other)
    await db_session.refresh(ended)
    assert ended.status == "expired"


@pytest.mark.parametrize(("mode", "survives"), [("scoped", False), ("open", True)])
async def test_only_scoping_a_catalog_ends_sessions(
    owner_client, db_session, workspace, agent, member, mode, survives
):
    if mode == "open":
        await owner_client.patch(
            f"/workspaces/{workspace.slug}/catalogs/test_ws/access-mode",
            json={"access_mode": "scoped"},
        )
    session = await _session(db_session, workspace, agent, member)

    resp = await owner_client.patch(
        f"/workspaces/{workspace.slug}/catalogs/test_ws/access-mode", json={"access_mode": mode}
    )
    assert resp.status_code == 200, resp.text

    assert await _is_live(db_session, session) is survives


@pytest.mark.parametrize(("tier", "survives"), [("reader", False), ("writer", True)])
async def test_lowering_a_grant_ends_that_persons_sessions(
    owner_client, db_session, workspace, sales, agent, owner, member, tier, survives
):
    await _grant(db_session, sales, member)
    theirs = await _session(db_session, workspace, agent, member)
    anothers = await _session(db_session, workspace, agent, owner)

    resp = await owner_client.put(
        f"/workspaces/{workspace.slug}/catalogs/sales/grants",
        json={"user_id": str(member.id), "tier": tier},
    )
    assert resp.status_code == 200, resp.text

    assert await _is_live(db_session, theirs) is survives
    assert await _is_live(db_session, anothers)


async def test_removing_a_grant_ends_sessions_wherever_it_governs(
    owner_client, db_session, workspace, sales, agent, owner, member
):
    grant = await _grant(db_session, sales, member)
    scoped = await _session(db_session, workspace, agent, member)
    # Attached in open mode here, where grants decide nothing.
    elsewhere, _ = await seed_workspace(
        db_session, user_id=owner.id, slug="elsewhere", name="Elsewhere"
    )
    db_session.add(
        WorkspaceCatalog(
            workspace_id=elsewhere.id, catalog_id=sales.id, is_default=False, attached_by=owner.id
        )
    )
    await db_session.commit()
    opened = await _session(db_session, elsewhere, agent, member)

    resp = await owner_client.delete(
        f"/workspaces/{workspace.slug}/catalogs/sales/grants/{grant.id}"
    )
    assert resp.status_code == 204, resp.text

    assert not await _is_live(db_session, scoped)
    assert await _is_live(db_session, opened)


async def test_removing_a_grant_ends_sessions_that_ran_for_that_person(
    owner_client, db_session, workspace, sales, agent, member
):
    grant = await _grant(db_session, sales, member)
    account = await _user(db_session, "account")
    session = await _session(db_session, workspace, agent, account)
    db_session.add(
        Query(
            workspace_id=workspace.id,
            user_id=account.id,
            on_behalf_of_id=member.id,
            sql="SELECT 1",
            status="done",
            origin="session",
            session_id=session.id,
        )
    )
    await db_session.commit()

    await owner_client.delete(f"/workspaces/{workspace.slug}/catalogs/sales/grants/{grant.id}")

    assert not await _is_live(db_session, session)


async def test_removing_a_member_ends_their_sessions_in_that_workspace(
    owner_client, db_session, workspace, agent, owner, member
):
    theirs = await _session(db_session, workspace, agent, member)
    anothers = await _session(db_session, workspace, agent, owner)

    resp = await owner_client.delete(f"/admin/users/{member.id}/workspaces/{workspace.slug}")
    assert resp.status_code == 204, resp.text

    assert not await _is_live(db_session, theirs)
    assert await _is_live(db_session, anothers)


@pytest_asyncio.fixture
async def exec_ok(monkeypatch):
    async def fake_exec(db, session, query, timeout_s, catalogs, **_):
        return True

    monkeypatch.setattr(session_service, "dispatch_exec_statement", fake_exec)


async def test_a_session_on_a_detached_catalog_takes_no_statement(
    owner_client, db_session, workspace, agent, owner, exec_ok
):
    session = await _session(db_session, workspace, agent, owner, active="gone")
    resp = await owner_client.post(
        f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1"}
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "session_not_open"


async def test_a_statement_needs_access_to_the_sessions_agent(
    client, db_session, workspace, agent, member, exec_ok
):
    """Checked on every statement, so restricting an agent stops the sessions on it."""
    await client.post("/auth/login", json={"email": member.email, "password": "pw"})
    session = await _session(db_session, workspace, agent, member)

    async def run() -> int:
        url = f"/sql/sessions/{session.id}/statements"
        return (await client.post(url, json={"sql": "SELECT 1"})).status_code

    assert await run() == 202
    agent.access_mode = "restricted"
    await db_session.commit()
    assert await run() == 403

    grant = AgentGrant(agent_id=agent.id, workspace_id=workspace.id, tier="use")
    db_session.add(grant)
    await db_session.commit()
    assert await run() == 202

    await db_session.delete(grant)
    workspace.default_agent_id = agent.id
    await db_session.commit()
    assert await run() == 202


async def test_a_statement_on_an_open_agent_costs_no_access_query(
    owner_client, db_engine, db_session, workspace, agent, owner, exec_ok
):
    session = await _session(db_session, workspace, agent, owner)
    db_session.expunge_all()
    statements: list[str] = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(db_engine.sync_engine, "before_cursor_execute", record)
    try:
        resp = await owner_client.post(
            f"/sql/sessions/{session.id}/statements", json={"sql": "SELECT 1"}
        )
    finally:
        event.remove(db_engine.sync_engine, "before_cursor_execute", record)
    assert resp.status_code == 202, resp.text

    assert not [s for s in statements if "agent_grants" in s]
    assert len([s for s in statements if "FROM agents" in s]) == 1
    # Every statement pays each of these, so raise the number only on purpose.
    assert len(statements) == 10, "\n".join(statements)


async def test_a_session_opens_with_the_catalogs_attached_once_it_is_visible(
    owner_client, db_session, workspace, sales, agent, monkeypatch
):
    """A catalog detached while the session was being opened is not handed to it."""
    given: list[str] = []

    async def fake_open(db, session, catalogs):
        given.extend(c.slug for c in catalogs)
        session.status = "open"
        await db.commit()
        return True

    monkeypatch.setattr(session_service, "dispatch_open_session", fake_open)
    from api.routers import sql_sessions as router

    async def detach_meanwhile(*args, **kwargs):
        link = (
            await db_session.execute(
                select(WorkspaceCatalog).where(WorkspaceCatalog.catalog_id == sales.id)
            )
        ).scalar_one()
        await db_session.delete(link)
        await db_session.commit()

    monkeypatch.setattr(router, "check_dispatchable", detach_meanwhile)

    resp = await owner_client.post(
        f"/workspaces/{workspace.slug}/sql/sessions", json={"agent_id": str(agent.id)}
    )
    assert resp.status_code == 201, resp.text
    assert given == ["test_ws"]
