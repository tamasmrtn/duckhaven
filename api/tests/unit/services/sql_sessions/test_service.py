from __future__ import annotations

import uuid

import pytest
from conftest import seed_workspace

from api.models.agent import Agent
from api.models.query import Query
from api.models.sql_session import SqlSession
from api.models.user import User
from api.services.auth import hash_password
from api.services.sql_sessions.service import (
    fail_inflight_statements,
    fail_sessions_for_agent,
    handle_session_frame,
    handle_statement_ack,
)
from duckhaven_shared.protocol import Frame, FrameType


async def _open_session(db) -> SqlSession:
    u = User(email="svc@sessions.local", password_hash=hash_password("pw"), name="S", role="user")
    db.add(u)
    await db.flush()
    ws, _ = await seed_workspace(db, user_id=u.id)
    agent = Agent(
        provider="null", lifecycle="running", name="svc-agent", status="healthy", capabilities={}
    )
    db.add(agent)
    await db.flush()
    s = SqlSession(workspace_id=ws.id, agent_id=agent.id, status="open")
    db.add(s)
    await db.commit()
    await db.refresh(s)
    return s


@pytest.mark.parametrize("reason", ["agent_self_reap"])
async def test_session_closed_with_reason_closes_open_row(db_session, reason):
    session = await _open_session(db_session)
    frame = Frame(
        type=FrameType.SESSION_CLOSED,
        payload={"session_id": str(session.id), "status": "closed", "reason": reason},
    )
    await handle_session_frame(db_session, frame, agent_id=session.agent_id)

    await db_session.refresh(session)
    assert session.status == "closed"
    assert session.closed_at is not None


# ── In-flight statement resolution + ack receipt (#156) ───────────────────────


async def _statement(db, session: SqlSession, status: str = "queued") -> Query:
    q = Query(
        workspace_id=session.workspace_id,
        agent_id=session.agent_id,
        user_id=session.user_id,
        sql="SELECT 1",
        status=status,
        origin="session",
        session_id=session.id,
        timeout_s=600.0,
    )
    db.add(q)
    await db.commit()
    await db.refresh(q)
    return q


async def test_statement_ack_marks_the_statement_running(db_session):
    """The receipt is what makes a lost frame detectable: without it `queued`
    means both "in flight to the agent" and "the agent is running it"."""
    session = await _open_session(db_session)
    q = await _statement(db_session, session)

    await handle_statement_ack(
        db_session,
        Frame(type=FrameType.STATEMENT_ACK, payload={"query_id": str(q.id)}),
        agent_id=q.agent_id,
    )
    await db_session.refresh(q)
    assert q.status == "running"


async def test_statement_ack_is_idempotent(db_session):
    session = await _open_session(db_session)
    q = await _statement(db_session, session)
    frame = Frame(type=FrameType.STATEMENT_ACK, payload={"query_id": str(q.id)})

    await handle_statement_ack(db_session, frame, agent_id=q.agent_id)
    await handle_statement_ack(db_session, frame, agent_id=q.agent_id)
    await db_session.refresh(q)
    assert q.status == "running"


async def test_statement_ack_never_resurrects_a_finished_statement(db_session):
    """A fast statement's QUERY_DONE can be applied before its own ack (separate
    DB sessions), so the ack must not drag a done row back to running."""
    session = await _open_session(db_session)
    q = await _statement(db_session, session, status="done")

    await handle_statement_ack(
        db_session,
        Frame(type=FrameType.STATEMENT_ACK, payload={"query_id": str(q.id)}),
        agent_id=q.agent_id,
    )
    await db_session.refresh(q)
    assert q.status == "done"


async def test_statement_ack_for_unknown_query_is_a_noop(db_session):
    await handle_statement_ack(
        db_session,
        Frame(type=FrameType.STATEMENT_ACK, payload={"query_id": str(uuid.uuid4())}),
        agent_id=uuid.uuid4(),
    )


async def test_fail_inflight_statements_resolves_only_in_flight_rows(db_session):
    session = await _open_session(db_session)
    queued = await _statement(db_session, session, status="queued")
    running = await _statement(db_session, session, status="running")
    done = await _statement(db_session, session, status="done")

    count = await fail_inflight_statements(db_session, [session.id], "session closed")
    await db_session.commit()

    assert count == 2
    for q, expected in ((queued, "failed"), (running, "failed"), (done, "done")):
        await db_session.refresh(q)
        assert q.status == expected
    await db_session.refresh(queued)
    assert queued.error == "session closed"
    assert queued.finished_at is not None


