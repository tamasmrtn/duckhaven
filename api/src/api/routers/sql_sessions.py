"""SQL session endpoints (the dbt/dlt front door).

A client opens a session (bound to one agent), runs many statements against its
persistent DuckDB connection, then closes it. Every call is a PAT/session
authenticated API call (I10) that the API brokers to the agent over the
agent-initiated socket (I2). The whole surface is gated on
``settings.sql_sessions_enabled`` (off by default) so the relaxed statement policy
is only reachable on a deployment the operator has hardened.

Statements are ordinary ``queries`` rows (``origin="session"``); poll and fetch
them through the existing ``GET /queries/{id}`` (+ ``/rows``).
"""

import asyncio
import contextlib
import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response, status
from fastapi import Query as QueryParam
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import settings
from api.deps import get_current_user, get_db, get_polaris_client
from api.metrics import (
    record_sql_session_closed,
    record_statement_inline,
    record_statement_policy_rejection,
)
from api.models.agent import Agent
from api.models.query import Query
from api.models.sql_session import SqlSession
from api.models.user import User
from api.schemas.page import Page
from api.schemas.query import QueryOut
from api.schemas.sql_session import (
    SqlSessionCreate,
    SqlSessionOut,
    SqlSessionSummaryOut,
    SqlStatementCreate,
    StagedFileOut,
    StagingFilesCreate,
    StagingFilesOut,
)
from api.services import query as query_service
from api.services import result_stream, session_credentials, sql_params, staging_presign
from api.services import statement_policy as policy
from api.services.agent_access import assert_agent_use, may_run_on
from api.services.agent_dispatch import is_agent_connected
from api.services.agent_registry import registry
from api.services.compute import service as compute_service
from api.services.grants import GrantDenied, assert_query_access
from api.services.migration.service import workspace_has_active_migration
from api.services.paging import paginate
from api.services.permissions import Permission
from api.services.polaris import PolarisClient
from api.services.query import Placement, compute_unavailable_error, resolve_compute
from api.services.query_errors import queries_out
from api.services.rbac import has_permission
from api.services.result_cache import service as result_cache
from api.services.result_cache import session as session_cache
from api.services.runtimes import (
    AgentNotDispatchable,
    RuntimeRetired,
    assert_restartable,
    check_dispatchable,
)
from api.services.sql_classify import classify_parsed
from api.services.sql_guard import is_read_only
from api.services.sql_sessions import service as session_service
from api.services.sql_sessions.client_info import parse_user_agent
from api.services.system_catalog import attach as system_attach
from api.services.system_catalog.authorize import reads_system_catalog
from api.services.workspace import (
    assert_workspace_member,
    get_default_catalog,
    get_workspace,
    resolve_catalog,
    resolve_workspace_catalogs,
)

router = APIRouter()

# How soon a statement wait first re-reads the row. Its agent's socket on another
# replica means the completion event cannot fire here and the read is the only
# signal; on this replica the event does, and the read is just the backstop.
_REMOTE_POLL_S = 0.05
_BACKSTOP_POLL_S = 0.5

logger = logging.getLogger(__name__)


def _require_enabled() -> None:
    if not settings.sql_sessions_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="SQL sessions are not enabled"
        )


async def _load_session(
    db: AsyncSession, session_id: uuid.UUID, user: User, *, for_update: bool = False
) -> SqlSession:
    session = await db.get(SqlSession, session_id, with_for_update=for_update)
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    await assert_workspace_member(db, session.workspace_id, user.id)
    return session


def _assert_owner(session: SqlSession, user: User) -> None:
    """403 unless ``user`` opened ``session``.

    Every member may read a session, as they may read query history, but only its
    owner may act through it: a statement runs, and is authorized and recorded, as
    the session's owner, so letting another member submit one would let them act
    with the owner's grants under the owner's name.
    """
    if session.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the member who opened this session can use it.",
        )


