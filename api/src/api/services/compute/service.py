"""Scale-out: provision an elastic agent on demand, coalescing concurrent asks.

``ensure_agent`` is the scale-out primitive. It is safe to call from many requests
at once: a per-``pool_key`` Postgres advisory lock (the coalescing primitive used
throughout the repo) means concurrent callers that find no compatible agent
provision *one*, not one each.

The row is written (``lifecycle="provisioning"`` with a deterministic
``instance_id``) *before* the backend is asked to create the instance, so a crash
between the two leaves a reconcilable record — the reaper's leak sweep can always
tie a cloud instance back to a row (or terminate an orphan). Postgres is the
state-of-record (I9); the backend is reconciled to it.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import secrets
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import settings
from api.metrics import record_agent_provision, record_compute_wait
from api.models.agent import Agent
from api.models.query import Query, SavedQuery, Schedule
from api.models.sql_session import SqlSession
from api.models.table_metadata import TableMetadata
from api.models.user import Credential
from api.models.worksheet import Worksheet
from api.models.workspace import Workspace
from api.services.agent_access import may_run_on
from api.services.agent_dispatch import disconnect_agent
from api.services.agent_telemetry import record_lifecycle_event
from api.services.compute.backends import ProvisionRequest, get_backend
from api.services.delegation import acting_for, principals_for
from api.services.runtimes import (
    AgentNotDispatchable,
    assert_restartable,
    check_dispatchable,
    image_for,
)
from api.services.workspace import are_members, resolve_workspace_catalogs

logger = logging.getLogger(__name__)
tracer = trace.get_tracer("duckhaven.api")

# Why a scheduled run is refused when someone it depends on lost access.
SCHEDULE_PRINCIPAL_LEFT = (
    "The schedule's creator or the saved query's last editor is no longer in the workspace"
)
SCHEDULE_OWNER_LOST_AGENT = "Schedule owner no longer has access to the configured agent"

# Elastic lifecycle states that count as "supply already exists / on its way" so
# ensure_agent doesn't provision a duplicate.
_ACTIVE_LIFECYCLE = ("provisioning", "running")

BOOTSTRAP_TTL_HOURS = 24


async def resolve_pool_key(db: AsyncSession, workspace: Workspace) -> str:
    """The capability scope a workspace needs, as a stable string.

    An agent can serve the workspace iff it supports every backend kind across the
    workspace's attached catalogs (the same rule ``pick_agent_for`` matches on). We
    key the elastic pool on the sorted set of those kinds so one provisioned agent
    serves every workspace with the same storage shape.
    """
    catalogs = await resolve_workspace_catalogs(db, workspace.id)
    kinds = sorted({c.storage_backend.kind for c in catalogs}) or ["object_store"]
    return ",".join(kinds)


def _lock_key(pool_key: str, runtime_id: str) -> int:
    """A stable signed-64-bit advisory-lock key for a pool (pg needs a bigint)."""
    digest = hashlib.blake2b(f"{runtime_id}/{pool_key}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def _instance_id(agent_id: uuid.UUID) -> str:
    """A DNS-safe instance name for one provisioning attempt.

    Carries the agent id so an instance is recognisable, plus a per-attempt suffix
    so a restart never targets the name of the instance it is replacing. Deleting
    is not instant on a cloud backend, and reusing the name meant a restart soon
    after a terminate hit a group still in Deleting state: provisioning raised, the
    row was marked failed, and the caller saw 502 provision_failed for a transient
    collision.

    The suffix costs nothing in reconcilability. The row is committed with its
    instance_id *before* the backend is asked to create anything, so the leak sweep
    still matches a live instance to its row by reading the column -- it never
    recomputes this -- and an instance created after a crash carries the managed tag
    and is swept as an orphan either way.
    """
    return f"dh-agent-{agent_id.hex[:20]}-{secrets.token_hex(3)}"


async def _count_active(db: AsyncSession, pool_key: str, runtime_id: str) -> int:
    """Pool agents already up or on their way, on this runtime.

    Counted per runtime so that changing the default runtime provisions supply on
    the new one straight away, instead of waiting for the old runtime's agents to
    idle out. Parked work binds to either: the pool key is a storage shape, and
    both serve it.
    """
    return (
        await db.execute(
            sa.select(sa.func.count())
            .select_from(Agent)
            .where(
                Agent.pool_key == pool_key,
                Agent.requested_runtime_id == runtime_id,
                Agent.lifecycle.in_(_ACTIVE_LIFECYCLE),
            )
        )
    ).scalar_one()


async def ensure_agent(db: AsyncSession, pool_key: str) -> Agent | None:
    """Ensure at least one agent is provisioning/running for ``pool_key``.

    Returns the newly-provisioned agent, or ``None`` when supply already exists or
    the per-pool cap is reached. Concurrent callers coalesce on the advisory lock,
    so exactly one provisions. Pool agents always run the deployment's default
    runtime: nobody named an agent, so nobody chose anything else.
    """
    runtime_id = settings.default_runtime

    # Serialize the check-then-provision against other callers for this pool.
    if db.bind.dialect.name == "postgresql":
        await db.execute(
            sa.text("SELECT pg_advisory_xact_lock(:k)"), {"k": _lock_key(pool_key, runtime_id)}
        )

    if await _count_active(db, pool_key, runtime_id) >= settings.elastic_max_agents_per_pool:
        return None

    return await _create_and_provision(
        db,
        name=f"elastic-{secrets.token_hex(4)}",
        pool_key=pool_key,
        runtime_id=runtime_id,
        cpu=settings.elastic_default_cpu,
        memory_gb=settings.elastic_default_memory_gb,
        idle_timeout_s=None,
    )


async def active_pool_agent(db: AsyncSession, pool_key: str) -> Agent | None:
    """The pool's newest agent that is up or on its way, or None."""
    return (
        await db.execute(
            sa.select(Agent)
            .where(Agent.pool_key == pool_key, Agent.lifecycle.in_(_ACTIVE_LIFECYCLE))
            .order_by(Agent.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def provision_elastic_agent(
    db: AsyncSession,
    *,
    name: str,
    cpu: float,
    memory_gb: float,
    runtime_id: str | None = None,
    idle_timeout_s: float | None = None,
    max_timeout_s: float | None = None,
    access_mode: str = "open",
) -> Agent | None:
    """Provision one agent at an explicit size and runtime (admin-initiated).

    Unlike ``ensure_agent`` this is a deliberate action — no pool coalescing or cap
    — mirroring starting a compute cluster by hand. The agent is not bound to a pool
    (``pool_key`` NULL); it serves interactive queries once it registers, and the
    idle reaper (using ``idle_timeout_s``, or the global default when None)
    auto-terminates it. Returns the agent, or ``None`` if provisioning failed.

    ``access_mode`` is applied to the row before the backend is asked for anything,
    so an agent created ``restricted`` is never briefly usable by everyone: it
    cannot register and pick up work in a window where the ACL says otherwise.

    ``runtime_id`` defaults to the deployment's default runtime. Which runtimes an
    admin may choose is the caller's decision (see routers/admin/agents).
    """
    return await _create_and_provision(
        db,
        name=name,
        pool_key=None,
        runtime_id=runtime_id or settings.default_runtime,
        cpu=cpu,
        memory_gb=memory_gb,
        idle_timeout_s=idle_timeout_s,
        max_timeout_s=max_timeout_s,
        access_mode=access_mode,
    )


async def terminate_agent(db: AsyncSession, agent: Agent, *, reason: str) -> None:
    """Scale an agent in now: destroy its instance and mark it terminated.

    Shared by the idle reaper and the admin/worksheet "terminate" action. The
    backend call is best-effort — if it raises, the row is still marked so the leak
    sweep retries against the still-present instance next cycle."""
    agent.lifecycle = "terminating"
    record_lifecycle_event(db, agent.id, "terminating", reason=reason)
    await db.commit()
    if agent.instance_id:
        with contextlib.suppress(Exception):
            await get_backend(agent.provider).terminate(agent.instance_id)

    # Close the socket and give up ownership before marking the row terminated.
    # Deleting a container group is not instant, and until it completes the agent keeps
    # heartbeating -- which refreshes last_ping_at and re-asserts status="healthy" from
    # its AGENT_STATUS frames. Presence is read from those columns, so without this the
    # agent stays in connected_agent_ids for tens of seconds after termination: it is
    # still offered by the picker, still shown healthy, and a query dispatched to it is
    # either refused or sent to a container that is about to be destroyed, leaving the
    # run stuck. Mirrors what delete_agent already does.
    with contextlib.suppress(Exception):
        await disconnect_agent(db, agent.id)

    agent.lifecycle = "terminated"
    agent.status = "unavailable"
    agent.owner_id = None
    agent.owner_url = None
    agent.terminated_at = datetime.now(tz=UTC)
    # An agent terminated while still provisioning never consumed its token.
    await revoke_bootstrap_credentials(db, agent.id)
    record_lifecycle_event(db, agent.id, "terminated", reason=reason)
    await db.commit()
    logger.info("Terminated elastic agent %s (%s)", agent.id, reason)


async def delete_agent(db: AsyncSession, agent: Agent) -> None:
    """Permanently remove an agent row. Irreversible.

    Destroys a live instance first, then clears the references that would
    otherwise block the delete (queries/saved-queries/table-metadata keep their
    rows but lose the agent link), and deletes the row. Credentials cascade;
    schedules and SQL sessions null their agent by FK.
    """
    if agent.lifecycle in ("provisioning", "running", "terminating"):
        if agent.instance_id:
            with contextlib.suppress(Exception):
                await get_backend(agent.provider).terminate(agent.instance_id)
    with contextlib.suppress(Exception):
        await disconnect_agent(db, agent.id)

    # Null the RESTRICT-guarded references so the row can be deleted while keeping
    # the audit rows themselves (they just show an unknown agent afterwards).
    await db.execute(sa.update(Query).where(Query.agent_id == agent.id).values(agent_id=None))
    await db.execute(
        sa.update(SavedQuery)
        .where(SavedQuery.default_agent_id == agent.id)
        .values(default_agent_id=None)
    )
    await db.execute(
        sa.update(Worksheet).where(Worksheet.agent_id == agent.id).values(agent_id=None)
    )
    # A workspace default is cleared explicitly, not left to the FK's SET NULL: those
    # workspaces fall back to server-picked compute, which is worth a log line.
    cleared = (
        (await db.execute(sa.select(Workspace.slug).where(Workspace.default_agent_id == agent.id)))
        .scalars()
        .all()
    )
    if cleared:
        await db.execute(
            sa.update(Workspace)
            .where(Workspace.default_agent_id == agent.id)
            .values(default_agent_id=None)
        )
        logger.warning(
            "Deleted agent %s was the default compute of workspace(s) %s; they now pick compute "
            "automatically",
            agent.id,
            ", ".join(sorted(cleared)),
        )
    await db.execute(
        sa.update(TableMetadata)
        .where(TableMetadata.last_write_agent_id == agent.id)
        .values(last_write_agent_id=None)
    )
    await db.delete(agent)
    await db.commit()
    logger.info("Deleted agent %s", agent.id)


async def restart_elastic_agent(db: AsyncSession, agent: Agent) -> Agent | None:
    """Re-provision a terminated/failed agent, reusing its row.

    Restarting keeps the agent's identity (name, size, idle timeout, runtime) and
    gives it a fresh instance + bootstrap token. The runtime's image is this
    release's build of it, so a restart picks up the runtime's latest maintenance
    update but never moves the agent to a different DuckDB line. Returns the agent,
    or ``None`` if it is not stopped. Raises ``RuntimeRetired`` if its runtime is no
    longer served.
    """
    if agent.lifecycle not in ("terminated", "failed"):
        return None
    runtime = assert_restartable(agent)

    # Claimed in one statement that only matches a stopped agent. Callers arriving
    # together (a default compute shared by a workspace, the assistant and MCP all
    # wake it at once) each loaded the agent while it was still stopped, so the check
    # above cannot tell them apart; only the first update finds a stopped row. The
    # rest find it already starting and join that start, instead of each provisioning
    # a container of their own.
    now = datetime.now(tz=UTC)
    claimed = await db.execute(
        sa.update(Agent)
        .where(Agent.id == agent.id, Agent.lifecycle.in_(("terminated", "failed")))
        .values(
            requested_runtime_id=runtime.id,
            lifecycle="provisioning",
            status="unavailable",
            # The last instance's report describes that instance, not the next one.
            capabilities=None,
            provisioned_at=now,
            terminated_at=None,
            last_active_at=None,
            instance_id=_instance_id(agent.id),
        )
    )
    if claimed.rowcount == 0:
        # Not a rollback: that would expire every object the caller already holds (the
        # run it just parked), and its next attribute read would fail in async code.
        await db.refresh(agent)
        return agent if agent.lifecycle in ("provisioning", "running") else None
    record_lifecycle_event(db, agent.id, "provisioning", reason="restart")
    await db.commit()
    await db.refresh(agent)
    return await _mint_and_provision(
        db,
        agent,
        cpu=agent.requested_cpu or settings.elastic_default_cpu,
        memory_gb=agent.requested_memory_gb or settings.elastic_default_memory_gb,
        max_timeout_s=agent.requested_max_timeout_s,
    )


async def _create_and_provision(
    db: AsyncSession,
    *,
    name: str,
    pool_key: str | None,
    runtime_id: str,
    cpu: float,
    memory_gb: float,
    idle_timeout_s: float | None,
    max_timeout_s: float | None = None,
    access_mode: str = "open",
) -> Agent | None:
    """Write the agent row, then mint + provision it. The row (with a deterministic
    ``instance_id`` and the requested size) is committed *before* the backend call,
    so a crash mid-provision always leaves a reconcilable record — never a leak.

    ``access_mode`` defaults to ``open`` so pool scale-out (``ensure_agent``) keeps
    serving whoever triggered it; only the admin-initiated path passes anything else.
    """
    now = datetime.now(tz=UTC)
    agent = Agent(
        name=name,
        status="unavailable",
        provider=settings.elastic_provider,
        lifecycle="provisioning",
        pool_key=pool_key,
        requested_runtime_id=runtime_id,
        requested_cpu=cpu,
        requested_memory_gb=memory_gb,
        idle_timeout_s=idle_timeout_s,
        requested_max_timeout_s=max_timeout_s,
        provisioned_at=now,
        access_mode=access_mode,
    )
    db.add(agent)
    await db.flush()  # assign agent.id
    agent.instance_id = _instance_id(agent.id)
    record_lifecycle_event(db, agent.id, "provisioning")
    await db.commit()
    return await _mint_and_provision(
        db, agent, cpu=cpu, memory_gb=memory_gb, max_timeout_s=max_timeout_s
    )


async def revoke_bootstrap_credentials(db: AsyncSession, agent_id: uuid.UUID) -> None:
    """Delete any unused enrollment tokens for ``agent_id``. The caller commits.

    A bootstrap token is single-use and is consumed by successful registration, so
    one that still exists belongs to an attempt that never registered. Nothing else
    collects them: without this, a row that failed to provision leaves a token valid
    for BOOTSTRAP_TTL_HOURS, and every restart mints another alongside it.

    Revoking is also what keeps a failed row dead. A slow instance that dials home
    after the reaper gave up cannot register without a token, so the lifecycle guard
    in agents_ws is the second line rather than the only one.
    """
    await db.execute(
        sa.delete(Credential).where(
            Credential.agent_id == agent_id, Credential.kind == "agent_bootstrap"
        )
    )


async def _mint_and_provision(
    db: AsyncSession,
    agent: Agent,
    *,
    cpu: float,
    memory_gb: float,
    max_timeout_s: float | None = None,
) -> Agent | None:
    """Mint a fresh bootstrap credential for ``agent`` and ask the backend to create
    its instance. Shared by first-time create and restart. On backend failure the
    row is marked ``failed`` (reconcilable), and ``None`` returned."""
    provider = settings.elastic_provider
    token = f"dh_boot_{secrets.token_urlsafe(16)}"
    # Clear any token left by an earlier attempt on this row before minting the
    # replacement, so a restarted agent carries exactly one live credential.
    await revoke_bootstrap_credentials(db, agent.id)
    db.add(
        Credential(
            user_id=None,
            agent_id=agent.id,
            kind="agent_bootstrap",
            token=token,
            expires_at=datetime.now(tz=UTC) + timedelta(hours=BOOTSTRAP_TTL_HOURS),
        )
    )
    await db.commit()

    runtime_id = agent.requested_runtime_id or settings.default_runtime
    req = ProvisionRequest(
        instance_id=agent.instance_id,
        image=image_for(runtime_id),
        control_plane_url=settings.elastic_control_plane_url or "",
        bootstrap_token=token,
        cpu=cpu,
        memory_gb=memory_gb,
        max_timeout_s=max_timeout_s,
        tags={"duckhaven-managed": "true", "duckhaven-agent-id": str(agent.id)},
    )
    # A cold start is the largest unexplained gap a user can see: the query's own
    # dispatch span cannot begin until an agent exists. Making provisioning a span
    # of its own turns that gap into a labelled child in the same trace.
    started = time.monotonic()
    with tracer.start_as_current_span("provision_agent") as span:
        span.set_attribute("duckhaven.agent_id", str(agent.id))
        span.set_attribute("duckhaven.compute_provider", provider)
        span.set_attribute("duckhaven.runtime", runtime_id)
        span.set_attribute("duckhaven.requested_cpu", cpu)
        span.set_attribute("duckhaven.requested_memory_gb", memory_gb)
        try:
            await get_backend(provider).provision(req)
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, "provision failed"))
            record_agent_provision(provider, runtime_id, "failure")
            logger.exception("Elastic provision failed for agent %s", agent.id)
            agent.lifecycle = "failed"
            agent.terminated_at = datetime.now(tz=UTC)
            await revoke_bootstrap_credentials(db, agent.id)
            record_lifecycle_event(db, agent.id, "failed", reason="provision_failed")
            await db.commit()
            return None

    record_agent_provision(provider, runtime_id, "success", time.monotonic() - started)
    logger.info(
        "Provisioned elastic agent %s (instance %s, runtime %s, size %svCPU/%sGiB)",
        agent.id,
        agent.instance_id,
        runtime_id,
        cpu,
        memory_gb,
    )
    return agent


async def resolve_result_host(agent: Agent) -> str | None:
    """Where the control plane should fetch ``agent``'s results, per its backend.

    The control plane created the instance, so the backend is the authority on its
    address. A subnet-injected instance cannot be told
    its own address (it is assigned after the container's configuration is fixed) and
    cannot be inferred from the connection either, because the agent dials home through
    a NAT gateway and so appears to come from the gateway.

    ``None`` for backends with no address to report, before the instance exists, and
    on any backend error. The caller then uses an address the agent advertised, or
    resolves it again when it is first needed (``ensure_result_host``).
    """
    if not agent.instance_id:
        return None
    try:
        return await get_backend(agent.provider).address(agent.instance_id)
    except Exception:
        logger.exception("Could not resolve result host for agent %s", agent.id)
        return None


async def ensure_result_host(db: AsyncSession, agent: Agent) -> str | None:
    """Resolve and store an agent's result address if it is not known yet.

    Registration can legitimately find nothing: the address is assigned after the
    container group is created, and ARM does not always report it by the time the agent
    dials home -- observed against a real deployment, where the agent registered about
    30 seconds in and the address appeared later. Asking again when the address is
    actually needed costs one read and is reliable, because by then the agent has
    accepted and finished work.
    """
    if agent.result_host:
        return agent.result_host
    host = await resolve_result_host(agent)
    if host:
        agent.result_host = host
        await db.commit()
        logger.info("Resolved result host %s for elastic agent %s", host, agent.id)
    return host


async def _parked_oldest_first(db: AsyncSession, *conditions) -> AsyncIterator[Query]:
    """Parked runs matching ``conditions``, oldest first, a page at a time.

    First come, first served: a burst parked during a cold start is dispatched in the
    order it arrived, rather than in whatever order the database returns rows. Pages
    are keyed on ``(started_at, id)``, not offset: each run is claimed, and so leaves
    the result set, as it is handled, and a run the caller skips (another pool's) would
    otherwise be read again on every pass. The key is read before the page is
    yielded, because the caller commits between runs and that expires them.
    """
    after: tuple | None = None
    while True:
        stmt = (
            sa.select(Query)
            .where(*conditions)
            .order_by(Query.started_at, Query.id)
            .limit(settings.compute_bind_batch_size)
        )
        if after is not None:
            stmt = stmt.where(sa.tuple_(Query.started_at, Query.id) > after)
        page = (await db.execute(stmt)).scalars().all()
        if not page:
            return
        after = (page[-1].started_at, page[-1].id)
        for query in page:
            yield query


async def assert_parked_capacity(db: AsyncSession, workspace_id: uuid.UUID) -> None:
    """Refuse to park one more run when too many are already waiting for compute.

    Counts runs that are ``queued`` with no agent, per workspace and across the
    deployment, and raises ``ComputeQueueFull`` once either cap is reached. Scheduled
    runs neither count nor are refused: the schedules bound them, and a burst of them
    must not shut interactive users out. Approximate under concurrency, as the counts
    are not locked.
    """
    # Lazy imports break the query <-> compute import cycle at module load.
    from api.metrics import record_parked_rejected
    from api.services.query import ComputeQueueFull

    per_workspace = settings.compute_queue_max_per_workspace
    total = settings.compute_queue_max_total
    if not per_workspace and not total:
        return
    parked = (
        sa.select(sa.func.count())
        .select_from(Query)
        .where(
            Query.agent_id.is_(None),
            Query.status == "queued",
            sa.or_(Query.origin.is_(None), Query.origin != "scheduled"),
        )
    )
    if per_workspace:
        waiting = (await db.execute(parked.where(Query.workspace_id == workspace_id))).scalar_one()
        if waiting >= per_workspace:
            record_parked_rejected("workspace")
            raise ComputeQueueFull("workspace")
    if total:
        if (await db.execute(parked)).scalar_one() >= total:
            record_parked_rejected("global")
            raise ComputeQueueFull("global")


async def _assert_still_allowed(
    db: AsyncSession, agent: Agent, work: Query | SqlSession, delegator_id: uuid.UUID | None = None
) -> None:
    """Raise ``AgentNotDispatchable`` if whoever parked ``work`` has since lost the
    workspace or the agent. It was checked when they asked, and may have waited for
    minutes since."""
    if work.user_id is None:
        return
    with acting_for(db, work.user_id, delegator_id):
        if not await are_members(db, work.workspace_id, principals_for(db, work.user_id)):
            raise AgentNotDispatchable(
                "forbidden", "The person this was run for is no longer in the workspace."
            )
        if not await may_run_on(db, work.user_id, agent, work.workspace_id):
            raise AgentNotDispatchable(
                "agent_forbidden", "The person this was run for no longer has access to the agent."
            )


async def bind_queued_work(db: AsyncSession, agent: Agent) -> int:
    """Dispatch queued, agent-less queries this agent can now serve.

    Called right after an agent registers (dials home). A query that
    triggered scale-out was parked ``queued`` with ``agent_id=NULL`` and
    ``origin="elastic"``; now that a compatible agent is up, bind and dispatch each
    one whose workspace matches this agent's ``pool_key``. Returns the count bound.

    Failures are isolated per query (a bad dispatch fails that one run, not the
    batch) — mirrors the scheduler's per-schedule isolation.
    """
    if agent.pool_key is None:
        return 0

    # Lazy import breaks the query <-> compute import cycle at module load.
    from api.services.query import dispatch_query

    queued = _parked_oldest_first(
        db,
        Query.agent_id.is_(None),
        # `describe`: a column lookup that started compute parks the same way
        # (query.run_internal_query). `dashboard`: a widget's pool run, which keeps
        # its own origin.
        Query.origin.in_(("elastic", "dashboard", "describe")),
        Query.status == "queued",
        # A run parked on a named agent (the workspace default) is that agent's alone,
        # whichever pool agent happens to register first.
        Query.requested_agent_id.is_(None),
    )

    bound = 0
    # One lookup per workspace rather than per query: every query for a workspace
    # resolves to the same pool key, and a cold start can park dozens of runs.
    pool_keys: dict[uuid.UUID, str | None] = {}
    async for query in queued:
        if query.workspace_id not in pool_keys:
            workspace = await db.get(Workspace, query.workspace_id)
            pool_keys[query.workspace_id] = (
                await resolve_pool_key(db, workspace) if workspace is not None else None
            )
        if pool_keys[query.workspace_id] != agent.pool_key:
            continue

        # Claim the row before dispatching, and commit the claim so a concurrent
        # caller sees it. Dispatch is irreversible -- it runs the SQL on an agent --
        # so two callers reaching it for the same query execute a parked
        # `INSERT INTO ... SELECT` twice and duplicate data.
        #
        # The guard is the WHERE clause, not the read above: `agent_id IS NULL`
        # makes the claim atomic on any backend and across replicas, where a lock
        # around the check would only serialize callers sharing one database
        # session. A row someone else took reports rowcount 0 and is skipped.
        claimed = await db.execute(
            sa.update(Query)
            .where(Query.id == query.id, Query.agent_id.is_(None))
            .values(agent_id=agent.id)
        )
        if claimed.rowcount == 0:
            continue
        await db.commit()
        await db.refresh(query)

        try:
            await _assert_still_allowed(db, agent, query, query.on_behalf_of_id)
            # Replay what the requester actually asked for. These were recorded on the
            # row when the run was parked precisely because this dispatch happens
            # outside that request; passing neither meant a parked run silently used the
            # workspace default catalog and the default timeout.
            await dispatch_query(
                db,
                query,
                principal_id=query.user_id,
                active_catalog=query.active_catalog,
                active_schema=query.active_schema,
                **({} if query.timeout_s is None else {"timeout_s": query.timeout_s}),
            )
            bound += 1
            record_compute_wait(query.origin, "bound", query.started_at)
        except AgentNotDispatchable as exc:
            # Known only now, as for a targeted run: the refusal (an agent too old
            # for a chosen schema, a missing extension) is the answer to report.
            logger.warning(
                "Queued query %s refused by agent %s: %s", query.id, agent.id, exc.detail
            )
            record_compute_wait(query.origin, "failed", query.started_at)
            query.status = "failed"
            query.error = exc.detail
            query.finished_at = datetime.now(tz=UTC)
            query.agent_id = None
        except Exception:
            logger.exception("Failed to bind queued query %s to agent %s", query.id, agent.id)
            record_compute_wait(query.origin, "failed", query.started_at)
            query.status = "failed"
            query.error = "dispatch failed after provisioning"
            query.finished_at = datetime.now(tz=UTC)
            # Release the claim: this agent never ran it, so leaving itself recorded
            # would attribute the run to it forever in History and in the agent filter.
            query.agent_id = None
    await db.commit()
    if bound:
        logger.info("Bound %d queued queries to elastic agent %s", bound, agent.id)
    return bound


async def bind_pending_sessions(db: AsyncSession, agent: Agent) -> int:
    """Open SQL sessions parked waiting for this agent to come up.

    A session open cannot park the way a query can — the caller is blocked on it —
    so a session that finds no compute is written ``pending`` with ``agent_id
    NULL`` while compute starts, and this binds it when the agent dials home.

    Two kinds are matched in one pass, by the same two rules the query binders
    already use: a **pool** session (``requested_agent_id IS NULL``) matches when
    the workspace's pool key equals this agent's, and a **targeted** session
    matches when it named this agent. Returns the count opened; per-session
    failure isolation, as in ``bind_queued_work``.
    """
    # Lazy imports break the compute <-> sql_sessions import cycle at module load.
    from api.services.sql_sessions.service import dispatch_open_session

    pending = (
        (
            await db.execute(
                sa.select(SqlSession)
                .where(
                    SqlSession.agent_id.is_(None),
                    SqlSession.status == "pending",
                    sa.or_(
                        SqlSession.requested_agent_id == agent.id,
                        SqlSession.requested_agent_id.is_(None),
                    ),
                )
                .order_by(SqlSession.created_at, SqlSession.id)
            )
        )
        .scalars()
        .all()
    )

    bound = 0
    pool_keys: dict[uuid.UUID, str | None] = {}
    for session in pending:
        # The workspace's catalogs are needed either way: to match a pool session,
        # and to build the open frame's catalog descriptors. `resolve_workspace_catalogs`
        # eager-loads `storage_backend`, which `_catalog_descriptors` reads.
        catalogs = await resolve_workspace_catalogs(db, session.workspace_id)
        if session.requested_agent_id is None:
            if session.workspace_id not in pool_keys:
                workspace = await db.get(Workspace, session.workspace_id)
                pool_keys[session.workspace_id] = (
                    await resolve_pool_key(db, workspace) if workspace is not None else None
                )
            if pool_keys[session.workspace_id] != agent.pool_key:
                continue
        # The open call could not check a targeted session: the agent it named was
        # still starting, and a row that failed while provisioning carries no
        # capabilities. This runs once the agent has reported them, so check now,
        # before claiming, and fail the session with the reason.
        try:
            await _assert_still_allowed(db, agent, session)
            await check_dispatchable(agent, catalogs, for_session=True)
        except AgentNotDispatchable as exc:
            session.status = "failed"
            session.error = exc.code
            session.close_reason = "failed"
            session.closed_at = datetime.now(tz=UTC)
            continue

        # Same atomic claim as the query binders: the WHERE clause is the guard, so
        # two replicas racing this agent's registration cannot open it twice. The
        # claim is committed before dispatch because the agent's SESSION_OPENED ack
        # is applied by the websocket loop in its own DB session, which cannot see
        # a row that has only been flushed.
        claimed = await db.execute(
            sa.update(SqlSession)
            .where(
                SqlSession.id == session.id,
                SqlSession.agent_id.is_(None),
                SqlSession.status == "pending",
            )
            .values(agent_id=agent.id, status="opening", opening_at=datetime.now(tz=UTC))
        )
        if claimed.rowcount == 0:
            continue
        await db.commit()
        await db.refresh(session)

        try:
            if not await dispatch_open_session(db, session, catalogs):
                raise RuntimeError("agent not connected")
            bound += 1
            record_compute_wait("sql_session", "bound", session.created_at)
        except Exception:
            logger.exception("Failed to open pending session %s on agent %s", session.id, agent.id)
            record_compute_wait("sql_session", "failed", session.created_at)
            session.status = "failed"
            session.error = "open dispatch failed after the agent started"
            session.close_reason = "failed"
            session.closed_at = datetime.now(tz=UTC)
            # Release the claim, as bind_queued_work does: this agent never held it.
            session.agent_id = None
    await db.commit()
    if bound:
        logger.info("Opened %d pending sessions on elastic agent %s", bound, agent.id)
    return bound


async def bind_targeted_work(db: AsyncSession, agent: Agent) -> int:
    """Dispatch interactive runs parked waiting for *this* agent to restart.

    The counterpart of ``bind_scheduled_work`` for a run someone submitted by hand
    against an idle-terminated agent: it named that agent, so it cannot be routed
    to whichever pool agent happens to be up, and it waits for this one instead.
    """
    # Lazy import breaks the query <-> compute import cycle at module load.
    from api.services.query import dispatch_query

    parked = _parked_oldest_first(
        db,
        Query.agent_id.is_(None),
        Query.status == "queued",
        Query.requested_agent_id == agent.id,
    )

    bound = 0
    async for query in parked:
        claimed = await db.execute(
            sa.update(Query)
            .where(Query.id == query.id, Query.agent_id.is_(None))
            .values(agent_id=agent.id)
        )
        if claimed.rowcount == 0:
            continue
        await db.commit()
        await db.refresh(query)

        try:
            await _assert_still_allowed(db, agent, query, query.on_behalf_of_id)
            # Replay what the requester asked for, recorded on the row when the run
            # was parked precisely because this dispatch happens outside that request.
            await dispatch_query(
                db,
                query,
                principal_id=query.user_id,
                active_catalog=query.active_catalog,
                active_schema=query.active_schema,
                **({} if query.timeout_s is None else {"timeout_s": query.timeout_s}),
            )
            bound += 1
            record_compute_wait(query.origin, "bound", query.started_at)
        except AgentNotDispatchable as exc:
            # Known only now: a restarted agent advertises nothing until it registers,
            # so the refusal (a missing extension, a runtime that cannot open the
            # catalog) is the answer the requester is waiting for.
            logger.warning(
                "Targeted query %s refused by agent %s: %s", query.id, agent.id, exc.detail
            )
            record_compute_wait(query.origin, "failed", query.started_at)
            query.status = "failed"
            query.error = exc.detail
            query.finished_at = datetime.now(tz=UTC)
            query.agent_id = None
        except Exception:
            logger.exception("Failed to bind targeted query %s to agent %s", query.id, agent.id)
            record_compute_wait(query.origin, "failed", query.started_at)
            query.status = "failed"
            query.error = "dispatch failed after the agent started"
            query.finished_at = datetime.now(tz=UTC)
            query.agent_id = None
    await db.commit()
    if bound:
        logger.info("Bound %d targeted runs to restarted agent %s", bound, agent.id)
    return bound


async def bind_scheduled_work(db: AsyncSession, agent: Agent) -> int:
    """Dispatch scheduled runs parked waiting for *this* agent to start.

    The pool binder above matches on ``pool_key``; this one matches on the agent a
    schedule explicitly names. When the scheduler finds that agent terminated it
    restarts it and parks the run ``queued`` with ``agent_id=NULL``, because a
    scheduled run must go to the agent it was configured for, not to whichever
    pool agent happens to be up.

    ``agent_id IS NULL`` is what distinguishes a parked run from one already
    dispatched to this agent and merely awaiting its ack — both sit at
    ``status="queued"``, so matching on status alone would re-dispatch live work.
    """
    # Lazy import breaks the query <-> compute import cycle at module load.
    from api.services.query import dispatch_query

    parked = _parked_oldest_first(
        db,
        Query.agent_id.is_(None),
        Query.origin == "scheduled",
        Query.status == "queued",
        Query.schedule_id.isnot(None),
    )

    bound = 0
    async for query in parked:
        schedule = await db.get(Schedule, query.schedule_id)
        if schedule is None:
            continue
        target = schedule.agent_id
        if target is None and schedule.saved_query_id is not None:
            saved = await db.get(SavedQuery, schedule.saved_query_id)
            target = saved.default_agent_id if saved is not None else None
        if target is None:
            # The same order the scheduler resolves it by: schedule, saved query,
            # then the workspace default.
            workspace = await db.get(Workspace, schedule.workspace_id)
            target = workspace.default_agent_id if workspace is not None else None
        if target != agent.id:
            continue

        # Same atomic claim as the pool binder: the WHERE clause is the guard, so
        # two replicas racing this agent's registration cannot dispatch twice.
        claimed = await db.execute(
            sa.update(Query)
            .where(Query.id == query.id, Query.agent_id.is_(None))
            .values(agent_id=agent.id)
        )
        if claimed.rowcount == 0:
            continue
        await db.commit()
        await db.refresh(query)

        saved = (
            await db.get(SavedQuery, schedule.saved_query_id) if schedule.saved_query_id else None
        )
        try:
            if saved is not None and not await are_members(
                db, schedule.workspace_id, (saved.updated_by, schedule.created_by)
            ):
                raise AgentNotDispatchable("forbidden", SCHEDULE_PRINCIPAL_LEFT)
            if not await may_run_on(db, schedule.created_by, agent, schedule.workspace_id):
                raise AgentNotDispatchable("agent_forbidden", SCHEDULE_OWNER_LOST_AGENT)
            # Grants are evaluated against the saved query's last editor, matching
            # the scheduler's own dispatch path.
            await dispatch_query(db, query, principal_id=saved.updated_by if saved else None)
            bound += 1
            record_compute_wait(query.origin, "bound", query.started_at)
        except AgentNotDispatchable as exc:
            logger.warning(
                "Scheduled query %s refused by agent %s: %s", query.id, agent.id, exc.detail
            )
            record_compute_wait(query.origin, "failed", query.started_at)
            query.status = "failed"
            query.error = exc.detail
            query.finished_at = datetime.now(tz=UTC)
            query.agent_id = None
        except Exception:
            logger.exception("Failed to bind scheduled query %s to agent %s", query.id, agent.id)
            record_compute_wait(query.origin, "failed", query.started_at)
            query.status = "failed"
            query.error = "dispatch failed after the agent started"
            query.finished_at = datetime.now(tz=UTC)
            query.agent_id = None
    await db.commit()
    if bound:
        logger.info("Bound %d scheduled runs to restarted agent %s", bound, agent.id)
    return bound


async def record_activity(db: AsyncSession, agent_id: uuid.UUID) -> None:
    """Stamp ``last_active_at`` when work is dispatched to an agent, which is what
    keeps the reaper from scaling it in. The caller commits.
    """
    await db.execute(
        sa.update(Agent).where(Agent.id == agent_id).values(last_active_at=datetime.now(tz=UTC))
    )