async def test_failing_in_flight_statements_wakes_their_waiters_once_committed(db_session):
    """A request here waiting on a statement whose agent disconnected learns of it
    as it would of a QUERY_DONE, not at its next backstop poll; and only once the
    failure is committed, so the row it then reads is the failed one."""
    from api.services.query import completion_waiter

    session = await _open_session(db_session)
    q = await _statement(db_session, session, status="running")

    with completion_waiter(q.id) as done:
        await fail_inflight_statements(db_session, [session.id], "agent disconnected")
        assert not done.is_set()
        await db_session.commit()
        assert done.is_set()
        assert done.row is None


async def test_agent_disconnect_resolves_in_flight_statements(db_session):
    """The #156 defect-3 regression: fail_sessions_for_agent flipped the *session*
    to failed but left its statements queued forever, so a client polling one
    polled until its own deadline against a session that no longer existed."""
    session = await _open_session(db_session)
    q = await _statement(db_session, session, status="queued")

    await fail_sessions_for_agent(db_session, session.agent_id)

    await db_session.refresh(session)
    await db_session.refresh(q)
    assert session.status == "failed"
    assert q.status == "failed"
    assert q.error == "agent disconnected"


async def test_session_closed_resolves_in_flight_statements(db_session):
    """Closing a session drops the agent's held connection; anything still queued
    on it can never run."""
    session = await _open_session(db_session)
    q = await _statement(db_session, session, status="queued")

    await handle_session_frame(
        db_session,
        Frame(
            type=FrameType.SESSION_CLOSED,
            payload={"session_id": str(session.id), "status": "closed"},
        ),
        agent_id=session.agent_id,
    )
    await db_session.refresh(q)
    assert q.status == "failed"
    assert q.error == "session closed"


async def test_await_session_open_waits_through_pending(db_engine):
    """The wait covers both states an open can sit in: `pending` (compute starting,
    no agent bound) and `opening` (bound, awaiting the ack). Returning at the first
    sight of a non-`opening` row would make every cold open fail immediately."""
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.sql_sessions.service import await_session_open

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        u = User(email="w@sessions.local", password_hash=hash_password("pw"), name="W", role="user")
        db.add(u)
        await db.flush()
        ws, _ = await seed_workspace(db, user_id=u.id)
        agent = Agent(
            provider="null",
            lifecycle="running",
            name="wait-agent",
            status="healthy",
            capabilities={},
        )
        db.add(agent)
        await db.flush()
        s = SqlSession(workspace_id=ws.id, agent_id=None, status="pending")
        db.add(s)
        await db.commit()
        session_id = s.id

    async def advance():
        # Both transitions land in a *different* DB session, exactly as the binder
        # and the websocket handler do in production.
        await asyncio.sleep(0.05)
        async with factory() as other:
            row = await other.get(SqlSession, session_id)
            row.status = "opening"
            row.agent_id = agent.id
            await other.commit()
        await asyncio.sleep(0.05)
        async with factory() as other:
            row = await other.get(SqlSession, session_id)
            row.status = "open"
            await other.commit()

    async with factory() as db:
        session = await db.get(SqlSession, session_id)
        mover = asyncio.create_task(advance())
        await await_session_open(db, session, timeout_s=5.0)
        await mover

    assert session.status == "open"


async def test_await_session_open_releases_the_connection_between_polls(db_engine):
    """The poll must not hold its pooled connection idle-in-transaction for the
    whole wait. With a 45s cold-start budget and one session per dbt thread, that
    exhausts the pool and stalls every other request on the replica."""
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.sql_sessions.service import await_session_open

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        u = User(email="t@sessions.local", password_hash=hash_password("pw"), name="T", role="user")
        db.add(u)
        await db.flush()
        ws, _ = await seed_workspace(db, user_id=u.id)
        s = SqlSession(workspace_id=ws.id, agent_id=None, status="pending")
        db.add(s)
        await db.commit()
        session_id = s.id

    in_transaction: list[bool] = []

    async with factory() as db:
        session = await db.get(SqlSession, session_id)

        async def sample():
            # Sample well after the first poll has run, so a transaction opened by
            # `refresh` and never ended would still be open here.
            for _ in range(5):
                await asyncio.sleep(0.15)
                in_transaction.append(db.in_transaction())

        sampler = asyncio.create_task(sample())
        await await_session_open(db, session, timeout_s=1.0)
        await sampler

    assert not any(in_transaction), "the poll held a transaction open between polls"