def _is_restartable_elastic(agent: Agent) -> bool:
    """Whether sending work to this agent should start it rather than fail.

    Only an agent the reaper (or a failed provision) already took down: one still
    ``running`` that merely lost its socket is a connectivity problem, not a cold
    pool.
    """
    return agent.lifecycle in ("terminated", "failed")


async def _start_compute(
    db: AsyncSession, session: SqlSession, workspace, restarting: Agent | None
) -> bool:
    """Bring up compute for a session parked ``pending``. False if it cannot start.

    Called after the session row is committed, so whichever agent comes up can find
    and claim it. ``ensure_agent`` returning None is *not* a failure: it means the
    per-pool cap is already held by a row that is provisioning, and that agent will
    bind this session when it registers.
    """
    if restarting is None and session.requested_agent_id is not None:
        return True  # waiting on an agent that is already starting
    if restarting is not None:
        if await compute_service.restart_elastic_agent(db, restarting) is None:
            session.status = "failed"
            session.error = "compute_unavailable"
            session.close_reason = "failed"
            session.closed_at = datetime.now(tz=UTC)
            await db.commit()
            return False
        return True
    pool_key = await compute_service.resolve_pool_key(db, workspace)
    await compute_service.ensure_agent(db, pool_key)
    await db.commit()
    return True


