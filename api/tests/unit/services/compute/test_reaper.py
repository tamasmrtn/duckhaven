import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from conftest import seed_workspace

from api.config import settings
from api.models.agent import Agent
from api.models.query import Query
from api.models.sql_session import SqlSession
from api.services.compute import reaper

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _elastic_provider(monkeypatch):
    # The reaper reconciles against the configured provider's backend.
    monkeypatch.setattr(settings, "elastic_provider", "null")


def _ago(seconds: float) -> datetime:
    return datetime.now(tz=UTC) - timedelta(seconds=seconds)


async def _add_running_agent(db, *, instance_id, last_active_s, provisioned_s):
    agent = Agent(
        name="e",
        status="healthy",
        provider="null",
        lifecycle="running",
        pool_key="object_store",
        instance_id=instance_id,
        last_active_at=_ago(last_active_s),
        provisioned_at=_ago(provisioned_s),
    )
    db.add(agent)
    await db.flush()
    return agent


async def _lifecycle(session_factory, agent_id) -> str:
    async with session_factory() as db:
        return (await db.get(Agent, agent_id)).lifecycle


async def test_terminates_idle_agent(session_factory, null_backend, monkeypatch):
    monkeypatch.setattr(settings, "elastic_idle_timeout_s", 900.0)
    async with session_factory() as db:
        agent = await _add_running_agent(
            db, instance_id="dh-idle", last_active_s=1000, provisioned_s=1000
        )
        await db.commit()
        aid = agent.id
    null_backend._instances.add("dh-idle")

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["idle"] == 1
    assert await _lifecycle(session_factory, aid) == "terminated"
    assert "dh-idle" not in null_backend._instances


async def test_keeps_recently_active_agent(session_factory, null_backend, monkeypatch):
    monkeypatch.setattr(settings, "elastic_idle_timeout_s", 900.0)
    async with session_factory() as db:
        agent = await _add_running_agent(
            db, instance_id="dh-fresh", last_active_s=10, provisioned_s=1000
        )
        await db.commit()
        aid = agent.id
    null_backend._instances.add("dh-fresh")

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["idle"] == 0
    assert await _lifecycle(session_factory, aid) == "running"


async def test_idle_agent_with_in_flight_query_is_kept(session_factory, null_backend, monkeypatch):
    monkeypatch.setattr(settings, "elastic_idle_timeout_s", 900.0)
    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _add_running_agent(
            db, instance_id="dh-busy", last_active_s=1000, provisioned_s=1000
        )
        db.add(Query(workspace_id=ws.id, agent_id=agent.id, sql="SELECT 1", status="running"))
        await db.commit()
        aid = agent.id
    null_backend._instances.add("dh-busy")

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["idle"] == 0
    assert await _lifecycle(session_factory, aid) == "running"


async def test_idle_agent_with_open_session_is_kept(session_factory, null_backend, monkeypatch):
    monkeypatch.setattr(settings, "elastic_idle_timeout_s", 900.0)
    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _add_running_agent(
            db, instance_id="dh-sess", last_active_s=1000, provisioned_s=1000
        )
        db.add(SqlSession(workspace_id=ws.id, agent_id=agent.id, status="open"))
        await db.commit()
        aid = agent.id
    null_backend._instances.add("dh-sess")

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["idle"] == 0
    assert await _lifecycle(session_factory, aid) == "running"


async def test_max_lifetime_backstop_terminates_drained_agent(
    session_factory, null_backend, monkeypatch
):
    monkeypatch.setattr(settings, "elastic_idle_timeout_s", 900.0)
    monkeypatch.setattr(settings, "elastic_max_lifetime_s", 3600.0)
    async with session_factory() as db:
        # Recently active (not idle) but past max lifetime, no in-flight work.
        agent = await _add_running_agent(
            db, instance_id="dh-old", last_active_s=10, provisioned_s=5000
        )
        await db.commit()
        aid = agent.id
    null_backend._instances.add("dh-old")

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["max_lifetime"] == 1
    assert await _lifecycle(session_factory, aid) == "terminated"