async def test_await_query_done_returns_when_the_statement_finishes(db_engine):
    """The wait must sit through `queued` *and* `running`. A statement is dispatched
    queued and only becomes running on the agent's ack, so returning at the first
    non-queued row would hand back a statement that has not executed yet.

    Nothing here calls ``signal_completion``, so this is also the coverage for the
    poll backstop — the path taken when the agent's socket is owned by another
    replica, or a statement is failed by the reaper rather than by the agent."""
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.sql_sessions.service import await_query_done

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        session = await _open_session(db)
        q = Query(
            workspace_id=session.workspace_id,
            agent_id=session.agent_id,
            sql="select 1",
            status="queued",
            session_id=session.id,
        )
        db.add(q)
        await db.commit()
        query_id = q.id

    async def advance():
        # Both transitions land in a *different* DB session, exactly as the
        # STATEMENT_ACK and QUERY_DONE handlers do on the websocket receive loop.
        await asyncio.sleep(0.05)
        async with factory() as other:
            row = await other.get(Query, query_id)
            row.status = "running"
            await other.commit()
        await asyncio.sleep(0.05)
        async with factory() as other:
            row = await other.get(Query, query_id)
            row.status = "done"
            row.duration_ms = 42
            await other.commit()

    async with factory() as db:
        query = await db.get(Query, query_id)
        mover = asyncio.create_task(advance())
        await await_query_done(db, query, timeout_s=5.0)
        await mover

    assert query.status == "done"
    assert query.duration_ms == 42


async def test_await_query_done_with_an_early_waiter_reads_only_once_done(db_engine):
    """Given a waiter entered before dispatch, the wait does not read back the row
    the caller just committed as queued: the one read is after the completion."""
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.query import completion_waiter, signal_completion
    from api.services.sql_sessions.service import await_query_done

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        session = await _open_session(db)
        q = Query(
            workspace_id=session.workspace_id,
            agent_id=session.agent_id,
            sql="select 1",
            status="queued",
            session_id=session.id,
        )
        db.add(q)
        await db.commit()
        query_id = q.id

    async with factory() as db:
        query = await db.get(Query, query_id)
        refreshes = []
        real_refresh = db.refresh

        async def counting_refresh(*args, **kwargs):
            refreshes.append(1)
            return await real_refresh(*args, **kwargs)

        db.refresh = counting_refresh
        with completion_waiter(query_id) as done:
            # Finished and signalled before the wait begins: a waiter registered
            # only inside the wait would have missed this.
            async with factory() as other:
                row = await other.get(Query, query_id)
                row.status = "done"
                await other.commit()
            signal_completion(query_id)
            await asyncio.wait_for(await_query_done(db, query, timeout_s=5.0, done=done), 1.0)

    assert query.status == "done"
    assert len(refreshes) == 1


async def test_await_query_done_takes_the_row_it_is_handed(db_engine):
    """Woken with the terminal row, the wait applies it rather than reading it, and
    leaves the object clean: nothing on it is pending a write."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.query import completion_waiter, signal_completion
    from api.services.sql_sessions.service import await_query_done

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        session = await _open_session(db)
        q = Query(
            workspace_id=session.workspace_id,
            agent_id=session.agent_id,
            sql="select 1",
            status="queued",
            session_id=session.id,
        )
        db.add(q)
        await db.commit()
        query_id = q.id

    async with factory() as db:
        query = await db.get(Query, query_id)
        refreshes = []
        real_refresh = db.refresh

        async def counting_refresh(*args, **kwargs):
            refreshes.append(1)
            return await real_refresh(*args, **kwargs)

        db.refresh = counting_refresh
        with completion_waiter(query_id) as done:
            signal_completion(query_id, {"status": "done", "row_count": 7})
            await await_query_done(db, query, timeout_s=5.0, done=done)

        assert refreshes == []
        assert (query.status, query.row_count) == ("done", 7)
        assert query not in db.dirty


async def test_await_query_done_leaves_a_slow_statement_running(db_engine):
    """A statement that outlives the budget is handed back untouched, for the client
    to poll. Cancelling it -- the other thing a wait could do on expiry -- would
    destroy work the client can still collect."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.sql_sessions.service import await_query_done

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        session = await _open_session(db)
        q = Query(
            workspace_id=session.workspace_id,
            agent_id=session.agent_id,
            sql="select 1",
            status="running",
            session_id=session.id,
        )
        db.add(q)
        await db.commit()
        query_id = q.id

    async with factory() as db:
        query = await db.get(Query, query_id)
        await await_query_done(db, query, timeout_s=0.3)
        assert query.status == "running"

    async with factory() as db:
        assert (await db.get(Query, query_id)).status == "running"