@router.post(
    "/workspaces/{workspace}/sql/sessions",
    status_code=201,
    response_model=SqlSessionOut,
    response_description=(
        "The session. Its global address is in the Location header: a session is "
        "operated at `/sql/sessions/{session_id}`, not under the workspace."
    ),
    responses={
        201: {
            "description": "The session was opened.",
            "headers": {
                "Location": {
                    "schema": {"type": "string"},
                    "description": (
                        "Where the session is operated: `/api/sql/sessions/{session_id}`."
                    ),
                }
            },
        },
        202: {
            "description": (
                "Compute is still starting and `on_wait_timeout=continue` was set. "
                "Poll `GET /sql/sessions/{session_id}` until it reports `open`."
            )
        },
    },
)
async def open_session(
    ws: Annotated[str, Path(alias="workspace")],
    body: SqlSessionCreate,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> SqlSession:
    """Open a session, starting compute first when none is up.

    Synchronous by contract — it returns a session a client can immediately run
    statements on — so when compute has to start it holds the request rather than
    parking silently. `wait_timeout_s`/`on_wait_timeout` choose how long and what
    happens at the end: 503 + Retry-After (the default, for a client that cannot
    poll) or 202 with a pending session (for one that can).
    """
    _require_enabled()
    workspace = await get_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found")
    await assert_workspace_member(db, workspace.id, user.id)

    catalogs = await resolve_workspace_catalogs(db, workspace.id)
    if not catalogs:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Workspace has no catalogs attached",
        )

    # Compute selection: explicit agent, else auto-pick a connected compatible one.
    # `agent` is one to dispatch to now; `requested_agent_id` is one that has to be
    # started first, in which case the session parks until it dials home.
    requested_agent_id: uuid.UUID | None = None
    restarting: Agent | None = None
    if body.agent_id is not None:
        agent = await db.get(Agent, body.agent_id)
        if agent is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
        # Ahead of the connectivity probe, so a caller without access learns nothing
        # about the agent's state.
        await assert_agent_use(db, user, agent, workspace)
        if await is_agent_connected(db, agent.id):
            try:
                await check_dispatchable(agent, catalogs, for_session=True)
            except AgentNotDispatchable as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail={"error": exc.code, "detail": exc.detail},
                ) from None
        elif _is_restartable_elastic(agent):
            # Start it and park, rather than failing: the reaper took this agent down
            # *because* nothing was using it, so refusing here would make an
            # idle-terminated agent permanently unusable (the reasoning the scheduler
            # already applies to an unattended run). Capabilities are deliberately not
            # checked -- a row that failed while provisioning carries none, so the
            # check would reject a perfectly restartable agent. The binder checks them
            # once the agent is up and has reported them. A retired runtime is the one
            # thing known now: it can never start again.
            try:
                assert_restartable(agent)
            except RuntimeRetired as exc:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={"error": "runtime_retired", "detail": str(exc)},
                ) from None
            requested_agent_id, restarting, agent = agent.id, agent, None
        else:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Agent not connected"
            )
    else:
        decision = await resolve_compute(db, workspace, principal_id=user.id, for_session=True)
        if decision.placement is Placement.USE:
            agent = decision.agent
        elif decision.placement is Placement.RESTART:
            # The workspace default is a stopped elastic agent: park on it and start it.
            requested_agent_id, restarting, agent = decision.agent.id, decision.agent, None
        elif decision.placement is Placement.WAIT:
            # It is already starting: park on it and start nothing.
            requested_agent_id, agent = decision.agent.id, None
        elif decision.placement is Placement.UNAVAILABLE:
            if decision.via_default:
                raise compute_unavailable_error(decision)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="No connected agent available",
            )
        else:
            agent = None  # SCALE_OUT: pending, and `_start_compute` adds an agent to the pool

    if body.catalog is not None:
        active = await resolve_catalog(db, workspace.id, body.catalog)
    else:
        active = await get_default_catalog(db, workspace.id)
    active = active or catalogs[0]

    # Which tool this is, from the User-Agent the client is expected to lead with its
    # calling application. Recorded here (once, at open) rather than per statement:
    # tagging per statement costs a round trip every time, and a tag that outlives a
    # failed materialization goes on reporting the wrong value afterwards.
    client_name, client_version = parse_user_agent(request.headers.get("user-agent"))

    now = datetime.now(tz=UTC)
    session = SqlSession(
        workspace_id=workspace.id,
        agent_id=agent.id if agent is not None else None,
        requested_agent_id=requested_agent_id,
        user_id=user.id,
        # No agent to open it yet: park until compute registers and the binder
        # claims it. Catalogs and the staging prefix are properties of the
        # workspace, so a pending session is fully described without one.
        status="opening" if agent is not None else "pending",
        opening_at=now if agent is not None else None,
        active_catalog=active.slug,
        client_name=client_name,
        client_version=client_version,
        use_cache=body.use_cache,
    )
    db.add(session)
    await db.flush()
    # The session is addressed globally from here on, not under the workspace it
    # was opened in, so the caller cannot derive its URL from the request path.
    response.headers["Location"] = f"/api/sql/sessions/{session.id}"
    session.staging_uri = session_credentials.staging_uri_for(active, session.id)
    # Commit so the agent's SESSION_OPENED ack (applied in a separate DB session)
    # can find and update this row. For a pending session the same commit is what
    # lets the registration binder see it -- on Docker the agent can dial home
    # within a second of the provision call below.
    await db.commit()

    if agent is None:
        if not await _start_compute(db, session, workspace, restarting):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "error": "compute_unavailable",
                    "detail": "Could not start compute for this session.",
                },
                headers={"Retry-After": "5"},
            )
    else:
        # Read again now that the row is committed: a detach before this commit could
        # not see this session to close it, and one after it can.
        catalogs = await resolve_workspace_catalogs(db, workspace.id)
        try:
            opened = await session_service.dispatch_open_session(db, session, catalogs)
        except AgentNotDispatchable as exc:
            session.status = "failed"
            session.error = exc.code
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={"error": exc.code, "detail": exc.detail},
            ) from None
        if not opened:
            session.status = "failed"
            session.error = "agent not connected"
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Agent not connected"
            )

    if body.wait_timeout_s is not None:
        wait_s = body.wait_timeout_s
    elif agent is not None:
        # Warm path: an agent was already connected and has been told to open, so
        # the only thing left to wait for is its ack — the budget that has always
        # governed it. A deployment with warm compute sees no change at all.
        wait_s = settings.sql_session_open_timeout_s
    else:
        wait_s = settings.sql_session_wait_timeout_s
    if wait_s > 0:
        await session_service.await_session_open(db, session, wait_s)
    if session.status == "open":
        return session
    if body.on_wait_timeout == "continue" and session.status in ("pending", "opening"):
        # Hand the session back for the client to poll. Not a failure: compute is
        # still coming, and GET /sql/sessions/{id} follows it to `open`.
        response.status_code = status.HTTP_202_ACCEPTED
        return session
    if session.status == "pending":
        # Abandon the row with the same compare-and-set the open-timeout branch uses:
        # the binder may have claimed it between our last poll and here. The compute
        # that is starting is deliberately left alone -- an immediate client retry
        # should land on it, not pay for another cold start.
        result = await db.execute(
            sa.update(SqlSession)
            .where(SqlSession.id == session.id, SqlSession.status == "pending")
            .values(
                status="failed",
                error="compute_timeout",
                close_reason="compute_timeout",
                closed_at=datetime.now(tz=UTC),
            )
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        if result.rowcount == 1:
            record_sql_session_closed("compute_timeout")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "error": "compute_starting",
                    "detail": "Compute is starting; retry shortly.",
                },
                headers={"Retry-After": "5"},
            )
        # The binder won the race: the row is opening or open now. Reload and fall
        # through to the same handling a warm open gets.
        await db.refresh(session)
        if session.status == "open":
            return session
    if session.status == "opening":
        # Time out the row with a compare-and-set so we never clobber a session the
        # agent opened between our last poll and here (it would flip opening→open in
        # a separate DB session). Capture the ids before the commit expires the row.
        session_id, agent_id = session.id, session.agent_id
        result = await db.execute(
            sa.update(SqlSession)
            .where(SqlSession.id == session_id, SqlSession.status == "opening")
            .values(
                status="failed",
                error="open_timeout",
                close_reason="open_timeout",
                closed_at=datetime.now(tz=UTC),
            )
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        if result.rowcount == 1:
            record_sql_session_closed("open_timeout")
            # The agent may still be finishing the open (and holding a slot); tell it
            # to drop. Best-effort — the agent's lease sweep is the durable backstop.
            with contextlib.suppress(Exception):
                await session_service.dispatch_close_session(db, agent_id, session_id)
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Session open timed out"
            )
        # Agent won the race: the row is now open (or otherwise terminal). Reload.
        await db.refresh(session)
        if session.status == "open":
            return session
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"error": "session_open_failed", "detail": session.error or "unknown"},
    )