async def test_fails_stuck_provisioning_agent(session_factory, null_backend, monkeypatch):
    monkeypatch.setattr(settings, "elastic_provisioning_deadline_s", 300.0)
    async with session_factory() as db:
        agent = Agent(
            name="e",
            status="unavailable",
            provider="null",
            lifecycle="provisioning",
            pool_key="object_store",
            instance_id="dh-stuck",
            provisioned_at=_ago(1000),
        )
        db.add(agent)
        await db.commit()
        aid = agent.id
    null_backend._instances.add("dh-stuck")

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["provisioning_timeout"] == 1
    assert await _lifecycle(session_factory, aid) == "failed"
    assert "dh-stuck" not in null_backend._instances


async def test_recent_provisioning_agent_is_kept(session_factory, null_backend, monkeypatch):
    monkeypatch.setattr(settings, "elastic_provisioning_deadline_s", 300.0)
    async with session_factory() as db:
        agent = Agent(
            name="e",
            status="unavailable",
            provider="null",
            lifecycle="provisioning",
            pool_key="object_store",
            instance_id="dh-new",
            provisioned_at=_ago(5),
        )
        db.add(agent)
        await db.commit()
        aid = agent.id
    null_backend._instances.add("dh-new")

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["provisioning_timeout"] == 0
    assert await _lifecycle(session_factory, aid) == "provisioning"


async def test_reconcile_terminates_orphan_instance(session_factory, null_backend):
    # An instance in the cloud with no backing row is a leak → terminate it.
    null_backend._instances.add("dh-orphan")

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["orphans_terminated"] == 1
    assert "dh-orphan" not in null_backend._instances


async def test_reconcile_fails_row_whose_instance_vanished(
    session_factory, null_backend, monkeypatch
):
    # A running row whose instance is gone from the cloud → fail the row.
    monkeypatch.setattr(settings, "elastic_idle_timeout_s", 900.0)
    async with session_factory() as db:
        agent = await _add_running_agent(
            db, instance_id="dh-vanished", last_active_s=10, provisioned_s=20
        )
        await db.commit()
        aid = agent.id
    # Deliberately do NOT add the instance to the backend.

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["dead_rows_failed"] == 1
    assert await _lifecycle(session_factory, aid) == "failed"


async def test_reconcile_fails_a_row_whose_instance_stopped_and_removes_it(
    session_factory, null_backend, monkeypatch
):
    # A killed agent container is still listed, but will never answer again. While
    # it counted as live its row stayed running and held its place in the pool.
    monkeypatch.setattr(settings, "elastic_idle_timeout_s", 900.0)
    async with session_factory() as db:
        agent = await _add_running_agent(
            db, instance_id="dh-killed", last_active_s=10, provisioned_s=20
        )
        await db.commit()
        aid = agent.id
    null_backend._instances.add("dh-killed")

    async def stopped() -> set[str]:
        return {"dh-killed"} & null_backend._instances

    monkeypatch.setattr(null_backend, "list_stopped", stopped)

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["dead_rows_failed"] == 1
    assert reaped["orphans_terminated"] == 0
    assert await _lifecycle(session_factory, aid) == "failed"

    # Its row retired, the stopped instance is removed like any retired row's.
    reaped = await reaper.run_cycle(session_factory)

    assert reaped["terminations_retried"] == 1
    assert "dh-killed" not in null_backend._instances


async def test_a_provisioning_row_whose_instance_stopped_is_failed_at_once(
    session_factory, null_backend, monkeypatch
):
    # The settling window is for an instance not created yet; one that has
    # stopped was created, ran and exited, and is not coming back.
    async with session_factory() as db:
        agent = Agent(
            name="crashed-on-start",
            status="unavailable",
            provider="null",
            lifecycle="provisioning",
            instance_id="dh-crashed-on-start",
            provisioned_at=datetime.now(tz=UTC),
        )
        db.add(agent)
        await db.commit()
        aid = agent.id
    null_backend._instances.add("dh-crashed-on-start")

    async def stopped() -> set[str]:
        return {"dh-crashed-on-start"}

    monkeypatch.setattr(null_backend, "list_stopped", stopped)

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["dead_rows_failed"] == 1
    assert await _lifecycle(session_factory, aid) == "failed"


async def _kill(null_backend, monkeypatch, instance_id: str) -> None:
    """``instance_id`` is still listed, and has stopped for good."""
    null_backend._instances.add(instance_id)

    async def stopped() -> set[str]:
        return {instance_id} & null_backend._instances

    monkeypatch.setattr(null_backend, "list_stopped", stopped)


