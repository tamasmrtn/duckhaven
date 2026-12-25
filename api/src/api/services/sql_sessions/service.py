"""SQL session brokering: dispatch session frames to the pinned agent, apply the
agent's lifecycle acks, and reconcile sessions when an agent disconnects.

Every frame rides the agent-initiated WebSocket (I2 preserved) via
``send_to_agent`` (which forwards cross-replica by the Postgres ``owner_url``), so
a session survives API failover as long as its pinned agent stays connected. The
``sql_sessions`` rows are the state-of-record (I9); the agent's held connection is
ephemeral socket state.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
import sqlglot
from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from api.metrics import record_sql_session_closed, record_sql_session_opened, record_sql_statement
from api.models.agent import Agent
from api.models.catalog import Catalog
from api.models.query import Query
from api.models.sql_session import SqlSession
from api.services import runtimes as runtime_service
from api.services.agent_capabilities import agent_supports_feature
from api.services.agent_dispatch import send_to_agent
from api.services.catalog_refs import ON_DEMAND_ATTACH, dispatch_catalogs, statement_catalogs
from api.services.polaris_access import build_polaris_block
from api.services.session_credentials import build_catalog_attach
from api.services.system_catalog import attach as system_attach
from api.services.system_catalog.authorize import readable_by
from duckhaven_shared.protocol import Frame, FrameType
from duckhaven_shared.system_catalog import KIND_SYSTEM
from duckhaven_shared.telemetry import inject_trace_context

if TYPE_CHECKING:
    from api.services.query import Completion

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer("duckhaven.api")

_TERMINAL = ("closed", "expired", "failed")
# States the open call is still waiting on: `pending` (compute starting, no agent
# bound yet) and `opening` (bound, awaiting the agent's ack).
_WAITING = ("pending", "opening")
# A statement's non-terminal states, the ones a completion wait sits through.
# Mirrors the SQL connector's own `_PENDING`, which drives its poll loop.
_STATEMENT_PENDING = ("queued", "running")
_PENDING_SQL = sa.select(Query.sql).where(
    Query.session_id == sa.bindparam("session_id"), Query.status.in_(_STATEMENT_PENDING)
)


async def _catalog_descriptors(catalogs: list[Catalog]) -> list[dict[str, object]]:
    return [await build_catalog_attach(c) for c in catalogs]


def attach_names(catalogs: list[Catalog]) -> dict[str, str | None]:
    """The names a session ``ATTACH`` may open, each mapped to the slug it must
    be attached as (the statement policy's ``managed_catalogs``).

    A catalog is attached by its slug or its Polaris name. A name that is one
    catalog's slug and another's Polaris name maps to ``None``: attaching it
    would open one catalog under the other's name, so it is refused.
    """
    names: dict[str, str | None] = {}
    for catalog in catalogs:
        for name in {catalog.slug, catalog.polaris_name}:
            if name is None:
                continue
            names[name] = catalog.slug if names.get(name, catalog.slug) == catalog.slug else None
    return names


def staging_prefixes(session: SqlSession, catalogs: list[Catalog]) -> list[str]:
    """The locations a session's statements may read and write files under.

    Both the object-storage staging prefix (COPY / s3:// reads) and its HTTPS form,
    so a staged ``read_parquet('<presigned get_url>')`` is allowed, while arbitrary
    local-FS and external URLs still reject.
    """
    from api.services import session_credentials, staging_presign

    prefixes = session_credentials.staging_prefixes(session.staging_uri)
    active = next((c for c in catalogs if c.slug == session.active_catalog), None)
    if active is not None:
        prefixes = prefixes + staging_presign.staging_read_prefixes(active, session.id)
    return prefixes


async def name_context(
    db: AsyncSession, session: SqlSession, default_catalog: str
) -> tuple[str, str] | None:
    """The ``(catalog, schema)`` the session's next statement resolves unqualified
    names in, or ``None`` when that is not known.

    Read from the context the agent reported after the last statement finished.
    It is unknown while a statement that can move it is still queued or running
    (the next statement runs after it on the same connection), after a
    ``SET search_path`` (the report names only the path's first entry), and after
    a context move the agent did not report. Callers lock the session row first,
    so a concurrent submit cannot slip in between this read and the dispatch.
    """
    from api.services.grants import context_after
    from api.services.workspace import DEFAULT_SCHEMA

    state = session.cache_state
    if state is None:
        context: tuple[str, str] | None = (
            session.active_catalog or default_catalog,
            DEFAULT_SCHEMA,
        )
    elif state.get("search_path") or not state.get("catalog") or not state.get("schema"):
        return None
    else:
        context = (state["catalog"], state["schema"])

    in_flight = (await db.scalars(_PENDING_SQL, {"session_id": session.id})).all()
    for sql in in_flight:
        try:
            statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
        except Exception:  # noqa: BLE001 - unparseable: it may move the context
            return None
        probe = context
        for stmt in statements:
            probe = context_after(stmt, probe)
        if probe != context:
            return None
    return context


async def dispatch_open_session(
    db: AsyncSession, session: SqlSession, catalogs: list[Catalog]
) -> bool:
    """Instruct the pinned agent to open + attach a held connection for a session.

    Carries the workspace's Polaris login, which the agent builds its iceberg
    SECRET from.

    Raises ``AgentNotDispatchable`` if the agent may not hold this session — the
    same check every query dispatch passes, plus a configuration lock that must
    really apply, since a session runs under a relaxed statement policy."""
    agent = await db.get(Agent, session.agent_id)
    await runtime_service.check_dispatchable(agent, catalogs, for_session=True)
    polaris = await build_polaris_block(db, session.workspace_id, catalogs)
    # Committed now: the open call re-reads the row while it waits for the ack.
    session.runtime_id = runtime_service.runtime_id_of(agent)
    await db.commit()
    # An agent that attaches on demand opens with the active catalog alone; each
    # statement brings the others it names (see `dispatch_exec_statement`).
    active = [c for c in catalogs if c.slug == session.active_catalog]
    fields = await dispatch_catalogs(agent, catalogs, active)
    if "preload" in fields and await _may_attach_system_catalog(db, session, agent):
        # Its extension must be loaded before the sandbox is locked, for a
        # statement to attach it later. The catalog itself only ever comes with
        # a statement that reads it.
        kinds = fields["preload"]["catalog_kinds"]
        fields["preload"]["catalog_kinds"] = sorted({*kinds, KIND_SYSTEM})
    payload: dict[str, object] = {
        "session_id": str(session.id),
        "active_catalog": session.active_catalog,
        **fields,
        "polaris": polaris,
    }
    with _tracer.start_as_current_span(
        "open_session",
        kind=trace.SpanKind.PRODUCER,
        attributes={
            "duckhaven.session_id": str(session.id),
            "duckhaven.agent_id": str(session.agent_id),
            "duckhaven.runtime": session.runtime_id or "",
        },
    ):
        frame = Frame(
            type=FrameType.OPEN_SESSION, payload=payload, trace_context=inject_trace_context()
        )
        return await send_to_agent(db, session.agent_id, frame.model_dump_json())


async def assert_may_attach(
    db: AsyncSession, session: SqlSession, sql: str, catalogs: list[Catalog]
) -> None:
    """Raise ``AgentNotDispatchable`` if the agent may not attach a catalog ``sql``
    names. The session may be older than the catalog."""
    agent = await db.get(Agent, session.agent_id)
    if agent is not None:
        named = statement_catalogs(sql, catalogs, session.active_catalog)
        await runtime_service.check_ducklake_formats(agent, named)


async def dispatch_exec_statement(
    db: AsyncSession,
    session: SqlSession,
    query: Query,
    timeout_s: float,
    catalogs: list[Catalog],
    *,
    system: dict[str, object] | None = None,
) -> bool:
    """Run one statement on the session's held connection. Completion comes back as
    an ordinary QUERY_DONE keyed by ``query.id`` (handled by query.handle_agent_frame).

    ``catalogs`` is the workspace's. For an agent that attaches on demand the
    frame carries the ones the statement names, every time: the agent skips those
    the session already has, so nothing here tracks what it has attached.
    ``system`` is the system catalog's descriptor, for a statement that reads it."""
    payload: dict[str, object] = {
        "session_id": str(session.id),
        "query_id": str(query.id),
        "sql": query.sql,
        "timeout_s": timeout_s,
    }
    agent = await db.get(Agent, session.agent_id)
    if agent_supports_feature(agent.capabilities if agent else None, ON_DEMAND_ATTACH):
        named = statement_catalogs(query.sql, catalogs, session.active_catalog)
        payload["catalogs"] = await _catalog_descriptors(named)
        if system is not None:
            payload["catalogs"].append(system)
        # The session may have opened before the workspace had an Iceberg catalog,
        # and one may have been attached or migrated since.
        try:
            payload["polaris"] = await build_polaris_block(db, session.workspace_id, catalogs)
        except runtime_service.AgentNotDispatchable:
            pass  # A statement that needs it fails with the agent's own error.
    with _tracer.start_as_current_span(
        "exec_statement",
        kind=trace.SpanKind.PRODUCER,
        attributes={
            "duckhaven.session_id": str(session.id),
            "duckhaven.statement_id": str(query.id),
        },
    ):
        frame = Frame(
            type=FrameType.EXEC_STATEMENT, payload=payload, trace_context=inject_trace_context()
        )
        return await send_to_agent(db, session.agent_id, frame.model_dump_json())


async def _may_attach_system_catalog(
    db: AsyncSession, session: SqlSession, agent: Agent | None
) -> bool:
    """Whether a statement in ``session`` could attach the system catalog."""
    return (
        system_attach.is_available()
        and system_attach.agent_can_attach(agent)
        and bool(await readable_by(db, session.user_id))
    )


async def dispatch_close_session(
    db: AsyncSession, agent_id: uuid.UUID, session_id: uuid.UUID
) -> bool:
    with _tracer.start_as_current_span(
        "close_session",
        kind=trace.SpanKind.PRODUCER,
        attributes={"duckhaven.session_id": str(session_id)},
    ):
        frame = Frame(
            type=FrameType.CLOSE_SESSION,
            payload={"session_id": str(session_id)},
            trace_context=inject_trace_context(),
        )
        return await send_to_agent(db, agent_id, frame.model_dump_json())


_IN_FLIGHT = ("queued", "running")


async def fail_inflight_statements(
    db: AsyncSession, session_ids: list[uuid.UUID], error: str
) -> int:
    """Resolve the statements still in flight on sessions that just went terminal.

    A session's statements can only run on its agent's held connection, so once the
    session is gone they never will. Without this they stay ``queued`` forever and
    every client polls one until its own deadline (#156). Returns the row count;
    the caller commits.

    A request here waiting on one of them is woken once that commit lands, as a
    QUERY_DONE would wake it: its wait polls only as a backstop, and an agent
    that disconnected mid-statement would otherwise be reported that much later.
    """
    from api.services.query import signal_completion

    if not session_ids:
        return 0
    result = await db.execute(
        sa.update(Query)
        .where(
            Query.session_id.in_(session_ids),
            Query.origin == "session",
            Query.status.in_(_IN_FLIGHT),
        )
        .values(status="failed", error=error, finished_at=datetime.now(tz=UTC))
        .returning(Query.id)
    )
    failed = list(result.scalars())

    def wake(_session) -> None:
        for query_id in failed:
            signal_completion(query_id)

    if failed:
        sa.event.listen(db.sync_session, "after_commit", wake, once=True)
    count = len(failed)
    for _ in range(max(0, count)):
        record_sql_statement("failed")
    return count


async def handle_statement_ack(db: AsyncSession, frame: Frame, *, agent_id: uuid.UUID) -> None:
    """Apply an agent's STATEMENT_ACK receipt: the statement reached the agent.

    Only ``queued`` -> ``running``, and only for a statement dispatched to
    ``agent_id``, the agent the frame came from. A fast statement's QUERY_DONE can
    beat its own ack (both are sent by the agent but applied by separate DB
    sessions), so an already-terminal row is left alone rather than resurrected.
    One conditional update rather than a read and a write: it runs for every
    statement.
    """
    await db.execute(
        sa.update(Query)
        .where(
            Query.id == uuid.UUID(frame.payload["query_id"]),
            Query.agent_id == agent_id,
            Query.status == "queued",
        )
        .values(status="running")
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def handle_session_frame(db: AsyncSession, frame: Frame, *, agent_id: uuid.UUID) -> None:
    """Apply an agent's SESSION_OPENED / SESSION_CLOSED lifecycle ack to the row.

    Only for a session pinned to ``agent_id``, the agent the frame came from.
    """
    session_id = uuid.UUID(frame.payload["session_id"])
    session = await db.get(SqlSession, session_id)
    if session is None:
        return
    if session.agent_id != agent_id:
        logger.warning(
            "Ignored %s for %s from agent %s: not its session", frame.type, session_id, agent_id
        )
        return
    now = datetime.now(tz=UTC)

    if frame.type == FrameType.SESSION_OPENED:
        if frame.payload.get("status") == "open" and session.status == "opening":
            session.status = "open"
            session.opened_at = now
            session.last_active_at = now
            record_sql_session_opened()
        elif frame.payload.get("status") == "open":
            # A successful open for a row we already gave up on (reaped at the
            # opening deadline, or failed with the agent). The agent is holding a
            # connection and an admission slot for a session nobody will ever use,
            # so tell it to drop them — without this it keeps both until it restarts.
            agent_id, session_id = session.agent_id, session.id
            await db.commit()
            if agent_id is not None:
                with contextlib.suppress(Exception):
                    await dispatch_close_session(db, agent_id, session_id)
            return
        elif session.status not in _TERMINAL:
            session.status = "failed"
            session.error = frame.payload.get("error")
            session.close_reason = "failed"
            session.closed_at = now
            record_sql_session_closed("failed")
    elif frame.type == FrameType.SESSION_CLOSED:
        if session.status == "closing":
            session.status = "closed"
            session.close_reason = "client"
            session.closed_at = now
            record_sql_session_closed("client")
        elif session.status not in _TERMINAL:
            session.status = "closed"
            session.closed_at = now
            # The agent self-reaped an orphaned held session (lease expiry); count it
            # under the reason it reports so the backstop is observable.
            reason = frame.payload.get("reason")
            if reason:
                session.close_reason = reason
                record_sql_session_closed(reason)
        # The held connection is gone either way, so nothing still queued on this
        # session can ever run.
        await fail_inflight_statements(db, [session.id], "session closed")
    await db.commit()


async def fail_sessions_for_agent(db: AsyncSession, agent_id: uuid.UUID) -> None:
    """Fail every non-terminal session pinned to an agent that just disconnected.

    Postgres is the state-of-record: the agent's held connections are gone (or will
    be dropped on its reconnect), so the sessions cannot continue. The next
    statement on such a session returns 409; the client reopens. Their in-flight
    statements are resolved too — they were running on the connections that just
    died.

    Deliberately matches on ``agent_id`` only, so a ``pending`` session (no agent
    yet) survives: it is waiting on *compute*, not on this socket, and another
    agent coming up for the pool can still open it. The provisioning deadline
    bounds it instead (``compute.reaper._fail_stranded_pending``)."""
    now = datetime.now(tz=UTC)
    result = await db.execute(
        sa.update(SqlSession)
        .where(
            SqlSession.agent_id == agent_id,
            SqlSession.status.in_(["opening", "open", "closing"]),
        )
        .values(
            status="failed",
            error="agent disconnected",
            close_reason="agent_disconnect",
            closed_at=now,
        )
        .returning(SqlSession.id)
    )
    session_ids = list(result.scalars().all())
    await fail_inflight_statements(db, session_ids, "agent disconnected")
    await db.commit()
    for _ in range(len(session_ids)):
        record_sql_session_closed("agent_disconnect")


def used_by(user_id: uuid.UUID) -> sa.ColumnElement[bool]:
    """A filter for the sessions ``user_id`` opened, or that ran something for them
    (``services.delegation``)."""
    return sa.or_(
        SqlSession.user_id == user_id,
        sa.exists().where(Query.session_id == SqlSession.id, Query.on_behalf_of_id == user_id),
    )


async def close_revoked_sessions(db: AsyncSession, *where: sa.ColumnElement[bool]) -> int:
    """Close the live sessions matching ``where``, because access they were opened
    with was withdrawn. Commits, and returns how many.

    A session keeps what it built while it had that access (attached catalogs, temp
    tables, views), which no check on a later statement can see into.

    Call it after committing the withdrawal. A statement holds its session's row from
    its access check until it commits, so one checked before the withdrawal is waited
    for here and failed with the session, and one checked after it is refused.
    """
    result = await db.execute(
        sa.update(SqlSession)
        .where(*where, SqlSession.status.in_(("pending", "opening", "open")))
        .values(
            status="closed",
            error="access revoked",
            close_reason="access_revoked",
            closed_at=datetime.now(tz=UTC),
        )
        .returning(SqlSession.id, SqlSession.agent_id)
    )
    closed = [(row.id, row.agent_id) for row in result]
    await fail_inflight_statements(
        db, [session_id for session_id, _ in closed], "session closed: access revoked"
    )
    await db.commit()
    for session_id, agent_id in closed:
        record_sql_session_closed("access_revoked")
        if agent_id is not None:
            # Best effort: the row already refuses statements, and the agent's own
            # timeouts drop a connection it was never told to close.
            with contextlib.suppress(Exception):
                await dispatch_close_session(db, agent_id, session_id)
    return len(closed)


async def await_session_open(
    db: AsyncSession,
    session: SqlSession,
    timeout_s: float,
    poll_interval_s: float = 0.1,
    poll_max_s: float = 1.0,
) -> SqlSession:
    """Block until the session stops waiting: on an agent to start (``pending``) or
    on that agent's SESSION_OPENED ack (``opening``).

    Both transitions are applied by another DB session — the registration binder
    and the WebSocket handler respectively — so we poll this session's view
    (mirrors ``run_sync_query``). On timeout the row is left where it was and the
    caller decides what to do with it.

    The transaction is rolled back before each sleep so the pooled connection is
    returned between polls. Holding it would pin one of ``db_pool_size +
    db_max_overflow`` connections idle-in-transaction for the whole wait, and a
    cold start is exactly when many clients wait at once (a `dbt run` opens one
    session per thread). The interval backs off for the same reason: a long wait
    should not cost hundreds of round trips.
    """
    deadline = asyncio.get_event_loop().time() + timeout_s
    interval = poll_interval_s
    while asyncio.get_event_loop().time() < deadline:
        await db.rollback()
        await asyncio.sleep(interval)
        interval = min(poll_max_s, interval * 1.5)
        await db.refresh(session)
        if session.status not in _WAITING:
            break
    return session


async def await_query_done(
    db: AsyncSession,
    query: Query,
    timeout_s: float,
    poll_interval_s: float = 0.05,
    poll_max_s: float = 0.5,
    done: Completion | None = None,
) -> Query:
    """Block until the statement reaches a terminal state, or ``timeout_s`` runs out.

    The sibling of :func:`await_session_open`, for the other thing a client would
    otherwise sit and poll for. On timeout the row is left alone and the caller
    hands it back for the client to poll — a statement is never cancelled for
    outliving a wait.

    **Woken by the completion event, not by the poll.** QUERY_DONE arrives on the
    agent's WebSocket, so this process already learns of completion the moment it
    happens; ``query.completion_waiter`` turns that into an event and each sleep
    below ends early on it. Polling alone would have been a mistake worth naming:
    the first cut of this did exactly that, and a benchmark showed statement wall
    times quantised onto *this* function's backoff grid — the same staircase the
    wait exists to remove, moved from the client to the server and, for a statement
    landing just past a step, worse than before.

    The poll remains as the backstop for the case the event cannot cover: the
    agent's socket owned by another replica, or a statement failed by the reaper
    rather than by the agent. It backs off because in those cases it may run for
    the whole budget.

    ``await_session_open``'s connection discipline applies and matters more here,
    since this waits on every statement rather than only a cold start: the
    transaction is rolled back before each sleep so the pooled connection goes back
    for the duration. Holding it would cap concurrent statements at ``db_pool_size
    + db_max_overflow`` and deadlock a `dbt run` with more threads than that.

    ``done`` is a :func:`~api.services.query.completion_waiter` the caller entered
    before dispatching the statement. It has seen every completion since, so the
    wait starts without reading the row back: the caller has just committed it as
    queued, and that read was a transaction on every statement for nothing. Nor
    is the row read once the wait is woken by a QUERY_DONE handled here: the
    handler passes the terminal row it committed.
    """
    from api.services.query import completion_waiter

    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout_s
    interval = poll_interval_s
    known_pending = done is not None
    waiter = contextlib.nullcontext(done) if done is not None else completion_waiter(query.id)
    with waiter as done:
        while True:
            if done.is_set() and done.row is not None:
                # The QUERY_DONE handler here passed the terminal row it committed:
                # take it rather than read it back.
                for key, value in done.row.items():
                    set_committed_value(query, key, value)
                break
            if not known_pending:
                await db.refresh(query)
                if query.status not in _STATEMENT_PENDING:
                    break
            known_pending = False
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            # After the read, not before it: `refresh` opens a transaction, and
            # leaving it open across the wait is what pins the pooled connection.
            await db.rollback()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(done.wait(), timeout=min(interval, remaining))
            interval = min(poll_max_s, interval * 1.5)
    return query
