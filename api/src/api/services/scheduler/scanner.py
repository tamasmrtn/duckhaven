"""The job scheduler: a periodic, leader-elected driver that runs schedules.

Each tick it finds due ``Schedule`` rows and dispatches each through the existing
query-dispatch fabric — it is a *new caller* of that path, not a second execution
engine. It does not wait for results: runs stream back as ``QUERY_DONE`` frames and
are recorded on the ``queries`` row by the agent websocket handler.

Generic by design: ``Schedule.job_type`` discriminates the work and
``_dispatch_schedule`` is the seam that routes each type to its handler. v1
implements only ``"saved_query"``. Coordination mirrors the maintenance scanner: a
Postgres advisory lock elects one leader per tick, so it is safe to run on every
replica.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.config import settings
from api.models.agent import Agent
from api.models.query import Query, SavedQuery, Schedule
from api.models.workspace import Workspace
from api.services.agent_access import tier_at_least, tier_for_principal
from api.services.agent_dispatch import is_agent_connected
from api.services.compute import service as compute_service
from api.services.query import dispatch_query, pick_agent_for
from api.services.result_cache import service as result_cache
from api.services.runtimes import RuntimeRetired
from api.services.scheduler.cron import next_run
from api.services.sql_guard import SQLNotAllowed, assert_allowed
from api.services.workspace import (
    DEFAULT_SCHEMA,
    are_members,
    get_default_catalog,
    resolve_workspace_catalogs,
)

logger = logging.getLogger(__name__)

# Cluster-wide advisory-lock key electing the single scheduler leader each tick.
# Arbitrary constant ('dhsq'); only its uniqueness against other advisory locks in
# this database matters (distinct from the maintenance scanner's 0x64687363).
_SCHEDULER_LOCK_KEY = 0x64687371

_TERMINAL = {"done", "failed", "cancelled"}


async def run_cycle(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    now: datetime | None = None,
    polaris: Any = None,
) -> dict[str, Any]:
    """Run one scheduler cycle: dispatch every schedule whose next run is due.

    ``polaris`` lets a run be answered from the result cache when its Iceberg
    tables are unchanged; without it an Iceberg-reading run simply executes."""
    now = now or datetime.now(tz=UTC)
    async with session_factory() as db:
        due = (
            (
                await db.execute(
                    sa.select(Schedule).where(
                        Schedule.enabled.is_(True),
                        Schedule.next_run_at.isnot(None),
                        Schedule.next_run_at <= now,
                    )
                )
            )
            .scalars()
            .all()
        )
        dispatched = 0
        skipped = 0
        for schedule in due:
            if await _dispatch_schedule(db, schedule, now, polaris):
                dispatched += 1
            else:
                skipped += 1
        await db.commit()
        return {"status": "ran", "due": len(due), "dispatched": dispatched, "skipped": skipped}


async def _dispatch_schedule(
    db: AsyncSession, schedule: Schedule, now: datetime, polaris: Any = None
) -> bool:
    """Dispatch one schedule. Returns True if a run was started, False if skipped.

    Always advances ``next_run_at`` so a slow or skipped tick never causes a
    backlog — there is no backfill.
    """
    advance = next_run(schedule.cron, now)

    # Skip-if-running: never start a new run while the previous one is in flight.
    if schedule.last_run_query_id is not None:
        prev = await db.get(Query, schedule.last_run_query_id)
        if prev is not None and prev.status not in _TERMINAL:
            schedule.next_run_at = advance
            logger.info("Scheduled run skipped (previous still running): schedule=%s", schedule.id)
            return False

    if schedule.job_type == "saved_query":
        query = await _run_saved_query(db, schedule, now, polaris)
    else:
        logger.warning(
            "Unknown schedule job_type %r; skipping schedule=%s", schedule.job_type, schedule.id
        )
        schedule.next_run_at = advance
        return False

    if query is None:
        schedule.next_run_at = advance
        return False

    schedule.last_run_at = now
    schedule.last_run_query_id = query.id
    schedule.next_run_at = advance
    logger.info(
        "Scheduled run: schedule=%s query=%s agent=%s status=%s",
        schedule.id,
        query.id,
        query.agent_id,
        query.status,
    )
    return True


@dataclass(frozen=True)
class _Resolution:
    """What `_resolve_agent` decided for one run.

    Exactly one of the three is meaningful: an ``agent`` to dispatch to now,
    ``starting`` when an elastic agent is being provisioned and the run should park,
    or an ``error`` to record the run as failed with.
    """

    agent: Agent | None = None
    error: str | None = None
    starting: bool = False


async def _run_saved_query(
    db: AsyncSession, schedule: Schedule, now: datetime, polaris: Any = None
) -> Query | None:
    """Run the schedule's saved query verbatim, recorded as origin="scheduled".

    Returns the created ``Query`` (so the caller can stamp the schedule), or None
    if the target saved query no longer exists.

    The result cache is asked first, before an agent is resolved: a run whose
    tables have not changed since the last identical run is answered without
    starting compute, which for an elastic agent torn down between runs is the
    whole cost of the run.
    """
    saved = await db.get(SavedQuery, schedule.saved_query_id) if schedule.saved_query_id else None
    # Only a saved query of the schedule's own workspace runs under its grants.
    if saved is None or saved.workspace_id != schedule.workspace_id:
        logger.warning("Schedule %s has no saved query in its workspace; skipping", schedule.id)
        return None
    workspace = await db.get(Workspace, schedule.workspace_id)

    refused = await _refusal(db, schedule, saved)
    if refused is not None:
        query = Query(
            workspace_id=schedule.workspace_id,
            user_id=None,
            sql=saved.sql,
            status="failed",
            error=refused,
            finished_at=now,
            origin="scheduled",
            schedule_id=schedule.id,
        )
        db.add(query)
        saved.last_run_at = now
        # Assigns the id the caller records as the schedule's last run.
        await db.flush()
        return query

    cache = await _cache_lookup(db, schedule, saved, workspace, polaris)
    if cache.hit:
        query = Query(
            workspace_id=schedule.workspace_id,
            user_id=None,
            sql=saved.sql,
            origin="scheduled",
            schedule_id=schedule.id,
        )
        try:
            await result_cache.serve_hit(
                db,
                cache,
                query,
                principal_id=saved.updated_by,
                catalogs=await resolve_workspace_catalogs(db, schedule.workspace_id),
                polaris=polaris,
            )
        except ValueError as exc:  # GrantDenied: recorded like a refused dispatch
            query.status = "failed"
            query.error = str(exc)
            query.finished_at = now
            db.add(query)
        saved.last_run_at = now
        return query

    resolved = await _resolve_agent(db, schedule, saved, workspace)
    agent = resolved.agent

    query = Query(
        workspace_id=schedule.workspace_id,
        agent_id=agent.id if agent is not None else None,
        user_id=None,
        sql=saved.sql,
        status="queued",
        origin="scheduled",
        schedule_id=schedule.id,
    )
    cache.stamp(query)
    db.add(query)
    await db.flush()

    if resolved.starting:
        # The agent is being provisioned. Leave the run parked `queued` with no
        # agent; `bind_scheduled_work` dispatches it when the agent dials home,
        # and the reaper fails it if that never happens. Same shape as an elastic
        # pool run parked during a cold start.
        logger.info("Schedule %s parked pending agent start: query=%s", schedule.id, query.id)
    elif agent is None:
        query.status = "failed"
        query.error = resolved.error
        query.finished_at = now
    else:
        try:
            # Scheduled runs have no caller (user_id=None for audit); grants are
            # evaluated against whoever last edited the saved query's SQL, so a
            # writer cannot borrow the creator's grants by rewriting it.
            await dispatch_query(db, query, principal_id=saved.updated_by)
        except ValueError as exc:
            # Fail fast like a manual dispatch: the run is recorded as failed and
            # surfaces in History / the run list. One bad schedule never blocks
            # the rest of the cycle.
            query.status = "failed"
            query.error = str(exc)
            query.finished_at = now

    saved.last_run_at = now
    return query


async def _refusal(db: AsyncSession, schedule: Schedule, saved: SavedQuery) -> str | None:
    """Why this run may not happen at all, or None. Asked on every fire, before the
    result cache: the SQL and the people behind it can change after the schedule is
    made."""
    # A worksheet's SQL passes `sql_guard` before anything else, and a schedule must
    # not be a way round it.
    try:
        assert_allowed(saved.sql)
    except SQLNotAllowed as exc:
        return str(exc)
    # The run uses the data grants of whoever last edited the SQL and the agent access
    # of whoever made the schedule, so both must still belong to the workspace.
    if not await are_members(db, schedule.workspace_id, (saved.updated_by, schedule.created_by)):
        return compute_service.SCHEDULE_PRINCIPAL_LEFT
    return None


async def _cache_lookup(
    db: AsyncSession,
    schedule: Schedule,
    saved: SavedQuery,
    workspace: Workspace | None,
    polaris: Any,
) -> result_cache.Lookup:
    """Whether the result cache can answer this run, keyed in the context of the
    agent the run would use: the named one, or the one auto-pick would choose.
    Read without side effects -- unlike ``_resolve_agent``, which may start one."""
    if workspace is None:
        return result_cache.Lookup(status=result_cache.BYPASS, detail="no_workspace")
    catalogs = await resolve_workspace_catalogs(db, workspace.id)
    if not catalogs:
        return result_cache.Lookup(status=result_cache.BYPASS, detail="no_catalogs")
    named = schedule.agent_id or saved.default_agent_id or workspace.default_agent_id
    # Auto-pick is scoped to the schedule's owner, as the run itself is, so the cache
    # context is the agent the run would really use.
    agent = (
        await db.get(Agent, named)
        if named is not None
        else await pick_agent_for(db, workspace, principal_id=schedule.created_by)
    )
    default = await get_default_catalog(db, workspace.id)
    context = result_cache.context_for(
        agent,
        current_catalog=default.slug if default is not None else catalogs[0].slug,
        current_schema=DEFAULT_SCHEMA,
    )
    return await result_cache.lookup(
        db,
        workspace=workspace,
        catalogs=catalogs,
        sql=saved.sql,
        origin="scheduled",
        use_cache=True,
        context=context,
        polaris=polaris,
    )


async def _resolve_agent(
    db: AsyncSession, schedule: Schedule, saved: SavedQuery, workspace: Workspace | None
) -> _Resolution:
    """Resolve the agent for a scheduled run.

    Order: the schedule's explicit ``agent_id`` → the saved query's
    ``default_agent_id`` → the workspace's default compute → auto-pick a compatible
    connected agent. Auto-pick is reached only when none of the three is set; a
    workspace default that cannot run is an error, not a reason to pick another.

    An explicit choice that is offline is *not* silently re-picked. What happens
    instead depends on where the agent is in its lifecycle:

    - An agent that is ``terminated`` or ``failed`` is re-provisioned, and the run
      parks ``queued`` until it dials home. Failing instead would make an
      idle-terminated agent permanently unusable for unattended work: the reaper
      tears it down between runs precisely because nothing is using it, so every
      subsequent run would fail on the consequence of the previous one succeeding.
    - An agent that is ``provisioning`` is already starting: the run parks and binds
      when it registers.
    - An agent that is merely disconnected while still ``running`` is not
      restartable and fails the run; ``restart_elastic_agent`` only acts on a
      torn-down instance.

    Whichever branch wins, the agent must still be usable by ``schedule.created_by``
    — the person who chose it. Access is re-evaluated here, on every fire, rather
    than snapshotted when the schedule was created: an ACL you cannot revoke is not
    an ACL, and someone who leaves the team would otherwise keep running work on the
    agent forever. This is the same shape as the catalog-grant check
    ``_run_saved_query`` already makes against the saved query's creator.

    A revoked schedule is *not* disabled and *not* silently re-routed to some other
    agent the owner can use — either would reinterpret an operator's explicit
    compute choice. Its runs fail with the reason below, which surfaces in History
    and the runs feed, and re-granting resumes it with no further action.
    """
    owner_id = schedule.created_by
    workspace_default = workspace.default_agent_id if workspace is not None else None
    for chosen in (schedule.agent_id, saved.default_agent_id, workspace_default):
        if chosen is None:
            continue
        agent = await db.get(Agent, chosen)
        if agent is None:
            return _Resolution(error="Configured agent no longer exists")
        if not tier_at_least(
            await tier_for_principal(db, owner_id, agent, workspace=workspace), "use"
        ):
            return _Resolution(error=compute_service.SCHEDULE_OWNER_LOST_AGENT)
        if await is_agent_connected(db, chosen):
            return _Resolution(agent=agent)
        if agent.lifecycle in ("terminated", "failed"):
            try:
                started = await compute_service.restart_elastic_agent(db, agent)
            except RuntimeRetired as exc:
                return _Resolution(error=str(exc))
            if started is None:
                return _Resolution(error="Could not start the configured agent")
            logger.info("Schedule %s starting terminated agent %s", schedule.id, agent.id)
            return _Resolution(starting=True)
        if agent.lifecycle == "provisioning":
            # Someone else began the start: park the run and let it bind on registration.
            return _Resolution(starting=True)
        return _Resolution(error="Configured agent is not connected")

    if workspace is None:
        return _Resolution(error="Workspace missing for schedule")
    # Scoped to the owner, or auto-select would route around a revoked grant.
    agent = await pick_agent_for(db, workspace, principal_id=owner_id)
    if agent is None:
        return _Resolution(error="No accessible connected agent available")
    return _Resolution(agent=agent)


@contextlib.asynccontextmanager
async def scheduler_leadership(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[bool]:
    """Yield ``True`` iff this replica holds the cluster-wide scheduler lock.

    Mirrors the maintenance scanner's ``scan_leadership``: a Postgres session-level
    advisory lock ensures exactly one replica runs a cycle per tick. On backends
    without advisory locks (SQLite under tests) leadership is always granted.
    """
    async with session_factory() as db:
        if db.bind.dialect.name != "postgresql":
            yield True
            return
        got = bool(
            (
                await db.execute(
                    sa.text("SELECT pg_try_advisory_lock(:k)"), {"k": _SCHEDULER_LOCK_KEY}
                )
            ).scalar()
        )
        try:
            yield got
        finally:
            if got:
                await db.execute(
                    sa.text("SELECT pg_advisory_unlock(:k)"), {"k": _SCHEDULER_LOCK_KEY}
                )
                await db.commit()


async def run_tick(
    session_factory: async_sessionmaker[AsyncSession], polaris: Any = None
) -> dict[str, Any]:
    """One scheduler tick: run a cycle only if this replica wins leadership."""
    async with scheduler_leadership(session_factory) as is_leader:
        if not is_leader:
            return {"status": "standby"}
        return await run_cycle(session_factory, polaris=polaris)


async def scheduler_loop(
    session_factory: async_sessionmaker[AsyncSession], polaris: Any = None
) -> None:
    """Background loop: wake on a fixed tick and dispatch due schedules.

    Each cycle is wrapped so one bad run never kills the loop. Leadership is elected
    per tick, so it is safe to run this loop on every replica.
    """
    logger.info("Scheduler started (tick %.0fs)", settings.scheduler_tick_s)
    while True:
        try:
            result = await run_tick(session_factory, polaris)
            if result.get("status") == "ran" and result.get("dispatched"):
                logger.info("Scheduler cycle: %s", result)
        except Exception as exc:  # noqa: BLE001 - the loop must survive any cycle failure
            logger.exception("Scheduler cycle failed: %s", exc)
        await asyncio.sleep(settings.scheduler_tick_s)