async def test_a_dead_pool_agent_is_replaced_for_the_work_parked_behind_it(
    session_factory, elastic_on, null_backend, monkeypatch
):
    # The agent died, and a view parked its runs: it still counted against the
    # pool's cap, so the submit started nothing, and only a submit starts compute.
    monkeypatch.setattr(settings, "elastic_idle_timeout_s", 900.0)
    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        dead = await _add_running_agent(
            db, instance_id="dh-killed", last_active_s=10, provisioned_s=20
        )
        db.add(Query(workspace_id=ws.id, sql="SELECT 1", status="queued", origin="dashboard"))
        await db.commit()
        dead_id = dead.id
    await _kill(null_backend, monkeypatch, "dh-killed")

    reaped = await reaper.run_cycle(session_factory)

    assert (reaped["dead_rows_failed"], reaped["dead_rows_replaced"]) == (1, 1)
    async with session_factory() as db:
        [replacement] = (
            (await db.execute(sa.select(Agent).where(Agent.lifecycle == "provisioning")))
            .scalars()
            .all()
        )
    assert replacement.id != dead_id
    assert replacement.pool_key == "object_store"


async def test_a_dead_pool_agent_with_nothing_waiting_is_not_replaced(
    session_factory, elastic_on, null_backend, monkeypatch
):
    monkeypatch.setattr(settings, "elastic_idle_timeout_s", 900.0)
    async with session_factory() as db:
        await _add_running_agent(db, instance_id="dh-killed", last_active_s=10, provisioned_s=20)
        await db.commit()
    await _kill(null_backend, monkeypatch, "dh-killed")

    reaped = await reaper.run_cycle(session_factory)

    assert (reaped["dead_rows_failed"], reaped["dead_rows_replaced"]) == (1, 0)
    async with session_factory() as db:
        starting = (
            (await db.execute(sa.select(Agent).where(Agent.lifecycle == "provisioning")))
            .scalars()
            .all()
        )
    assert starting == []


async def test_a_dead_workspace_default_is_restarted_for_the_work_parked_on_it(
    session_factory, elastic_on, null_backend, monkeypatch
):
    monkeypatch.setattr(settings, "elastic_idle_timeout_s", 900.0)
    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        default = await _add_running_agent(
            db, instance_id="dh-default-killed", last_active_s=10, provisioned_s=20
        )
        default.pool_key = None
        ws.default_agent_id = default.id
        db.add(
            Query(
                workspace_id=ws.id,
                sql="SELECT 1",
                status="queued",
                requested_agent_id=default.id,
            )
        )
        await db.commit()
        default_id = default.id
    await _kill(null_backend, monkeypatch, "dh-default-killed")

    reaped = await reaper.run_cycle(session_factory)

    assert (reaped["dead_rows_failed"], reaped["dead_rows_replaced"]) == (1, 1)
    # Restarted in place: the same row, on a new instance.
    assert await _lifecycle(session_factory, default_id) == "provisioning"


async def test_run_tick_runs_when_leader(session_factory, null_backend):
    result = await reaper.run_tick(session_factory)
    assert result is not None


async def test_leak_sweep_leaves_a_still_provisioning_agent_alone(
    session_factory, elastic_on, null_backend
):
    """The row is committed with its instance_id before the backend is asked to create
    the instance, so there is a window where the instance legitimately does not exist
    yet. A cycle landing inside it used to fail a healthy agent, and then terminate its
    instance as an orphan on the next pass because the row was no longer active."""
    from datetime import UTC, datetime

    async with session_factory() as db:
        agent = Agent(
            name="mid-create",
            status="unavailable",
            provider="null",
            lifecycle="provisioning",
            instance_id="dh-agent-notyet",
            provisioned_at=datetime.now(tz=UTC),
        )
        db.add(agent)
        await db.commit()
        agent_id = agent.id

    # The backend knows nothing about it yet, exactly as during the create call.
    assert "dh-agent-notyet" not in await null_backend.list_managed()

    result = await reaper.run_cycle(session_factory)
    assert result["dead_rows_failed"] == 0

    async with session_factory() as db:
        assert (await db.get(Agent, agent_id)).lifecycle == "provisioning"


