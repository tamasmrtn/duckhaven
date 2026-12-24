import uuid

import pytest
import sqlalchemy as sa
from conftest import seed_workspace

from api.config import settings
from api.models.agent import Agent
from api.models.query import Query
from api.models.user import Credential
from api.services.compute import service

pytestmark = pytest.mark.asyncio


async def _agents(db):
    return (await db.execute(sa.select(Agent))).scalars().all()


async def test_resolve_pool_key_from_backend_kinds(db_session):
    ws, _ = await seed_workspace(db_session, user_id=uuid.uuid4(), backend_kind="object_store")
    assert await service.resolve_pool_key(db_session, ws) == "object_store"


async def test_ensure_agent_provisions_when_none(session_factory, elastic_on, null_backend):
    async with session_factory() as db:
        agent = await service.ensure_agent(db, "object_store")
        assert agent is not None

    async with session_factory() as db:
        rows = await _agents(db)
        assert len(rows) == 1
        row = rows[0]
        assert row.provider == "null"
        assert row.lifecycle == "provisioning"
        assert row.pool_key == "object_store"
        assert row.instance_id and row.instance_id in null_backend._instances
        # A bootstrap credential bound to this row was minted for dial-home.
        cred = (
            await db.execute(
                sa.select(Credential).where(
                    Credential.agent_id == row.id, Credential.kind == "agent_bootstrap"
                )
            )
        ).scalar_one()
        assert cred.token.startswith("dh_boot_")


async def test_ensure_agent_coalesces_under_cap(session_factory, elastic_on):
    """Two asks for the same pool provision exactly one agent (cap = 1)."""
    async with session_factory() as db:
        first = await service.ensure_agent(db, "object_store")
    async with session_factory() as db:
        second = await service.ensure_agent(db, "object_store")
    assert first is not None
    assert second is None
    async with session_factory() as db:
        assert len(await _agents(db)) == 1


async def test_ensure_agent_provision_failure_marks_failed(
    session_factory, elastic_on, null_backend, monkeypatch
):
    async def boom(_req):
        raise RuntimeError("cloud down")

    monkeypatch.setattr(null_backend, "provision", boom)
    async with session_factory() as db:
        assert await service.ensure_agent(db, "object_store") is None
    async with session_factory() as db:
        row = (await _agents(db))[0]
        assert row.lifecycle == "failed"
        assert row.terminated_at is not None


async def _seed_running_elastic_agent(db, pool_key="object_store"):
    from datetime import UTC, datetime

    agent = Agent(
        name="e",
        status="healthy",
        capabilities={"duckdb_version": "1.5.5", "extensions": ["httpfs"]},
        provider="null",
        lifecycle="running",
        pool_key=pool_key,
        instance_id="dh-bind",
        provisioned_at=datetime.now(tz=UTC),
    )
    db.add(agent)
    await db.flush()
    return agent


async def test_bind_queued_work_dispatches_matching_query(session_factory, elastic_on, monkeypatch):
    """A registering elastic agent picks up a queued query for its pool."""
    from api.models.query import Query
    from api.services.compute import service

    dispatched: list = []

    async def fake_dispatch(db, query, **kwargs):
        dispatched.append(query.id)

    monkeypatch.setattr("api.services.query.dispatch_query", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db)
        db.add(
            Query(
                workspace_id=ws.id,
                agent_id=None,
                sql="SELECT 1",
                status="queued",
                origin="elastic",
            )
        )
        await db.commit()
        bound = await service.bind_queued_work(db, agent)

    assert bound == 1
    assert len(dispatched) == 1


async def test_bind_queued_work_dispatches_a_parked_dashboard_run(
    session_factory, elastic_on, monkeypatch
):
    """A dashboard widget's pool run keeps its own origin and is bound like any pool run."""
    from api.models.query import Query
    from api.services.compute import service

    dispatched: list = []

    async def fake_dispatch(db, query, **kwargs):
        dispatched.append(query.origin)

    monkeypatch.setattr("api.services.query.dispatch_query", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db)
        db.add(Query(workspace_id=ws.id, sql="SELECT 1", status="queued", origin="dashboard"))
        await db.commit()
        bound = await service.bind_queued_work(db, agent)

    assert bound == 1
    assert dispatched == ["dashboard"]