@router.get("/workspaces/{workspace}/sql/sessions", response_model=Page[SqlSessionSummaryOut])
async def list_sessions(
    ws: Annotated[str, Path(alias="workspace")],
    status_filter: list[str] | None = QueryParam(default=None, alias="status"),
    user_id: uuid.UUID | None = QueryParam(default=None),
    agent_id: uuid.UUID | None = QueryParam(default=None),
    since: datetime | None = QueryParam(default=None),
    limit: int = QueryParam(default=100, ge=1, le=1000),
    cursor: str | None = QueryParam(default=None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Page[SqlSessionSummaryOut]:
    """The workspace's SQL sessions, newest first — the audit list.

    Any workspace member sees every session in the workspace, consistent with
    ``GET /workspaces/{workspace}/queries``, which already returns every member's SQL.
    The ``user_id``/``agent_id``/``since`` filters are admin-only affordances and
    rejected with 403 for non-admins, mirroring that endpoint exactly.

    Each row carries the joined principal/agent names and its statement count so
    the list renders without a request per session.
    """
    _require_enabled()
    workspace = await get_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found")
    await assert_workspace_member(db, workspace.id, user.id)

    # Statement counts in one grouped pass rather than N+1 per row.
    counts = (
        sa.select(Query.session_id, sa.func.count().label("statement_count"))
        .where(Query.session_id.isnot(None))
        .group_by(Query.session_id)
        .subquery()
    )
    stmt = (
        sa.select(SqlSession, User.name, Agent.name, sa.func.coalesce(counts.c.statement_count, 0))
        .outerjoin(User, SqlSession.user_id == User.id)
        .outerjoin(Agent, SqlSession.agent_id == Agent.id)
        .outerjoin(counts, counts.c.session_id == SqlSession.id)
        .where(SqlSession.workspace_id == workspace.id)
    )
    if status_filter:
        stmt = stmt.where(SqlSession.status.in_(status_filter))

    if any(f is not None for f in (user_id, agent_id, since)):
        if not await has_permission(db, user, Permission.QUERIES_ADMIN):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)
        if user_id:
            stmt = stmt.where(SqlSession.user_id == user_id)
        if agent_id:
            stmt = stmt.where(SqlSession.agent_id == agent_id)
        if since:
            stmt = stmt.where(SqlSession.created_at >= since)

    rows, next_cursor, has_more = await paginate(
        db,
        stmt,
        sort=[SqlSession.created_at.desc(), SqlSession.id.desc()],
        limit=limit,
        cursor=cursor,
    )
    return Page[SqlSessionSummaryOut](
        items=[
            SqlSessionSummaryOut.model_validate(session).model_copy(
                update={
                    "user_name": user_name,
                    "agent_name": agent_name,
                    "statement_count": statement_count,
                }
            )
            for session, user_name, agent_name, statement_count in rows
        ],
        cursor=next_cursor,
        has_more=has_more,
    )


@router.get("/sql/sessions/{session_id}/statements", response_model=Page[QueryOut])
async def list_session_statements(
    session_id: uuid.UUID,
    limit: int = QueryParam(default=200, ge=1, le=1000),
    cursor: str | None = QueryParam(default=None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Page[QueryOut]:
    """A session's statements in execution order — the statement timeline.

    Ascending, unlike the newest-first history feeds: a session is one workload
    read top to bottom, so a `dbt run` reads as the sequence it actually was.
    """
    _require_enabled()
    session = await _load_session(db, session_id, user)
    rows, next_cursor, has_more = await paginate(
        db,
        sa.select(Query).where(Query.session_id == session.id),
        sort=[Query.started_at.asc(), Query.id.asc()],
        limit=limit,
        cursor=cursor,
    )
    return Page[QueryOut](
        items=await queries_out(db, [r[0] for r in rows], user),
        cursor=next_cursor,
        has_more=has_more,
    )


@router.get("/sql/sessions/{session_id}", response_model=SqlSessionOut)
async def get_session(
    session_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> SqlSession:
    """One session's status and the agent holding it.

    Poll this after opening a session with `on_wait_timeout=continue`: the status
    moves `pending` -> `opening` -> `open` as compute starts."""
    _require_enabled()
    return await _load_session(db, session_id, user)


@router.post("/sql/sessions/{session_id}/statements", status_code=202, response_model=QueryOut)
async def run_statement(
    session_id: uuid.UUID,
    body: SqlStatementCreate,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    polaris: PolarisClient = Depends(get_polaris_client),
) -> Query | QueryOut:
    """Run a statement on this session's DuckDB connection. 200 if it finished
    within `wait_timeout_s`, 202 with a query id if it is still running.

    Unlike `POST /workspaces/{workspace}/queries`, this reuses one held connection, so
    temp tables, `SET`s and attached catalogs persist between statements. 409 if
    the session is not open.

    The call blocks for up to `wait_timeout_s` (server default
    `SQL_STATEMENT_WAIT_TIMEOUT_S`, `0` to never block) so a client learns the
    statement finished when it does, instead of on its own next poll. A statement
    that outlives the budget comes back 202 and is polled through
    `GET /queries/{id}` as before — it is never cancelled for outrunning a wait."""
    _require_enabled()
    # Lock the session row until this statement is committed, in the read that
    # loads it. The grant check below resolves unqualified names in the context
    # left by the statements before it; a concurrent submit on the same session
    # (say, a USE) must be visible to that check, not land between the check and
    # this dispatch.
    session = await _load_session(db, session_id, user, for_update=True)
    _assert_owner(session, user)
    if session.status != "open":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "session_not_open", "detail": f"session is {session.status}"},
        )
    await query_service.refuse_taken_query_id(db, body.id)
    # Placeholder values become literals before the statement policy and grant
    # check read the SQL, so they check exactly what runs.
    body.sql = sql_params.render_for_request(body.sql, body.parameters)

    catalogs = await resolve_workspace_catalogs(db, session.workspace_id)
    if session.active_catalog and session.active_catalog not in {c.slug for c in catalogs}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": "session_not_open",
                "detail": f"catalog '{session.active_catalog}' is no longer attached",
            },
        )
    agent = await db.get(Agent, session.agent_id)
    if agent is not None and not await may_run_on(db, user.id, agent, session.workspace_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "agent_forbidden",
                "detail": f"You no longer have access to agent '{agent.name}'.",
            },
        )
    managed = session_service.attach_names(catalogs)
    prefixes = session_service.staging_prefixes(session, catalogs)

    # Capability-scoped statement policy (the session path's relaxed I8).
    try:
        # The parsed statements come back so the classification below can reuse
        # them: the before_insert listener would otherwise parse the same text
        # again, and dbt/dlt submit big generated statements.
        parsed_statements = policy.assert_statement_allowed(
            body.sql, staging_prefixes=prefixes, managed_catalogs=managed
        )
    except policy.StatementNotAllowed as exc:
        record_statement_policy_rejection(exc.rule)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"error": "statement_not_allowed", "detail": str(exc)},
        ) from exc

    # Migration write-freeze (same gate as the query path).
    if not is_read_only(body.sql) and await workspace_has_active_migration(
        db, session.workspace_id
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "catalog_read_only", "detail": "a storage migration is in progress"},
        )

    # Per-statement authorization (scoped catalogs); no-op for open workspaces.
    # Unqualified names are checked where the session will actually resolve them,
    # which a USE or SET can have moved away from the catalog it opened on.
    context = await session_service.name_context(db, session, catalogs[0].slug if catalogs else "")
    try:
        await assert_query_access(
            db,
            session.workspace_id,
            session.user_id,
            body.sql,
            context[0] if context else None,
            catalogs,
            active_schema=context[1] if context else None,
            staging_prefixes=prefixes,
        )
    except GrantDenied as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error": "grant_denied", "detail": str(exc)},
        ) from exc
    # Before the statement's row exists, so a refusal leaves nothing behind.
    system = None
    try:
        await session_service.assert_may_attach(db, session, body.sql, catalogs)
        if reads_system_catalog(body.sql, catalogs):
            system = await system_attach.descriptor(
                db,
                await db.get(Agent, session.agent_id),
                workspace_id=session.workspace_id,
                principal_id=session.user_id,
            )
    except AgentNotDispatchable as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"error": exc.code, "detail": exc.detail},
        ) from None

    cache = await session_cache.lookup(
        db,
        session=session,
        catalogs=catalogs,
        sql=body.sql,
        use_cache=body.use_cache,
        polaris=polaris,
    )
    if cache.hit:
        hit = Query(
            id=body.id,
            workspace_id=session.workspace_id,
            user_id=session.user_id,
            sql=body.sql,
            origin="session",
            statement_type=classify_parsed(parsed_statements),
            session_id=session.id,
            timeout_s=body.timeout_s,
            active_catalog=context[0] if context else None,
            active_schema=context[1] if context else None,
            client_name=session.client_name,
            client_version=session.client_version,
            tags=body.tags,
        )
        session.last_active_at = datetime.now(tz=UTC)
        try:
            hit = await result_cache.serve_hit(
                db, cache, hit, principal_id=session.user_id, catalogs=catalogs, polaris=polaris
            )
        except IntegrityError:
            await query_service.refuse_raced_query_id(db, body.id)
            raise
        except GrantDenied as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"error": "grant_denied", "detail": str(exc)},
            ) from exc
        response.status_code = status.HTTP_200_OK
        return await _with_first_page(db, hit, body)

    query = Query(
        id=body.id,
        workspace_id=session.workspace_id,
        agent_id=session.agent_id,
        user_id=session.user_id,
        sql=body.sql,
        status="queued",
        origin="session",
        statement_type=classify_parsed(parsed_statements),
        session_id=session.id,
        runtime_id=session.runtime_id,
        # Persisted so the reaper can bound this statement server-side; the agent
        # enforces the same budget around execution.
        timeout_s=body.timeout_s,
        # Where unqualified names resolve, so reading the result re-checks grants
        # there. Null when unknown: only fully qualified names passed the check.
        active_catalog=context[0] if context else None,
        active_schema=context[1] if context else None,
        client_name=session.client_name,
        client_version=session.client_version,
        tags=body.tags,
    )
    cache.stamp(query)
    db.add(query)
    session.last_active_at = datetime.now(tz=UTC)
    # Commit before dispatching: STATEMENT_ACK is applied by a separate DB
    # connection (the websocket receive loop), and can round-trip back from the
    # agent faster than this transaction would otherwise commit. A merely
    # flush()ed row is invisible to that connection under read-committed
    # isolation, so the ack would silently no-op and the row would never leave
    # `queued` until QUERY_DONE arrives.
    try:
        await db.commit()
    except IntegrityError:
        # The session lock serialises statements on this session, not another
        # session or a one-shot run sending the same id.
        await query_service.refuse_raced_query_id(db, body.id)
        raise

    # Listening before dispatch, so a completion however fast is not missed, and
    # the wait need not read back a row this request has just committed as queued.
    with query_service.completion_waiter(query.id) as done:
        if not await session_service.dispatch_exec_statement(
            db, session, query, body.timeout_s, catalogs, system=system
        ):
            query.status = "failed"
            query.error = "agent not connected"
            query.finished_at = datetime.now(tz=UTC)
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Agent not connected"
            )

        wait_s = (
            settings.sql_statement_wait_timeout_s
            if body.wait_timeout_s is None
            else body.wait_timeout_s
        )
        if wait_s > 0:
            # With the agent's socket in this process, its QUERY_DONE is handled
            # here and sets `done`, so the poll is only the backstop for a statement
            # the reaper fails: it need not wake every 50 ms to find it running.
            local = session.agent_id is not None and registry.get(session.agent_id) is not None
            await session_service.await_query_done(
                db,
                query,
                wait_s,
                done=done,
                poll_interval_s=_BACKSTOP_POLL_S if local else _REMOTE_POLL_S,
            )
    if query.status not in ("queued", "running"):
        # Finished inside the budget: answer 200 with the terminal row rather than
        # the decorator's 202, which promises a result that has not happened yet.
        # A failed statement is still a completed one -- the error is on the row,
        # and the client reads it exactly where it would have after polling.
        response.status_code = status.HTTP_200_OK

    return await _with_first_page(db, query, body, done.result_parquet)