async def test_leak_sweep_still_fails_a_provisioning_row_past_its_deadline(
    session_factory, elastic_on, null_backend, monkeypatch
):
    """The grace period must not become a permanent exemption. Past the deadline a
    provisioning row with no backing instance is failed like any other."""
    from datetime import UTC, datetime, timedelta

    from api.config import settings

    monkeypatch.setattr(settings, "elastic_provisioning_deadline_s", 300.0)

    async with session_factory() as db:
        agent = Agent(
            name="never-created",
            status="unavailable",
            provider="null",
            lifecycle="provisioning",
            instance_id="dh-agent-never",
            provisioned_at=datetime.now(tz=UTC) - timedelta(seconds=3600),
        )
        db.add(agent)
        await db.commit()
        agent_id = agent.id

    await reaper.run_cycle(session_factory)

    async with session_factory() as db:
        # _reap_lifecycle gets there first at the deadline; either way it is failed.
        assert (await db.get(Agent, agent_id)).lifecycle == "failed"


async def test_stranded_queued_pool_run_is_failed(session_factory, elastic_on, monkeypatch):
    """A pool run is parked queued with no agent and only leaves that state when a
    provisioned agent binds it. If the cap was already reached, provisioning failed, or
    the agent was failed at its deadline, nothing ever touches the run -- it stayed
    queued forever and the client polled an answer that was never coming."""
    from datetime import UTC, datetime, timedelta

    from api.config import settings
    from api.models.query import Query
    from api.models.workspace import Workspace

    monkeypatch.setattr(settings, "elastic_provisioning_deadline_s", 300.0)

    async with session_factory() as db:
        ws = Workspace(slug="stranded-ws", name="Stranded")
        db.add(ws)
        await db.flush()
        old = Query(
            workspace_id=ws.id,
            sql="SELECT 1",
            status="queued",
            origin="elastic",
            started_at=datetime.now(tz=UTC) - timedelta(seconds=3600),
        )
        fresh = Query(
            workspace_id=ws.id,
            sql="SELECT 2",
            status="queued",
            origin="elastic",
            started_at=datetime.now(tz=UTC),
        )
        db.add_all([old, fresh])
        await db.commit()
        old_id, fresh_id = old.id, fresh.id

    result = await reaper.run_cycle(session_factory)
    assert result["stranded_queries_failed"] == 1

    async with session_factory() as db:
        failed = await db.get(Query, old_id)
        assert failed.status == "failed"
        assert "No compute" in failed.error
        assert failed.finished_at is not None
        # Still inside its budget: supply may yet arrive.
        assert (await db.get(Query, fresh_id)).status == "queued"


async def test_a_stranded_dashboard_run_is_failed(session_factory, elastic_on, monkeypatch):
    """A dashboard widget parked on a pool is stranded by the same causes as a pool run."""
    from datetime import UTC, datetime, timedelta

    from api.config import settings
    from api.models.query import Query
    from api.models.workspace import Workspace

    monkeypatch.setattr(settings, "elastic_provisioning_deadline_s", 300.0)

    async with session_factory() as db:
        ws = Workspace(slug="stranded-dash", name="Stranded")
        db.add(ws)
        await db.flush()
        run = Query(
            workspace_id=ws.id,
            sql="SELECT 1",
            status="queued",
            origin="dashboard",
            started_at=datetime.now(tz=UTC) - timedelta(seconds=3600),
        )
        db.add(run)
        await db.commit()
        run_id = run.id

    result = await reaper.run_cycle(session_factory)
    assert result["stranded_queries_failed"] == 1

    async with session_factory() as db:
        assert (await db.get(Query, run_id)).status == "failed"


async def test_reconciles_a_provider_no_longer_configured(
    session_factory, elastic_on, null_backend, monkeypatch
):
    """Reconciling only the configured provider strands instances the moment an operator
    changes it: the previous provider's orphans are never enumerated again, so they are
    never terminated and keep billing. The provider set comes from the rows, not the
    setting."""
    from datetime import UTC, datetime, timedelta

    from api.config import settings

    monkeypatch.setattr(settings, "elastic_provisioning_deadline_s", 300.0)

    async with session_factory() as db:
        agent = Agent(
            name="left-over",
            status="healthy",
            provider="null",
            lifecycle="running",
            instance_id="dh-agent-leftover",
            provisioned_at=datetime.now(tz=UTC) - timedelta(seconds=3600),
            last_active_at=datetime.now(tz=UTC),
        )
        db.add(agent)
        await db.commit()
        agent_id = agent.id

    # The operator has since pointed the deployment somewhere else.
    monkeypatch.setattr(settings, "elastic_provider", "azure_aci")

    result = await reaper.run_cycle(session_factory)

    # The null-backed row is still reconciled: its instance is gone, so it is failed.
    assert result["dead_rows_failed"] == 1
    async with session_factory() as db:
        assert (await db.get(Agent, agent_id)).lifecycle == "failed"