async def test_await_query_done_releases_the_connection_between_polls(db_engine):
    """The wait must not hold its pooled connection idle-in-transaction. This one
    runs on every statement rather than only on a cold start, so holding would cap
    concurrent statements at `db_pool_size + db_max_overflow` and deadlock a dbt run
    with more threads than that."""
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.sql_sessions.service import await_query_done

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        session = await _open_session(db)
        q = Query(
            workspace_id=session.workspace_id,
            agent_id=session.agent_id,
            sql="select 1",
            status="running",
            session_id=session.id,
        )
        db.add(q)
        await db.commit()
        query_id = q.id

    in_transaction: list[bool] = []

    async with factory() as db:
        query = await db.get(Query, query_id)

        async def sample():
            # Sample well after the first poll, so a transaction opened by `refresh`
            # and never ended would still be open here.
            for _ in range(5):
                await asyncio.sleep(0.15)
                in_transaction.append(db.in_transaction())

        sampler = asyncio.create_task(sample())
        await await_query_done(db, query, timeout_s=1.0)
        await sampler

    assert not any(in_transaction), "the wait held a transaction open between polls"


async def test_await_query_done_returns_on_the_completion_event_not_the_poll(db_engine):
    """The wait must be woken by QUERY_DONE, not discover it on its own backoff.

    Regression test for the first cut of this, which only polled: a benchmark found
    statement wall times quantised onto this function's backoff grid -- the client's
    poll staircase moved to the server, and for a statement landing just past a step,
    slower than before the wait existed.

    The event fires 100ms in, by which point the backstop poll has backed off past
    its 50ms opening interval. Returning inside 100ms + slack, rather than on the
    next grid point, is what says the event did it.
    """
    import asyncio
    import time

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from api.services.query import signal_completion
    from api.services.sql_sessions.service import await_query_done

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as db:
        session = await _open_session(db)
        q = Query(
            workspace_id=session.workspace_id,
            agent_id=session.agent_id,
            sql="select 1",
            status="running",
            session_id=session.id,
        )
        db.add(q)
        await db.commit()
        query_id = q.id

    async def finish():
        await asyncio.sleep(0.1)
        async with factory() as other:
            row = await other.get(Query, query_id)
            row.status = "done"
            await other.commit()
        # Exactly the order handle_agent_frame uses: commit, then wake.
        signal_completion(query_id)

    async with factory() as db:
        query = await db.get(Query, query_id)
        started = time.monotonic()
        mover = asyncio.create_task(finish())
        await await_query_done(db, query, timeout_s=5.0, poll_interval_s=0.05, poll_max_s=5.0)
        elapsed = time.monotonic() - started
        await mover

    assert query.status == "done"
    assert elapsed < 0.4, f"woke on the poll grid, not the event ({elapsed:.3f}s)"


# ── frames are bound to the agent that sent them ─────────────────────────────


async def test_another_agents_statement_ack_changes_nothing(db_session):
    session = await _open_session(db_session)
    q = await _statement(db_session, session)

    await handle_statement_ack(
        db_session,
        Frame(type=FrameType.STATEMENT_ACK, payload={"query_id": str(q.id)}),
        agent_id=uuid.uuid4(),
    )

    await db_session.refresh(q)
    assert q.status == "queued"


@pytest.mark.parametrize(
    ("frame_type", "status"),
    [(FrameType.SESSION_CLOSED, "closed"), (FrameType.SESSION_OPENED, "failed")],
)
async def test_another_agents_session_frame_changes_nothing(db_session, frame_type, status):
    session = await _open_session(db_session)
    q = await _statement(db_session, session)

    await handle_session_frame(
        db_session,
        Frame(type=frame_type, payload={"session_id": str(session.id), "status": status}),
        agent_id=uuid.uuid4(),
    )

    await db_session.refresh(session)
    await db_session.refresh(q)
    assert session.status == "open"
    assert q.status == "queued"


def test_attach_names_map_each_catalog_to_its_slug():
    from types import SimpleNamespace

    from api.services.sql_sessions.service import attach_names

    sales = SimpleNamespace(slug="sales", polaris_name="wh_sales")
    lake = SimpleNamespace(slug="lake", polaris_name=None)
    assert attach_names([sales, lake]) == {"sales": "sales", "wh_sales": "sales", "lake": "lake"}


def test_attach_names_refuse_a_name_two_catalogs_answer_to():
    """`b` is one catalog's Polaris name and another's slug: attaching it would
    open the first catalog under the second's name."""
    from types import SimpleNamespace

    from api.services.sql_sessions.service import attach_names

    a = SimpleNamespace(slug="a", polaris_name="b")
    b = SimpleNamespace(slug="b", polaris_name="b_wh")
    names = attach_names([a, b])
    assert names["b"] is None
    assert names["a"] == "a" and names["b_wh"] == "b"