async def _with_first_page(
    db: AsyncSession, query: Query, body: SqlStatementCreate, result: bytes | None = None
):
    """The statement's response, with its first page of rows inlined when it is
    done, produced rows, and the caller did not opt out.

    ``result`` is the whole result file when the agent sent it with QUERY_DONE to
    this process. The page is then read from it, and the agent is not asked for
    the file: that fetch, and the agent cutting the page out of it, cost ~20 ms.
    """
    if body.inline_format == "arrow":
        return await _with_inline_arrow(db, query, result)
    # On unless the caller opts out with 0: the round trip this removes is paid by
    # every client, including ones that will never send the field.
    first_page_limit = (
        settings.sql_statement_first_page_limit
        if body.first_page_limit is None
        else body.first_page_limit
    )
    if (
        first_page_limit > 0
        and query.status == "done"
        # DDL/DML finishes without a result file; there is no page to inline and the
        # rows route reports the same thing as an empty page.
        and query.result_path is not None
    ):
        out = QueryOut.model_validate(query, from_attributes=True)
        if result is not None:
            out.first_page = await query_service.page_from_parquet(
                query, result, limit=first_page_limit
            )
            return out
        try:
            out.first_page = await query_service.fetch_result_page(
                db, query, limit=first_page_limit
            )
        except HTTPException:
            # The statement succeeded; only its rows are momentarily unreachable
            # (agent reaped, result swept). Hand back the query without a page and
            # let the client ask for rows itself, where it gets the real status
            # code. Failing the whole call here would turn a fetch problem into a
            # statement problem, which it is not.
            logger.warning("Could not inline the first page for statement %s", query.id)
        return out
    return query