async def test_one_broken_provider_does_not_stop_the_others(
    session_factory, elastic_on, null_backend, monkeypatch
):
    """A provider left over from an earlier configuration is exactly the case where its
    settings may be gone, so its backend can fail to build. That must not prevent the
    remaining providers being reconciled."""
    from datetime import UTC, datetime, timedelta

    from api.config import settings

    monkeypatch.setattr(settings, "elastic_provisioning_deadline_s", 300.0)
    # azure_aci with no subscription configured raises when asked to do anything.
    monkeypatch.setattr(settings, "elastic_azure_subscription_id", None)

    async with session_factory() as db:
        db.add(
            Agent(
                name="broken-provider",
                status="healthy",
                provider="azure_aci",
                lifecycle="running",
                instance_id="dh-agent-broken",
                provisioned_at=datetime.now(tz=UTC) - timedelta(seconds=3600),
                last_active_at=datetime.now(tz=UTC),
            )
        )
        good = Agent(
            name="reconcilable",
            status="healthy",
            provider="null",
            lifecycle="running",
            instance_id="dh-agent-good",
            provisioned_at=datetime.now(tz=UTC) - timedelta(seconds=3600),
            last_active_at=datetime.now(tz=UTC),
        )
        db.add(good)
        await db.commit()
        good_id = good.id

    result = await reaper.run_cycle(session_factory)

    assert result["dead_rows_failed"] == 1
    async with session_factory() as db:
        assert (await db.get(Agent, good_id)).lifecycle == "failed"


async def test_failing_a_stuck_agent_revokes_its_bootstrap_credential(
    session_factory, null_backend, monkeypatch
):
    """A failed row's enrollment token must not outlive it.

    The credential is single-use and is consumed on successful registration, so
    nothing else ever collects it. An agent that never dials home leaves a token
    valid for BOOTSTRAP_TTL_HOURS behind, and every Restart mints another — so a
    row that has failed a few times carries several live enrollment secrets, any
    of which still registers an agent.
    """
    from sqlalchemy import func, select

    from api.models.user import Credential

    monkeypatch.setattr(settings, "elastic_provisioning_deadline_s", 300.0)
    async with session_factory() as db:
        agent = Agent(
            name="e",
            status="unavailable",
            provider="null",
            lifecycle="provisioning",
            pool_key="object_store",
            instance_id="dh-stuck-cred",
            provisioned_at=_ago(1000),
        )
        db.add(agent)
        await db.flush()
        db.add(
            Credential(
                agent_id=agent.id,
                kind="agent_bootstrap",
                token="dh_boot_orphaned",
                expires_at=datetime.now(tz=UTC) + timedelta(hours=24),
            )
        )
        await db.commit()
        aid = agent.id
    null_backend._instances.add("dh-stuck-cred")

    await reaper.run_cycle(session_factory)

    async with session_factory() as db:
        assert (await db.get(Agent, aid)).lifecycle == "failed"
        live = (
            await db.execute(
                select(func.count())
                .select_from(Credential)
                .where(Credential.agent_id == aid, Credential.kind == "agent_bootstrap")
            )
        ).scalar_one()
        assert live == 0, "a failed agent's bootstrap token is still valid for 24h"


class _LazyDeleteBackend:
    """A backend whose delete is asynchronous, like Azure Container Instances.

    `begin_delete` returns immediately and the group takes tens of seconds to
    disappear, so an instance stays enumerable well after its row is terminated.
    """

    provider = "null"

    def __init__(self) -> None:
        self._instances: set[str] = set()
        self.terminate_calls: list[str] = []

    async def provision(self, req) -> str:  # pragma: no cover - unused here
        self._instances.add(req.instance_id)
        return req.instance_id

    async def terminate(self, instance_id: str) -> None:
        self.terminate_calls.append(instance_id)  # accepted, but not yet gone

    async def address(self, instance_id: str) -> str | None:
        return None

    async def status(self, instance_id: str) -> str:
        return "running" if instance_id in self._instances else "gone"

    async def list_managed(self) -> set[str]:
        return set(self._instances)

    async def list_stopped(self) -> set[str]:
        return set()