async def test_bind_queued_work_skips_other_pools(session_factory, elastic_on, monkeypatch):
    """A queued query whose workspace needs a different pool is left for another agent."""
    from api.models.query import Query
    from api.services.compute import service

    async def fake_dispatch(db, query, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("should not dispatch a mismatched pool")

    monkeypatch.setattr("api.services.query.dispatch_query", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4(), backend_kind="object_store")
        # Agent serves a different pool than the workspace needs.
        agent = await _seed_running_elastic_agent(db, pool_key="adls")
        db.add(
            Query(
                workspace_id=ws.id,
                agent_id=None,
                sql="SELECT 1",
                status="queued",
                origin="elastic",
            )
        )
        await db.commit()
        bound = await service.bind_queued_work(db, agent)

    assert bound == 0


async def test_record_activity_touches_only_the_agent_it_names(db_session):
    used = Agent(name="used", status="healthy", provider="null", lifecycle="running")
    idle = Agent(name="idle", status="healthy", provider="null", lifecycle="running")
    db_session.add_all([used, idle])
    await db_session.commit()

    await service.record_activity(db_session, used.id)
    await db_session.commit()
    await db_session.refresh(used)
    await db_session.refresh(idle)

    assert used.last_active_at is not None
    assert idle.last_active_at is None


async def test_null_backend_reports_no_address(null_backend):
    """Nothing to report: a null instance is one the test harness started itself, and
    it advertises its own result host."""
    assert await null_backend.address("dh-agent-whatever") is None


async def test_resolve_result_host_asks_the_backend(monkeypatch, null_backend):
    """The control plane created the instance, so the backend is the authority on where
    it can be reached."""

    async def _address(instance_id):
        assert instance_id == "dh-agent-1"
        return "10.42.3.7"

    monkeypatch.setattr(null_backend, "address", _address)
    agent = Agent(
        lifecycle="running",
        name="e",
        status="unavailable",
        provider="null",
        instance_id="dh-agent-1",
    )

    assert await service.resolve_result_host(agent) == "10.42.3.7"


async def test_resolve_result_host_waits_for_an_instance(monkeypatch, null_backend):
    """An agent with no instance yet has nothing to ask the backend about."""

    async def _address(instance_id):
        raise AssertionError("asked the backend about no instance")

    monkeypatch.setattr(null_backend, "address", _address)
    agent = Agent(provider="null", lifecycle="provisioning", name="s", status="unavailable")
    assert await service.resolve_result_host(agent) is None


async def test_resolve_result_host_survives_a_backend_failure(monkeypatch, null_backend):
    """A transient cloud error must not fail the agent's registration; the address is
    resolved again when a result is first fetched (``ensure_result_host``)."""

    async def _boom(instance_id):
        raise RuntimeError("ARM unavailable")

    monkeypatch.setattr(null_backend, "address", _boom)
    agent = Agent(
        lifecycle="running",
        name="e",
        status="unavailable",
        provider="null",
        instance_id="dh-agent-2",
    )

    assert await service.resolve_result_host(agent) is None


async def test_ensure_result_host_resolves_and_persists(session_factory, monkeypatch, null_backend):
    """Registration can legitimately leave the address unknown, so it is resolved when
    first needed and stored so the next fetch does not pay for it again."""

    async def _address(instance_id):
        return "10.42.3.11"

    monkeypatch.setattr(null_backend, "address", _address)

    async with session_factory() as db:
        agent = Agent(
            lifecycle="running",
            name="e",
            status="healthy",
            provider="null",
            instance_id="dh-agent-3",
            result_host=None,
        )
        db.add(agent)
        await db.commit()
        agent_id = agent.id

        assert await service.ensure_result_host(db, agent) == "10.42.3.11"

    async with session_factory() as db:
        assert (await db.get(Agent, agent_id)).result_host == "10.42.3.11"


async def test_ensure_result_host_keeps_a_known_address(session_factory, monkeypatch, null_backend):
    """A host already on the row wins: it may have been advertised by the agent, which
    is more authoritative than cloud metadata."""

    async def _boom(instance_id):
        raise AssertionError("backend must not be consulted when the host is known")

    monkeypatch.setattr(null_backend, "address", _boom)

    async with session_factory() as db:
        agent = Agent(
            lifecycle="running",
            name="e",
            status="healthy",
            provider="null",
            instance_id="dh-agent-4",
            result_host="agent.internal",
        )
        db.add(agent)
        await db.commit()

        assert await service.ensure_result_host(db, agent) == "agent.internal"


async def test_terminate_agent_gives_up_presence(session_factory, elastic_on, null_backend):
    """Deleting a container group is not instant, and until it completes the agent keeps
    heartbeating -- refreshing last_ping_at and re-asserting healthy. Presence is read
    from those columns, so a terminated agent that keeps its ownership row stays
    selectable by the picker and queries get dispatched into a dying container."""
    from datetime import UTC, datetime

    from api.services.agent_dispatch import connected_agent_ids

    async with session_factory() as db:
        agent = Agent(
            name="e",
            status="healthy",
            provider="null",
            lifecycle="running",
            instance_id="dh-agent-term",
            owner_id="api",
            owner_url="http://10.0.0.1:8000",
            last_ping_at=datetime.now(tz=UTC),
        )
        db.add(agent)
        await db.commit()
        agent_id = agent.id
        assert str(agent_id) in await connected_agent_ids(db)

        await service.terminate_agent(db, agent, reason="test")

    async with session_factory() as db:
        row = await db.get(Agent, agent_id)
        assert row.lifecycle == "terminated"
        assert row.status == "unavailable"
        assert row.owner_url is None
        assert row.owner_id is None
        # The point of the fix: no longer advertised as connected anywhere.
        assert str(agent_id) not in await connected_agent_ids(db)


async def _with_session_token(session_factory, lifecycle: str) -> uuid.UUID:
    """An agent in ``lifecycle`` holding both kinds of token."""
    async with session_factory() as db:
        agent = Agent(
            name="e",
            status="healthy",
            provider="null",
            lifecycle=lifecycle,
            instance_id="dh-agent-token",
        )
        db.add(agent)
        await db.flush()
        for kind in ("agent_session", "agent_bootstrap"):
            db.add(Credential(agent_id=agent.id, kind=kind, token=f"old-{kind}"))
        await db.commit()
        return agent.id


async def _tokens(session_factory) -> set[str]:
    async with session_factory() as db:
        return set((await db.execute(sa.select(Credential.token))).scalars())


async def test_terminating_an_agent_revokes_its_tokens(session_factory, null_backend):
    agent_id = await _with_session_token(session_factory, "running")
    async with session_factory() as db:
        await service.terminate_agent(db, await db.get(Agent, agent_id), reason="test")
    assert await _tokens(session_factory) == set()


async def test_restarting_an_agent_revokes_the_last_instances_tokens(
    session_factory, elastic_on, null_backend
):
    agent_id = await _with_session_token(session_factory, "failed")
    async with session_factory() as db:
        await service.restart_elastic_agent(db, await db.get(Agent, agent_id))
    tokens = await _tokens(session_factory)
    assert len(tokens) == 1
    assert tokens.pop().startswith("dh_boot_")


async def test_bind_queued_work_replays_the_requested_catalog_and_timeout(
    session_factory, elastic_on, null_backend, monkeypatch
):
    """A run parked during a cold start is dispatched from here, outside the request that
    created it, so the catalog and timeout the user chose have to come off the row. Losing
    the catalog meant unqualified table names resolved against the workspace default
    instead of the worksheet's selection."""
    import uuid as _uuid

    from conftest import seed_workspace

    from api.models.query import Query

    captured: dict = {}

    async def _fake_dispatch(db, query, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("api.services.query.dispatch_query", _fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=_uuid.uuid4(), backend_kind="object_store")
        agent = Agent(
            name="e",
            status="healthy",
            provider="null",
            lifecycle="running",
            pool_key="object_store",
            instance_id="dh-agent-bind",
        )
        db.add(agent)
        db.add(
            Query(
                workspace_id=ws.id,
                sql="SELECT 1",
                status="queued",
                origin="elastic",
                timeout_s=42.0,
                active_catalog="sales",
                active_schema="marts",
            )
        )
        await db.commit()

        assert await service.bind_queued_work(db, agent) == 1

    assert captured["active_catalog"] == "sales"
    assert captured["active_schema"] == "marts"
    assert captured["timeout_s"] == 42.0


async def test_bind_queued_work_omits_an_unrecorded_timeout(
    session_factory, elastic_on, null_backend, monkeypatch
):
    """Rows written before the timeout was recorded must keep the dispatch default rather
    than being handed None."""
    import uuid as _uuid

    from conftest import seed_workspace

    from api.models.query import Query

    captured: dict = {}

    async def _fake_dispatch(db, query, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("api.services.query.dispatch_query", _fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=_uuid.uuid4(), backend_kind="object_store")
        agent = Agent(
            name="e",
            status="healthy",
            provider="null",
            lifecycle="running",
            pool_key="object_store",
            instance_id="dh-agent-bind2",
        )
        db.add(agent)
        db.add(Query(workspace_id=ws.id, sql="SELECT 1", status="queued", origin="elastic"))
        await db.commit()

        assert await service.bind_queued_work(db, agent) == 1

    assert "timeout_s" not in captured
    assert captured["active_catalog"] is None


async def test_concurrent_binds_dispatch_a_queued_query_once(
    session_factory, elastic_on, monkeypatch
):
    """Two agents registering into the same pool must not both run the same query.

    bind_queued_work selects `agent_id IS NULL` rows and only commits after the
    whole loop, so two concurrent callers see the same parked work and both
    dispatch it. Dispatch is the irreversible half: a parked
    `INSERT INTO ... SELECT` executes twice and duplicates Iceberg data, while
    only the last write to `agent_id` is recorded.

    Reachable at the default cap of one agent per pool. `ensure_agent` takes a
    per-pool advisory lock before its check-then-provision, but
    `restart_elastic_agent` performs no cap check at all, and bind_queued_work
    re-runs on every socket registration — so a reconnect during a restart is
    enough.
    """
    import asyncio

    from api.models.query import Query
    from api.services.compute import service

    dispatched: list = []
    gate = asyncio.Event()

    async def fake_dispatch(db, query, **kwargs):
        # Hold both callers inside the loop, after they have selected the row and
        # before either commits — the window the missing lock leaves open.
        dispatched.append(query.id)
        await gate.wait()

    monkeypatch.setattr("api.services.query.dispatch_query", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        first = await _seed_running_elastic_agent(db)
        second = Agent(
            name="e2",
            status="healthy",
            capabilities={"duckdb_version": "1.5.5", "extensions": ["httpfs"]},
            provider="null",
            lifecycle="running",
            pool_key="object_store",
            instance_id="dh-bind-2",
            provisioned_at=first.provisioned_at,
        )
        db.add(second)
        db.add(
            Query(
                workspace_id=ws.id,
                agent_id=None,
                sql="INSERT INTO t SELECT * FROM s",
                status="queued",
                origin="elastic",
            )
        )
        await db.commit()
        first_id, second_id = first.id, second.id

    async with session_factory() as db_a, session_factory() as db_b:
        agent_a = await db_a.get(Agent, first_id)
        agent_b = await db_b.get(Agent, second_id)
        task_a = asyncio.create_task(service.bind_queued_work(db_a, agent_a))
        task_b = asyncio.create_task(service.bind_queued_work(db_b, agent_b))
        # Let both reach the gate (or finish, once the claim is atomic).
        for _ in range(20):
            await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(task_a, task_b)

    assert len(dispatched) == 1, f"the same queued query was dispatched {len(dispatched)} times"


async def test_failed_dispatch_releases_the_claim(session_factory, elastic_on, monkeypatch):
    """An agent that could not run the query must not stay recorded against it.

    agent_id is the audit trail and backs the History agent filter, so leaving it
    set attributes a run to an agent that never executed it — permanently, since
    nothing revisits a failed row.
    """
    from api.models.query import Query
    from api.services.compute import service

    async def failing_dispatch(db, query, **kwargs):
        raise RuntimeError("agent went away")

    monkeypatch.setattr("api.services.query.dispatch_query", failing_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db)
        db.add(
            Query(
                workspace_id=ws.id,
                agent_id=None,
                sql="SELECT 1",
                status="queued",
                origin="elastic",
            )
        )
        await db.commit()
        assert await service.bind_queued_work(db, agent) == 0

    async with session_factory() as db:
        query = (await db.execute(sa.select(Query))).scalars().one()
        assert query.status == "failed"
        assert query.agent_id is None, "a run this agent never executed is attributed to it"


async def test_restart_does_not_reuse_the_previous_instance_name(
    session_factory, elastic_on, null_backend
):
    """A restart must not collide with the instance it is replacing.

    The instance name was derived from the agent id alone, so a restart targeted
    the same name as the instance just terminated. Deletion is not instant on a
    cloud backend, so restarting soon after a terminate hit a group still in
    Deleting state: provisioning raised, the row was marked failed, and the route
    returned 502 provision_failed for what is a transient name collision.
    """
    from api.services.compute import service

    async with session_factory() as db:
        agent = await service.provision_elastic_agent(
            db, name="restarter", cpu=1.0, memory_gb=1.0, idle_timeout_s=None
        )
        first_instance = agent.instance_id
        await service.terminate_agent(db, agent, reason="test")
        # The backend has accepted the delete but the instance may still exist.
        restarted = await service.restart_elastic_agent(db, agent)

    assert restarted is not None
    assert restarted.instance_id != first_instance, (
        "restart reused the name of the instance it just terminated"
    )


async def test_provision_persists_and_forwards_max_timeout_s(
    session_factory, elastic_on, null_backend, monkeypatch
):
    """A requested query-timeout ceiling has to reach the backend's provision call
    (so the instance actually gets MAX_TIMEOUT_S) and persist on the row (so a
    restart can reuse it) -- not just be accepted and dropped."""
    from api.services.compute import service

    captured = []
    original_provision = null_backend.provision

    async def spy(req):
        captured.append(req)
        return await original_provision(req)

    monkeypatch.setattr(null_backend, "provision", spy)

    async with session_factory() as db:
        agent = await service.provision_elastic_agent(
            db, name="long-job", cpu=1.0, memory_gb=1.0, idle_timeout_s=None, max_timeout_s=14400.0
        )

    assert agent.requested_max_timeout_s == 14400.0
    assert captured[-1].max_timeout_s == 14400.0


async def test_restart_reuses_the_requested_max_timeout_s(
    session_factory, elastic_on, null_backend, monkeypatch
):
    """The size (cpu/memory) already survives a restart; the timeout ceiling has to
    follow the same contract, or a restarted agent quietly reverts to the 600s
    default for whatever job it was sized for in the first place."""
    from api.services.compute import service

    captured = []
    original_provision = null_backend.provision

    async def spy(req):
        captured.append(req)
        return await original_provision(req)

    monkeypatch.setattr(null_backend, "provision", spy)

    async with session_factory() as db:
        agent = await service.provision_elastic_agent(
            db, name="long-job", cpu=1.0, memory_gb=1.0, idle_timeout_s=None, max_timeout_s=14400.0
        )
        await service.terminate_agent(db, agent, reason="test")
        restarted = await service.restart_elastic_agent(db, agent)

    assert restarted is not None
    assert restarted.requested_max_timeout_s == 14400.0
    assert captured[-1].max_timeout_s == 14400.0


# ── Pending SQL sessions ──────────────────────────────────────────────────────


async def _seed_pending_session(db, ws, *, requested_agent_id=None):
    from api.models.sql_session import SqlSession

    session = SqlSession(
        workspace_id=ws.id,
        agent_id=None,
        requested_agent_id=requested_agent_id,
        status="pending",
        active_catalog="test_ws",
    )
    db.add(session)
    await db.flush()
    return session


async def test_bind_pending_sessions_opens_a_pool_session(session_factory, elastic_on, monkeypatch):
    """An agent registering for the pool opens a session parked waiting for it."""
    from api.models.sql_session import SqlSession
    from api.services.compute import service

    captured: dict = {}

    async def fake_dispatch(db, session, catalogs):
        captured["session_id"] = session.id
        captured["agent_id"] = session.agent_id
        captured["catalogs"] = [c.slug for c in catalogs]
        return True

    monkeypatch.setattr("api.services.sql_sessions.service.dispatch_open_session", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db)
        session = await _seed_pending_session(db, ws)
        await db.commit()
        session_id, agent_id = session.id, agent.id

        assert await service.bind_pending_sessions(db, agent) == 1

    assert captured["session_id"] == session_id
    assert captured["agent_id"] == agent_id
    # The open frame carries the workspace's catalogs, not an empty list.
    assert captured["catalogs"] == ["test_ws"]

    async with session_factory() as db:
        row = await db.get(SqlSession, session_id)
        assert row.status == "opening"
        assert row.agent_id == agent_id
        # Anchors the reaper's opening deadline; without it the session is born
        # already past that deadline after a slow cold start.
        assert row.opening_at is not None


async def test_bind_pending_sessions_skips_a_pool_key_mismatch(
    session_factory, elastic_on, monkeypatch
):
    """A session for object_store work is not opened by an agent for another shape."""
    from api.models.sql_session import SqlSession
    from api.services.compute import service

    async def fake_dispatch(db, session, catalogs):
        raise AssertionError("dispatched to an agent for a different pool")

    monkeypatch.setattr("api.services.sql_sessions.service.dispatch_open_session", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4(), backend_kind="object_store")
        agent = await _seed_running_elastic_agent(db, pool_key="local_fs")
        session = await _seed_pending_session(db, ws)
        await db.commit()
        session_id = session.id

        assert await service.bind_pending_sessions(db, agent) == 0

    async with session_factory() as db:
        assert (await db.get(SqlSession, session_id)).status == "pending"


async def test_bind_pending_sessions_opens_a_targeted_session(
    session_factory, elastic_on, monkeypatch
):
    """A session naming an agent is opened by it even with no pool key at all.

    An admin-created elastic agent is deliberately pool-less, so the pool binder's
    `pool_key is None` early return would skip it — but someone can still name it
    explicitly and have it restarted for them.
    """
    from api.models.sql_session import SqlSession
    from api.services.compute import service

    async def fake_dispatch(db, session, catalogs):
        return True

    monkeypatch.setattr("api.services.sql_sessions.service.dispatch_open_session", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db, pool_key=None)
        session = await _seed_pending_session(db, ws, requested_agent_id=agent.id)
        await db.commit()
        session_id = session.id

        assert await service.bind_pending_sessions(db, agent) == 1

    async with session_factory() as db:
        assert (await db.get(SqlSession, session_id)).status == "opening"


async def test_bind_pending_sessions_fails_an_incompatible_targeted_session(
    session_factory, elastic_on, monkeypatch
):
    """Capabilities are checked at bind, where the restarted agent has reported them."""
    from api.models.agent import Agent
    from api.models.sql_session import SqlSession
    from api.services.compute import service

    async def fake_dispatch(db, session, catalogs):
        raise AssertionError("opened a session on an agent that cannot serve it")

    monkeypatch.setattr("api.services.sql_sessions.service.dispatch_open_session", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4(), backend_kind="object_store")
        agent = Agent(
            name="no-httpfs",
            status="healthy",
            capabilities={"duckdb_version": "1.5.5", "extensions": []},
            provider="null",
            lifecycle="running",
            instance_id="dh-bind-incompat",
        )
        db.add(agent)
        await db.flush()
        session = await _seed_pending_session(db, ws, requested_agent_id=agent.id)
        await db.commit()
        session_id = session.id

        assert await service.bind_pending_sessions(db, agent) == 0

    async with session_factory() as db:
        row = await db.get(SqlSession, session_id)
        assert row.status == "failed"
        assert row.error == "agent_incompatible"


async def test_concurrent_binds_open_a_pending_session_once(
    session_factory, elastic_on, monkeypatch
):
    """Two agents registering into the same pool must not both open one session.

    The same race bind_queued_work guards: the claim is the UPDATE's WHERE clause,
    not the SELECT above it, so a reconnect during a restart cannot double-open.
    """
    import asyncio

    from api.models.agent import Agent
    from api.services.compute import service

    opened: list = []
    gate = asyncio.Event()

    async def fake_dispatch(db, session, catalogs):
        opened.append(session.id)
        await gate.wait()
        return True

    monkeypatch.setattr("api.services.sql_sessions.service.dispatch_open_session", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        first = await _seed_running_elastic_agent(db)
        second = Agent(
            name="e2",
            status="healthy",
            capabilities={"duckdb_version": "1.5.5", "extensions": ["httpfs"]},
            provider="null",
            lifecycle="running",
            pool_key="object_store",
            instance_id="dh-bind-sess-2",
            provisioned_at=first.provisioned_at,
        )
        db.add(second)
        await _seed_pending_session(db, ws)
        await db.commit()
        first_id, second_id = first.id, second.id

    async with session_factory() as db_a, session_factory() as db_b:
        agent_a = await db_a.get(Agent, first_id)
        agent_b = await db_b.get(Agent, second_id)
        task_a = asyncio.create_task(service.bind_pending_sessions(db_a, agent_a))
        task_b = asyncio.create_task(service.bind_pending_sessions(db_b, agent_b))
        for _ in range(20):
            await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(task_a, task_b)

    assert len(opened) == 1, f"the same pending session was opened {len(opened)} times"


async def test_failed_open_dispatch_releases_the_session_claim(
    session_factory, elastic_on, monkeypatch
):
    """An agent that could not open the session must not stay recorded against it."""
    from api.models.sql_session import SqlSession
    from api.services.compute import service

    async def failing_dispatch(db, session, catalogs):
        return False

    monkeypatch.setattr("api.services.sql_sessions.service.dispatch_open_session", failing_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db)
        session = await _seed_pending_session(db, ws)
        await db.commit()
        session_id = session.id

        assert await service.bind_pending_sessions(db, agent) == 0

    async with session_factory() as db:
        row = await db.get(SqlSession, session_id)
        assert row.status == "failed"
        assert row.agent_id is None, "a session this agent never held is attributed to it"


# ── Targeted interactive runs ─────────────────────────────────────────────────


async def test_bind_targeted_work_dispatches_a_parked_run(session_factory, elastic_on, monkeypatch):
    """A run submitted against a terminated agent runs once that agent restarts."""
    from api.models.query import Query
    from api.services.compute import service

    captured: dict = {}

    async def fake_dispatch(db, query, **kwargs):
        captured.update(kwargs)
        captured["query_id"] = query.id

    monkeypatch.setattr("api.services.query.dispatch_query", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        # Pool-less on purpose: a targeted run does not depend on a pool key.
        agent = await _seed_running_elastic_agent(db, pool_key=None)
        db.add(
            Query(
                workspace_id=ws.id,
                agent_id=None,
                requested_agent_id=agent.id,
                sql="SELECT 1",
                status="queued",
                timeout_s=42.0,
                active_catalog="test_ws",
                active_schema="marts",
            )
        )
        await db.commit()

        assert await service.bind_targeted_work(db, agent) == 1

    # Replays what the requester actually asked for.
    assert captured["timeout_s"] == 42.0
    assert captured["active_catalog"] == "test_ws"
    assert captured["active_schema"] == "marts"

    async with session_factory() as db:
        query = (await db.execute(sa.select(Query))).scalars().one()
        assert query.agent_id == agent.id


@pytest.mark.parametrize("targeted", [False, True])
async def test_a_parked_run_with_a_schema_fails_cleanly_on_an_agent_too_old_for_it(
    session_factory, elastic_on, monkeypatch, targeted
):
    """A parked run skips the router's agent check (a stopped agent reports no
    capabilities), so an agent without `use_schema` only refuses it on replay: the
    run fails with that reason and is not attributed to the agent."""
    from api.models.query import Query
    from api.services import runtimes
    from api.services.compute import service

    async def dispatch(db, query, **kwargs):
        agent = await db.get(Agent, query.agent_id)
        runtimes.assert_dispatchable(agent, [], use_schema=kwargs["active_schema"] is not None)

    monkeypatch.setattr("api.services.query.dispatch_query", dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db, pool_key=None if targeted else "object_store")
        db.add(
            Query(
                workspace_id=ws.id,
                agent_id=None,
                requested_agent_id=agent.id if targeted else None,
                sql="SELECT 1",
                status="queued",
                origin=None if targeted else "elastic",
                active_catalog="test_ws",
                active_schema="marts",
            )
        )
        await db.commit()
        bind = service.bind_targeted_work if targeted else service.bind_queued_work
        assert await bind(db, agent) == 0

    async with session_factory() as db:
        query = (await db.execute(sa.select(Query))).scalars().one()
        assert query.status == "failed"
        assert "too old to resolve table names in a chosen schema" in query.error
        assert query.agent_id is None


async def test_bind_targeted_work_ignores_runs_for_another_agent(
    session_factory, elastic_on, monkeypatch
):
    from api.models.query import Query
    from api.services.compute import service

    async def fake_dispatch(db, query, **kwargs):
        raise AssertionError("dispatched a run targeted at a different agent")

    monkeypatch.setattr("api.services.query.dispatch_query", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db)
        db.add(
            Query(
                workspace_id=ws.id,
                agent_id=None,
                requested_agent_id=uuid.uuid4(),
                sql="SELECT 1",
                status="queued",
            )
        )
        await db.commit()
        assert await service.bind_targeted_work(db, agent) == 0


async def test_failed_targeted_dispatch_releases_the_claim(
    session_factory, elastic_on, monkeypatch
):
    from api.models.query import Query
    from api.services.compute import service

    async def failing_dispatch(db, query, **kwargs):
        raise RuntimeError("agent went away")

    monkeypatch.setattr("api.services.query.dispatch_query", failing_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db)
        db.add(
            Query(
                workspace_id=ws.id,
                agent_id=None,
                requested_agent_id=agent.id,
                sql="SELECT 1",
                status="queued",
            )
        )
        await db.commit()
        assert await service.bind_targeted_work(db, agent) == 0

    async with session_factory() as db:
        query = (await db.execute(sa.select(Query))).scalars().one()
        assert query.status == "failed"
        assert query.agent_id is None


async def test_bind_pending_sessions_fails_a_session_on_an_unsupported_runtime(
    session_factory, elastic_on, monkeypatch
):
    """The binder runs once the agent has reported (the first AGENT_STATUS), so it
    knows the agent's runtime: a session is not opened on one that isn't trusted
    with work, and fails naming why rather than stranding in `pending`."""
    from api.models.agent import Agent
    from api.models.sql_session import SqlSession
    from api.services.compute import service

    opened: list = []

    async def fake_dispatch(db, session, catalogs):
        opened.append(session.id)
        return True

    monkeypatch.setattr("api.services.sql_sessions.service.dispatch_open_session", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = Agent(
            name="wrong-runtime",
            status="healthy",
            capabilities={
                "duckdb_version": "9.9.0",
                "engine_version": "v9.9.0",
                "runtime_id": "9.9",
                "extensions": ["httpfs", "iceberg"],
            },
            provider="null",
            lifecycle="running",
            instance_id="dh-bind-wrong-runtime",
            requested_runtime_id="1.5",
        )
        db.add(agent)
        await db.flush()
        session = await _seed_pending_session(db, ws, requested_agent_id=agent.id)
        await db.commit()
        session_id = session.id

        assert await service.bind_pending_sessions(db, agent) == 0

    assert opened == []
    async with session_factory() as db:
        row = await db.get(SqlSession, session_id)
        assert row.status == "failed"
        assert row.error == "runtime_unsupported"


# ── Work parked on the workspace default ──────────────────────────────────────


async def test_the_pool_binder_leaves_a_run_parked_on_a_named_agent_alone(
    session_factory, elastic_on, monkeypatch
):
    """A describe run parked on the workspace default carries origin "describe", which
    the pool binder also takes. It must wait for the agent it named, not go to whichever
    pool agent registers first."""
    from api.models.query import Query

    async def fake_dispatch(db, query, **kwargs):
        raise AssertionError("dispatched a run that named another agent")

    monkeypatch.setattr("api.services.query.dispatch_query", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db)
        db.add(
            Query(
                workspace_id=ws.id,
                agent_id=None,
                requested_agent_id=uuid.uuid4(),
                sql="DESCRIBE SELECT 1",
                status="queued",
                origin="describe",
            )
        )
        await db.commit()
        assert await service.bind_queued_work(db, agent) == 0


async def test_a_targeted_run_the_restarted_agent_refuses_fails_with_the_reason(
    session_factory, elastic_on, monkeypatch
):
    """A restarted agent advertises nothing until it registers, so an incompatibility
    only shows now. The requester is waiting on exactly that answer."""
    from api.models.query import Query
    from api.services.runtimes import AgentNotDispatchable

    async def refusing_dispatch(db, query, **kwargs):
        raise AgentNotDispatchable("agent_incompatible", "Agent 'e' is missing 'httpfs'.")

    monkeypatch.setattr("api.services.query.dispatch_query", refusing_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db)
        db.add(
            Query(
                workspace_id=ws.id,
                agent_id=None,
                requested_agent_id=agent.id,
                sql="SELECT 1",
                status="queued",
            )
        )
        await db.commit()
        assert await service.bind_targeted_work(db, agent) == 0

    async with session_factory() as db:
        query = (await db.execute(sa.select(Query))).scalars().one()
        assert query.status == "failed"
        assert query.error == "Agent 'e' is missing 'httpfs'."
        assert query.agent_id is None


async def test_bind_scheduled_work_finds_a_run_parked_on_the_workspace_default(
    session_factory, elastic_on, monkeypatch
):
    """A schedule and saved query that name no agent run on the workspace default, so
    that is who its parked run waits for."""
    from api.models.query import Query, SavedQuery, Schedule
    from api.models.user import User
    from api.services.auth import hash_password

    dispatched: list = []

    async def fake_dispatch(db, query, **kwargs):
        dispatched.append(query.id)

    monkeypatch.setattr("api.services.query.dispatch_query", fake_dispatch)

    async with session_factory() as db:
        user = User(email="s@x.local", password_hash=hash_password("pw"), name="S", role="user")
        db.add(user)
        await db.flush()
        ws, _ = await seed_workspace(db, user_id=user.id)
        agent = await _seed_running_elastic_agent(db, pool_key=None)
        ws.default_agent_id = agent.id
        saved = SavedQuery(
            workspace_id=ws.id,
            name="nightly",
            sql="SELECT 1",
            created_by=user.id,
            updated_by=user.id,
        )
        db.add(saved)
        await db.flush()
        schedule = Schedule(
            workspace_id=ws.id, saved_query_id=saved.id, cron="0 * * * *", created_by=user.id
        )
        db.add(schedule)
        await db.flush()
        db.add(
            Query(
                workspace_id=ws.id,
                agent_id=None,
                sql="SELECT 1",
                status="queued",
                origin="scheduled",
                schedule_id=schedule.id,
            )
        )
        await db.commit()
        assert await service.bind_scheduled_work(db, agent) == 1

    assert len(dispatched) == 1


async def test_deleting_the_default_agent_clears_the_workspace_default(db_session, elastic_on):
    ws, _ = await seed_workspace(db_session, user_id=uuid.uuid4())
    agent = await _seed_running_elastic_agent(db_session)
    ws.default_agent_id = agent.id
    await db_session.commit()

    await service.delete_agent(db_session, agent)

    await db_session.refresh(ws)
    assert ws.default_agent_id is None


# ── Backpressure on parked work ───────────────────────────────────────────────


async def _park(db, ws, *, origin="elastic", n=1, requested_agent_id=None, started_at=None):
    from api.models.query import Query

    rows = [
        Query(
            workspace_id=ws.id,
            agent_id=None,
            requested_agent_id=requested_agent_id,
            sql=f"SELECT {i}",
            status="queued",
            origin=origin,
            **({} if started_at is None else {"started_at": started_at(i)}),
        )
        for i in range(n)
    ]
    db.add_all(rows)
    await db.commit()
    return rows


async def test_parking_is_allowed_below_both_caps(db_session, monkeypatch):
    monkeypatch.setattr(settings, "compute_queue_max_per_workspace", 3)
    monkeypatch.setattr(settings, "compute_queue_max_total", 10)
    ws, _ = await seed_workspace(db_session, user_id=uuid.uuid4())
    await _park(db_session, ws, n=2)

    await service.assert_parked_capacity(db_session, ws.id)  # does not raise


async def test_a_workspace_at_its_cap_is_refused(db_session, monkeypatch):
    from api.services.query import ComputeQueueFull

    monkeypatch.setattr(settings, "compute_queue_max_per_workspace", 3)
    monkeypatch.setattr(settings, "compute_queue_max_total", 0)
    ws, _ = await seed_workspace(db_session, user_id=uuid.uuid4())
    await _park(db_session, ws, n=3)

    with pytest.raises(ComputeQueueFull) as exc:
        await service.assert_parked_capacity(db_session, ws.id)
    assert exc.value.scope == "workspace"


async def test_the_deployment_cap_applies_across_workspaces(db_session, monkeypatch):
    from api.services.query import ComputeQueueFull

    monkeypatch.setattr(settings, "compute_queue_max_per_workspace", 0)
    monkeypatch.setattr(settings, "compute_queue_max_total", 4)
    busy, _ = await seed_workspace(db_session, user_id=uuid.uuid4(), slug="busy")
    quiet, _ = await seed_workspace(db_session, user_id=uuid.uuid4(), slug="quiet")
    await _park(db_session, busy, n=4)

    with pytest.raises(ComputeQueueFull) as exc:
        await service.assert_parked_capacity(db_session, quiet.id)
    assert exc.value.scope == "global"


async def test_another_workspaces_runs_do_not_fill_this_ones_cap(db_session, monkeypatch):
    monkeypatch.setattr(settings, "compute_queue_max_per_workspace", 2)
    monkeypatch.setattr(settings, "compute_queue_max_total", 0)
    busy, _ = await seed_workspace(db_session, user_id=uuid.uuid4(), slug="busy")
    quiet, _ = await seed_workspace(db_session, user_id=uuid.uuid4(), slug="quiet")
    await _park(db_session, busy, n=5)

    await service.assert_parked_capacity(db_session, quiet.id)  # does not raise


async def test_zero_means_unlimited(db_session, monkeypatch):
    monkeypatch.setattr(settings, "compute_queue_max_per_workspace", 0)
    monkeypatch.setattr(settings, "compute_queue_max_total", 0)
    ws, _ = await seed_workspace(db_session, user_id=uuid.uuid4())
    await _park(db_session, ws, n=50)

    await service.assert_parked_capacity(db_session, ws.id)  # does not raise


async def test_scheduled_runs_neither_count_nor_are_refused(db_session, monkeypatch):
    """The schedules bound them, and a burst of them must not shut interactive users
    out of the queue."""
    monkeypatch.setattr(settings, "compute_queue_max_per_workspace", 2)
    monkeypatch.setattr(settings, "compute_queue_max_total", 2)
    ws, _ = await seed_workspace(db_session, user_id=uuid.uuid4())
    await _park(db_session, ws, origin="scheduled", n=10)

    await service.assert_parked_capacity(db_session, ws.id)  # does not raise


async def test_runs_with_an_agent_or_already_finished_do_not_count(db_session, monkeypatch):
    from api.models.query import Query

    monkeypatch.setattr(settings, "compute_queue_max_per_workspace", 1)
    monkeypatch.setattr(settings, "compute_queue_max_total", 0)
    ws, _ = await seed_workspace(db_session, user_id=uuid.uuid4())
    db_session.add_all(
        [
            Query(workspace_id=ws.id, agent_id=uuid.uuid4(), sql="SELECT 1", status="queued"),
            Query(workspace_id=ws.id, agent_id=None, sql="SELECT 2", status="done"),
            Query(workspace_id=ws.id, agent_id=None, sql="SELECT 3", status="failed"),
        ]
    )
    await db_session.commit()

    await service.assert_parked_capacity(db_session, ws.id)  # does not raise


async def test_a_default_compute_run_parked_for_one_agent_counts_as_waiting(
    db_session, monkeypatch
):
    from api.services.query import ComputeQueueFull

    monkeypatch.setattr(settings, "compute_queue_max_per_workspace", 1)
    monkeypatch.setattr(settings, "compute_queue_max_total", 0)
    ws, _ = await seed_workspace(db_session, user_id=uuid.uuid4())
    await _park(db_session, ws, origin=None, requested_agent_id=uuid.uuid4())

    with pytest.raises(ComputeQueueFull):
        await service.assert_parked_capacity(db_session, ws.id)


# ── Binding order ─────────────────────────────────────────────────────────────


def _minutes_ago(minutes: int):
    from datetime import UTC, datetime, timedelta

    return datetime.now(tz=UTC) - timedelta(minutes=minutes)


async def test_parked_runs_are_bound_oldest_first(session_factory, elastic_on, monkeypatch):
    """First come, first served: a burst parked during a cold start is dispatched in
    the order it arrived."""
    order: list[str] = []

    async def fake_dispatch(db, query, **kwargs):
        order.append(query.sql)

    monkeypatch.setattr("api.services.query.dispatch_query", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db)
        # Inserted newest first, so insertion order is the opposite of arrival order.
        await _park(db, ws, n=4, started_at=lambda i: _minutes_ago(i))
        assert await service.bind_queued_work(db, agent) == 4

    # SELECT 3 was parked 3 minutes ago, SELECT 0 just now.
    assert order == ["SELECT 3", "SELECT 2", "SELECT 1", "SELECT 0"]


async def test_binding_pages_through_a_backlog_larger_than_one_batch(
    session_factory, elastic_on, monkeypatch
):
    monkeypatch.setattr(settings, "compute_bind_batch_size", 2)
    order: list[str] = []

    async def fake_dispatch(db, query, **kwargs):
        order.append(query.sql)

    monkeypatch.setattr("api.services.query.dispatch_query", fake_dispatch)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db)
        await _park(db, ws, n=7, started_at=lambda i: _minutes_ago(100 - i))
        assert await service.bind_queued_work(db, agent) == 7

    assert order == [f"SELECT {i}" for i in range(7)]


async def test_a_page_of_runs_for_another_pool_does_not_stall_binding(
    session_factory, elastic_on, monkeypatch
):
    """The oldest runs belong to a pool this agent does not serve. They stay parked,
    so paging by offset would read them again forever; paging by key moves past."""
    monkeypatch.setattr(settings, "compute_bind_batch_size", 2)
    dispatched: list[str] = []

    async def fake_dispatch(db, query, **kwargs):
        dispatched.append(query.sql)

    monkeypatch.setattr("api.services.query.dispatch_query", fake_dispatch)

    async with session_factory() as db:
        other, _ = await seed_workspace(
            db, user_id=uuid.uuid4(), slug="other-pool", backend_kind="s3"
        )
        mine, _ = await seed_workspace(db, user_id=uuid.uuid4(), slug="my-pool")
        agent = await _seed_running_elastic_agent(db)  # pool_key "object_store"
        await _park(db, other, n=5, started_at=lambda i: _minutes_ago(500 - i))
        await _park(db, mine, n=3, started_at=lambda i: _minutes_ago(10 - i))
        assert await service.bind_queued_work(db, agent) == 3

    assert dispatched == ["SELECT 0", "SELECT 1", "SELECT 2"]


async def test_callers_restarting_a_stopped_agent_together_start_it_once(
    session_factory, elastic_on, null_backend
):
    """A default compute is shared, so the first requests after it idles out arrive
    together, each having loaded the agent while it was still stopped. Only one may
    provision it; the rest join that start. Eight such callers used to leave eight
    containers behind for one agent."""
    from api.services.compute import service

    async with session_factory() as db:
        agent = await service.provision_elastic_agent(
            db, name="shared", cpu=1.0, memory_gb=1.0, idle_timeout_s=None
        )
        await service.terminate_agent(db, agent, reason="idle")
        agent_id = agent.id
    null_backend._instances.clear()

    # Every caller loads the agent before any of them has restarted it.
    sessions = [session_factory() for _ in range(4)]
    dbs = [await s.__aenter__() for s in sessions]
    try:
        loaded = [await db.get(Agent, agent_id) for db in dbs]
        assert {a.lifecycle for a in loaded} == {"terminated"}

        # Each caller has already parked a run in its own session, as a query does.
        parked = []
        for db in dbs:
            run = Query(workspace_id=uuid.uuid4(), sql="SELECT 1", status="queued")
            db.add(run)
            await db.commit()
            parked.append(run)

        results = [await service.restart_elastic_agent(db, a) for db, a in zip(dbs, loaded)]

        # Losing the claim must leave the caller's objects usable: reading an attribute
        # of an expired one lazy-loads, which fails in async code and became a 500.
        for run in parked:
            assert run.id is not None
            assert run.status == "queued"
    finally:
        for s in sessions:
            await s.__aexit__(None, None, None)

    assert all(r is not None for r in results), "a caller that joined the start was told it failed"
    assert {r.lifecycle for r in results} == {"provisioning"}
    assert len(null_backend._instances) == 1, "more than one instance was provisioned"
    assert len({r.instance_id for r in results}) == 1


async def test_a_restart_that_lost_the_claim_to_a_failed_start_reports_nothing_started(
    session_factory, elastic_on, null_backend
):
    """If whoever won the claim has since failed too, the loser must not claim success."""
    from api.services.compute import service

    async with session_factory() as db:
        agent = await service.provision_elastic_agent(
            db, name="flaky", cpu=1.0, memory_gb=1.0, idle_timeout_s=None
        )
        await service.terminate_agent(db, agent, reason="idle")
        agent_id = agent.id

    async with session_factory() as stale, session_factory() as other:
        stale_copy = await stale.get(Agent, agent_id)
        winner = await other.get(Agent, agent_id)
        winner.lifecycle = "failed"  # the other caller's start failed after claiming
        await other.commit()
        # The stale copy still says terminated; the claim now matches the failed row, so
        # this is simply a normal restart of a failed agent, not a lost race.
        restarted = await service.restart_elastic_agent(stale, stale_copy)
    assert restarted is not None and restarted.lifecycle == "provisioning"


@pytest.mark.parametrize("requested", ["queued", "targeted", "session"])
@pytest.mark.parametrize("lost", ["workspace", "agent", "delegator"])
async def test_parked_work_is_refused_if_access_went_while_it_waited(
    session_factory, elastic_on, monkeypatch, requested, lost
):
    """It was allowed when it was submitted, minutes ago; the person may have left the
    workspace, or lost the agent, since."""
    from api.models.sql_session import SqlSession
    from api.models.user import User
    from api.models.workspace import WorkspaceMember

    if requested == "session" and lost == "delegator":
        pytest.skip("a session is opened by a person")

    async def never(*args, **kwargs):
        raise AssertionError("dispatched")

    monkeypatch.setattr("api.services.query.dispatch_query", never)
    monkeypatch.setattr("api.services.sql_sessions.service.dispatch_open_session", never)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _seed_running_elastic_agent(db)
        people = [
            User(email=f"{n}@parked.local", password_hash="x", name=n, role="user")
            for n in ("asker", "delegator")
        ]
        db.add_all(people)
        await db.flush()
        asker, delegator = people
        if lost != "workspace":
            db.add(WorkspaceMember(workspace_id=ws.id, user_id=asker.id, role="writer"))
        if lost == "agent":
            agent.access_mode = "restricted"

        target = agent.id if requested == "targeted" else None
        if requested == "session":
            work = await _seed_pending_session(db, ws)
            work.user_id = asker.id
        else:
            work = Query(
                workspace_id=ws.id,
                user_id=asker.id,
                on_behalf_of_id=delegator.id if lost == "delegator" else None,
                requested_agent_id=target,
                sql="SELECT 1",
                status="queued",
                origin="elastic",
            )
            db.add(work)
        await db.commit()
        work_id = work.id

        bind = {
            "queued": service.bind_queued_work,
            "targeted": service.bind_targeted_work,
            "session": service.bind_pending_sessions,
        }[requested]
        assert await bind(db, agent) == 0

    async with session_factory() as db:
        row = await db.get(SqlSession if requested == "session" else Query, work_id)
        assert (row.status, row.agent_id) == ("failed", None)
        if requested != "session":
            expected = "access to the agent" if lost == "agent" else "in the workspace"
            assert expected in row.error
