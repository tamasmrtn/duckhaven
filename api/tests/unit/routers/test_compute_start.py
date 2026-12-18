"""Starting compute for a workspace without running anything on it.

The catalog's sample, recount, DuckLake DDL, export and maintenance run on a
connected agent and never start one; ``POST /workspaces/{ws}/compute/start`` is how
a member brings compute up for them. It starts what a query would, with the
same ``use`` tier a query needs.
"""

from __future__ import annotations

import uuid

import pytest
from conftest import seed_workspace
from httpx import AsyncClient
from sqlalchemy import select

from api.models.agent import Agent
from api.models.user import User
from api.services.agent_registry import registry
from api.services.auth import hash_password


@pytest.fixture(autouse=True)
def _clear_registry():
    yield
    for cid in list(registry.connected_ids()):
        registry.unregister(uuid.UUID(cid))


class _FakeWS:
    async def send_text(self, payload: str) -> None:
        return None


@pytest.fixture
async def member(db_session) -> User:
    user = User(email="cs@test.local", password_hash=hash_password("pw"), name="C", role="user")
    db_session.add(user)
    await db_session.flush()
    ws, _ = await seed_workspace(db_session, user_id=user.id, slug="cs-ws", name="CS")
    user.ws = ws
    await db_session.commit()
    return user


@pytest.fixture
async def member_client(client: AsyncClient, member: User) -> AsyncClient:
    resp = await client.post("/auth/login", json={"email": member.email, "password": "pw"})
    assert resp.status_code == 200, resp.text
    return client


async def _agent(db, name: str, **fields) -> Agent:
    fields.setdefault("status", "unavailable")
    fields.setdefault("provider", "null")
    fields.setdefault("lifecycle", "terminated")
    agent = Agent(name=name, **fields)
    db.add(agent)
    await db.commit()
    return agent


async def test_with_nothing_named_it_starts_one_pool_agent(member_client, db_session):
    first = await member_client.post("/workspaces/cs-ws/compute/start", json={})
    assert first.status_code == 202, first.text
    assert first.json()["lifecycle"] == "provisioning"
    assert first.json()["automatic"] is True

    # A second click while it starts reports the same agent rather than adding one.
    again = await member_client.post("/workspaces/cs-ws/compute/start", json={})
    assert again.status_code == 202, again.text
    assert again.json()["id"] == first.json()["id"]
    pool = (await db_session.execute(select(Agent).where(Agent.pool_key.is_not(None)))).scalars()
    assert len(pool.all()) == 1


async def test_it_restarts_a_stopped_agent_the_member_can_use(member_client, db_session):
    agent = await _agent(db_session, "team-compute")

    resp = await member_client.post(
        "/workspaces/cs-ws/compute/start", json={"agent_id": str(agent.id)}
    )

    assert resp.status_code == 202, resp.text
    assert (resp.json()["id"], resp.json()["lifecycle"]) == (str(agent.id), "provisioning")
    assert resp.json()["automatic"] is False


async def test_it_leaves_a_running_agent_alone(member_client, db_session):
    agent = await _agent(db_session, "busy", lifecycle="running", status="healthy")
    registry.register(agent.id, _FakeWS())  # type: ignore[arg-type]

    resp = await member_client.post(
        "/workspaces/cs-ws/compute/start", json={"agent_id": str(agent.id)}
    )

    assert resp.status_code == 202, resp.text
    await db_session.refresh(agent)
    assert agent.lifecycle == "running"


async def test_a_restricted_agent_without_a_grant_is_invisible(member_client, db_session):
    agent = await _agent(db_session, "locked", access_mode="restricted")

    resp = await member_client.post(
        "/workspaces/cs-ws/compute/start", json={"agent_id": str(agent.id)}
    )

    assert resp.status_code == 404
    await db_session.refresh(agent)
    assert agent.lifecycle == "terminated"


async def test_with_nothing_named_it_starts_the_workspace_default(
    member_client, db_session, member
):
    """The default is usable by every member, restricted or not, and nothing is
    added to the pool."""
    default = await _agent(db_session, "ws-default", access_mode="restricted")
    member.ws.default_agent_id = default.id
    await db_session.commit()

    resp = await member_client.post("/workspaces/cs-ws/compute/start", json={})

    assert resp.status_code == 202, resp.text
    assert (resp.json()["id"], resp.json()["lifecycle"]) == (str(default.id), "provisioning")
    pool = (await db_session.execute(select(Agent).where(Agent.pool_key.is_not(None)))).scalars()
    assert pool.all() == []


async def test_an_agent_shutting_down_is_refused(member_client, db_session):
    agent = await _agent(db_session, "leaving", lifecycle="terminating")

    resp = await member_client.post(
        "/workspaces/cs-ws/compute/start", json={"agent_id": str(agent.id)}
    )

    assert resp.status_code == 409
    assert resp.json()["error"] == "not_startable"


async def test_a_non_member_cannot_start_compute_for_the_workspace(client, db_session, member):
    outsider = User(
        email="out@test.local", password_hash=hash_password("pw"), name="O", role="user"
    )
    db_session.add(outsider)
    await db_session.commit()
    await client.post("/auth/login", json={"email": outsider.email, "password": "pw"})

    resp = await client.post("/workspaces/cs-ws/compute/start", json={})

    assert resp.status_code in (403, 404)
    assert (await db_session.execute(select(Agent))).scalars().all() == []


async def test_the_default_is_ready_only_once_it_has_reported(member_client, db_session, member):
    """An agent is connected a moment before it reports what it is, and nothing is
    sent to it until then; a client waiting on it must not retry in between."""
    default = await _agent(db_session, "ws-default", lifecycle="running", status="healthy")
    member.ws.default_agent_id = default.id
    await db_session.commit()
    registry.register(default.id, _FakeWS())  # type: ignore[arg-type]

    connected = (await member_client.get("/workspaces/cs-ws")).json()["default_agent"]
    assert (connected["status"], connected["ready"]) == ("healthy", False)

    default.capabilities = {"runtime_id": "2.0"}
    await db_session.commit()
    reported = (await member_client.get("/workspaces/cs-ws")).json()["default_agent"]
    assert reported["ready"] is True


async def test_a_connected_default_that_has_not_reported_is_returned_as_is(
    member_client, db_session, member
):
    """Clicking Start again while the default is connecting must not answer 503."""
    default = await _agent(db_session, "ws-default", lifecycle="running", status="healthy")
    member.ws.default_agent_id = default.id
    await db_session.commit()
    registry.register(default.id, _FakeWS())  # type: ignore[arg-type]

    resp = await member_client.post("/workspaces/cs-ws/compute/start", json={})

    assert resp.status_code == 202, resp.text
    assert (resp.json()["id"], resp.json()["lifecycle"]) == (str(default.id), "running")