@pytest.fixture
def lazy_backend(monkeypatch):
    from api.services.compute import backends

    backend = _LazyDeleteBackend()
    monkeypatch.setitem(backends._BACKENDS, "null", backend)
    return backend


async def test_normal_scale_in_is_not_reported_as_a_leak(
    session_factory, lazy_backend, monkeypatch
):
    """An instance still being deleted is not an orphan.

    `terminate_agent` marks the row terminated and the delete completes later, so
    the instance is still enumerable on the same cycle. Building `known` from
    active rows only made every routine scale-in land in `live - known`: it was
    deleted twice and logged `Terminated orphan instance`, which is the signal an
    operator would watch for a real leak.
    """
    monkeypatch.setattr(settings, "elastic_idle_timeout_s", 60.0)
    async with session_factory() as db:
        agent = await _add_running_agent(
            db, instance_id="dh-scaling-in", last_active_s=600, provisioned_s=600
        )
        await db.commit()
        aid = agent.id
    lazy_backend._instances.add("dh-scaling-in")

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["idle"] == 1
    assert await _lifecycle(session_factory, aid) == "terminated"
    assert reaped["orphans_terminated"] == 0, "a routine scale-in was reported as a leak"


async def test_genuine_orphan_is_still_swept(session_factory, lazy_backend):
    """The counterpart: an instance with no row at all is a real leak."""
    lazy_backend._instances.add("dh-nobody-owns-me")

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["orphans_terminated"] == 1
    assert "dh-nobody-owns-me" in lazy_backend.terminate_calls


async def test_stuck_terminating_row_is_finished(session_factory, lazy_backend):
    """`terminating` must not be a dead end.

    terminate_agent commits `terminating`, then calls the backend and closes the
    socket before committing `terminated`. An interruption in that window strands
    the row: no reaper path selects it (both filter on provisioning|running), and
    both admin routes reject it (terminate needs provisioning|running, restart
    needs terminated|failed). Only DELETE could clear it.
    """
    async with session_factory() as db:
        agent = Agent(
            name="e",
            status="unavailable",
            provider="null",
            lifecycle="terminating",
            pool_key="object_store",
            instance_id="dh-interrupted",
            provisioned_at=_ago(600),
        )
        db.add(agent)
        await db.commit()
        aid = agent.id
    # Its instance is already gone; nothing is left to do but finish the row.

    await reaper.run_cycle(session_factory)

    assert await _lifecycle(session_factory, aid) == "terminated"


@pytest.mark.parametrize(
    ("lifecycle", "ends_as"), [("running", "failed"), ("terminating", "terminated")]
)
async def test_an_agent_whose_instance_is_gone_keeps_no_token(
    session_factory, null_backend, lifecycle, ends_as
):
    """The instance can be missing from a listing and still be up, so its session token,
    which never expires, has to go with the row."""
    from api.models.user import Credential

    async with session_factory() as db:
        agent = await _add_running_agent(
            db, instance_id="dh-gone", last_active_s=10, provisioned_s=20
        )
        agent.lifecycle = lifecycle
        db.add(Credential(agent_id=agent.id, kind="agent_session", token="dh_sess_gone"))
        await db.commit()
        aid = agent.id

    await reaper.run_cycle(session_factory)

    assert await _lifecycle(session_factory, aid) == ends_as
    async with session_factory() as db:
        assert (await db.execute(sa.select(Credential))).scalars().all() == []