async def _with_inline_arrow(db: AsyncSession, query: Query, result: bytes | None = None):
    """The statement's response with its whole result inlined as Arrow, when it is
    done, produced rows, and is small enough to carry. ``result`` as for
    :func:`_with_first_page`."""
    if not query.has_result:
        # Still running, failed, or DDL/DML: has_result tells the client which.
        return query
    max_bytes = settings.sql_statement_inline_arrow_max_bytes
    if query.result_bytes is None:
        # An agent too old to report the size: the client reads /result, as it
        # would against a server without this field.
        record_statement_inline("unsized")
        return query
    if (
        query.result_bytes > max_bytes
        or result_stream.arrow_size_floor(query.row_count or 0, query.result_schema) > max_bytes
    ):
        # Too big as a file, or certain to be once decoded: not worth reading.
        record_statement_inline("too_large")
        return query
    out = QueryOut.model_validate(query, from_attributes=True)
    try:
        if result is not None:
            source = query_service.ResultSource(query=query, inline=result)
        else:
            source = await query_service.resolve_result_source(db, query)
        out.inline_arrow = await result_stream.read_arrow_inline(source, max_bytes)
    except HTTPException:
        # As for the JSON first page: the statement succeeded, only its result is
        # momentarily unreachable, and /result reports why.
        logger.warning("Could not inline the Arrow result for statement %s", query.id)
        record_statement_inline("unavailable")
        return out
    # "arrow_too_large" is the one wasted read: it fit every check before encoding.
    record_statement_inline("inlined" if out.inline_arrow is not None else "arrow_too_large")
    return out