async def test_stranded_pending_session_is_failed(session_factory, elastic_on, monkeypatch):
    """A session parked waiting on compute that never arrives must not sit pending
    forever: nothing else touches it (the client's open call gave up long ago
    within its own budget) and it shows in the audit UI as a live session."""
    monkeypatch.setattr(settings, "elastic_provisioning_deadline_s", 300.0)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        old = SqlSession(
            workspace_id=ws.id,
            agent_id=None,
            status="pending",
            created_at=_ago(3600),
        )
        fresh = SqlSession(
            workspace_id=ws.id,
            agent_id=None,
            status="pending",
            created_at=datetime.now(tz=UTC),
        )
        db.add_all([old, fresh])
        await db.commit()
        old_id, fresh_id = old.id, fresh.id

    result = await reaper.run_cycle(session_factory)
    assert result["stranded_sessions_failed"] == 1

    async with session_factory() as db:
        failed = await db.get(SqlSession, old_id)
        assert failed.status == "failed"
        assert failed.close_reason == "provisioning_timeout"
        assert failed.closed_at is not None
        # Still inside its budget: compute may yet arrive.
        assert (await db.get(SqlSession, fresh_id)).status == "pending"


async def test_idle_agent_with_a_pending_session_is_kept(
    session_factory, null_backend, monkeypatch
):
    """An agent someone is blocked on must not be torn down before it opens the
    session. The pending row carries no agent_id yet, so only requested_agent_id
    ties the two together."""
    monkeypatch.setattr(settings, "elastic_idle_timeout_s", 60.0)
    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        agent = await _add_running_agent(
            db, instance_id="dh-pending-hold", last_active_s=600, provisioned_s=600
        )
        db.add(
            SqlSession(
                workspace_id=ws.id,
                agent_id=None,
                requested_agent_id=agent.id,
                status="pending",
            )
        )
        await db.commit()
        aid = agent.id
    null_backend._instances.add("dh-pending-hold")

    reaped = await reaper.run_cycle(session_factory)

    assert reaped["idle"] == 0
    assert await _lifecycle(session_factory, aid) == "running"


async def test_stranded_sweep_covers_a_targeted_interactive_run(
    session_factory, elastic_on, monkeypatch
):
    """A run parked for a named agent keeps origin null -- that is how it was
    submitted -- so the origin filter alone would leave it queued forever."""
    monkeypatch.setattr(settings, "elastic_provisioning_deadline_s", 300.0)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        query = Query(
            workspace_id=ws.id,
            agent_id=None,
            requested_agent_id=uuid.uuid4(),
            sql="SELECT 1",
            status="queued",
            started_at=_ago(3600),
        )
        db.add(query)
        await db.commit()
        query_id = query.id

    result = await reaper.run_cycle(session_factory)
    assert result["stranded_queries_failed"] == 1

    async with session_factory() as db:
        assert (await db.get(Query, query_id)).status == "failed"


async def test_the_parked_run_wait_has_its_own_setting(session_factory, elastic_on, monkeypatch):
    """Unset it is the provisioning deadline, as it always was; set, it bounds how long a
    parked run waits independently of how long an agent may take to come up."""
    monkeypatch.setattr(settings, "elastic_provisioning_deadline_s", 300.0)
    monkeypatch.setattr(settings, "compute_queue_wait_timeout_s", 30.0)

    async with session_factory() as db:
        ws, _ = await seed_workspace(db, user_id=uuid.uuid4())
        waited = Query(
            workspace_id=ws.id,
            agent_id=None,
            sql="SELECT 1",
            status="queued",
            origin="elastic",
            started_at=_ago(60),
        )
        fresh = Query(
            workspace_id=ws.id,
            agent_id=None,
            sql="SELECT 2",
            status="queued",
            origin="elastic",
            started_at=_ago(5),
        )
        db.add_all([waited, fresh])
        await db.commit()
        waited_id, fresh_id = waited.id, fresh.id

    result = await reaper.run_cycle(session_factory)
    assert result["stranded_queries_failed"] == 1

    async with session_factory() as db:
        failed = await db.get(Query, waited_id)
        assert failed.status == "failed"
        # The phrase the failure classifier keys on.
        assert failed.error == "No compute became available for this run."
        assert (await db.get(Query, fresh_id)).status == "queued"


async def test_the_parked_run_wait_defaults_to_the_provisioning_deadline(monkeypatch):
    monkeypatch.setattr(settings, "elastic_provisioning_deadline_s", 123.0)
    monkeypatch.setattr(settings, "compute_queue_wait_timeout_s", None)
    assert settings.compute_queue_wait_s == 123.0

    monkeypatch.setattr(settings, "compute_queue_wait_timeout_s", 45.0)
    assert settings.compute_queue_wait_s == 45.0