@router.post(
    "/sql/sessions/{session_id}/staging-files",
    response_model=StagingFilesOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_staging_files(
    session_id: uuid.UUID,
    body: StagingFilesCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> StagingFilesOut:
    """Presign a PUT (upload) and GET (read) URL per file under the session's
    stage. Backend-specific presigning stays in the API; the client uploads with a
    plain HTTP PUT and the agent reads the GET URL over httpfs (no storage secret).
    """
    _require_enabled()
    session = await _load_session(db, session_id, user)
    _assert_owner(session, user)
    # A reaped/closed session (or one whose agent dropped — the reaper reflects it
    # in status) can no longer stage; mirror the statement path's lost-session 409.
    if session.status != "open":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "session_not_open", "detail": f"session is {session.status}"},
        )

    catalog = await resolve_catalog(db, session.workspace_id, session.active_catalog)
    try:
        files, expires_at = await asyncio.to_thread(
            staging_presign.presign_staging_files,
            catalog,
            session.id,
            body.files,
            ttl_s=settings.sql_session_staging_url_ttl_s,
        )
    except staging_presign.StagingUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"error": "staging_unavailable", "detail": str(exc)},
        ) from exc

    return StagingFilesOut(
        files=[
            StagedFileOut(name=f.name, key=f.key, put_url=f.put_url, get_url=f.get_url)
            for f in files
        ],
        expires_at=expires_at,
    )


@router.delete("/sql/sessions/{session_id}", status_code=204)
async def close_session(
    session_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    """Close a session and release its connection and any elastic compute.

    Idempotent: closing an already-closed, expired or failed session succeeds.
    Everything session-local -- temp tables, `SET`s -- is gone afterwards. Another
    member's session can be force-closed only with `queries:admin`."""
    _require_enabled()
    session = await _load_session(db, session_id, user)
    if session.user_id != user.id and not await has_permission(db, user, Permission.QUERIES_ADMIN):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Closing another member's session needs the queries:admin permission.",
        )
    if session.status in ("closed", "expired", "failed"):
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    session.status = "closing"
    await db.commit()
    if session.agent_id is not None:
        await session_service.dispatch_close_session(db, session.agent_id, session.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
