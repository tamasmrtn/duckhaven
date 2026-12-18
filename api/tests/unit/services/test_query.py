"""Unit tests for query-service helpers added for catalog stats + JSON rows."""

from __future__ import annotations

import base64
import os
import tempfile
import uuid

import duckdb
import pytest
import pytest_asyncio
from conftest import seed_workspace
from sqlalchemy import event, inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.db.base import Base
from api.models.agent import Agent
from api.models.query import Query
from api.models.table_metadata import TableMetadata
from api.models.user import User
from api.services import query as query_service
from api.services.agent_registry import registry
from api.services.auth import hash_password
from duckhaven_shared.protocol import Frame, FrameType


def _parquet_bytes(sql: str) -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".parquet", delete=False) as fh:
        path = fh.name
    try:
        duckdb.connect().execute(f"COPY ({sql}) TO '{path}' (FORMAT PARQUET)")
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.unlink(path)


def test_decode_parquet_page_paginates():
    content = _parquet_bytes("SELECT * FROM range(5) t(n)")
    rows, columns = query_service.decode_parquet_page(content, limit=2, offset=2)
    assert columns == ["n"]
    # range() is BIGINT, which JSON cannot carry exactly past 2^53: a string.
    assert rows == [{"n": "2"}, {"n": "3"}]


def test_decode_parquet_page_opens_its_database_once(monkeypatch):
    """A fresh DuckDB per page cost about half of each decode, on the event loop."""
    content = _parquet_bytes("SELECT * FROM range(3) t(n)")
    opened = []
    real = query_service.duckdb.connect

    def counting(*args, **kwargs):
        opened.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(query_service, "_decoder", None)
    monkeypatch.setattr(query_service.duckdb, "connect", counting)
    for _ in range(3):
        assert query_service.decode_parquet_page(content, limit=10, offset=0)[1] == ["n"]
    assert len(opened) == 1


def test_decode_parquet_page_is_safe_across_threads():
    """Callers off the event loop decode concurrently; each gets its own cursor."""
    from concurrent.futures import ThreadPoolExecutor

    contents = {n: _parquet_bytes(f"SELECT * FROM range({n}) t(n)") for n in range(1, 9)}

    def decode(n):
        rows, _ = query_service.decode_parquet_page(contents[n], limit=100, offset=0)
        return n, len(rows)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(decode, [n for n in contents for _ in range(10)]))
    assert all(n == count for n, count in results)


def _record_decode_thread(monkeypatch) -> list[int]:
    import threading

    seen: list[int] = []
    real = query_service.decode_parquet_page

    def recording(*args):
        seen.append(threading.get_ident())
        return real(*args)

    monkeypatch.setattr(query_service, "decode_parquet_page", recording)
    return seen


async def _page_decoded_on_the_loop(
    monkeypatch, row_count: int | None, *, limit: int, offset: int = 0
) -> bool:
    import threading

    seen = _record_decode_thread(monkeypatch)
    rows = row_count if row_count is not None else 1_000
    content = _parquet_bytes(f"SELECT * FROM range({rows}) t(n)")
    query = Query(workspace_id=uuid.uuid4(), sql="SELECT 1", status="done", row_count=row_count)
    await query_service.page_from_parquet(query, content, limit=limit, offset=offset)
    assert len(seen) == 1
    return seen[0] == threading.get_ident()


async def test_a_large_page_decodes_off_the_event_loop(monkeypatch):
    """A 1,000-row decode is about 7 ms of CPU; on the loop it stalled every request."""
    assert not await _page_decoded_on_the_loop(monkeypatch, 1_000, limit=1_000)


async def test_a_small_page_decodes_on_the_event_loop(monkeypatch):
    """A cache hit's few rows decode in less time than a hand-off to a thread costs."""
    import threading

    seen = _record_decode_thread(monkeypatch)
    content = _parquet_bytes("SELECT * FROM range(3) t(n)")
    query = Query(workspace_id=uuid.uuid4(), sql="SELECT 1", status="done", row_count=3)
    page = await query_service.page_from_parquet(query, content, limit=1_000)
    assert page.rows == [{"n": "0"}, {"n": "1"}, {"n": "2"}]
    assert page.cursor is None
    assert seen == [threading.get_ident()]


@pytest.mark.parametrize(
    ("row_count", "limit", "offset", "on_loop"),
    [
        (200, 1_000, 0, True),
        (201, 1_000, 0, False),
        (1_000, 200, 0, True),
        (1_000, 1_000, 850, True),  # the last page of a large result
        (None, 1_000, 0, False),  # row count unknown: the limit bounds the page
        (None, 200, 0, True),
    ],
)
async def test_the_rows_in_the_page_decide_where_it_decodes(
    monkeypatch, row_count, limit, offset, on_loop
):
    on = await _page_decoded_on_the_loop(monkeypatch, row_count, limit=limit, offset=offset)
    assert on is on_loop


def test_a_failed_decode_does_not_break_the_next():
    with pytest.raises(duckdb.Error):
        query_service.decode_parquet_page(b"not parquet", limit=10, offset=0)
    content = _parquet_bytes("SELECT 1 AS n")
    assert query_service.decode_parquet_page(content, limit=10, offset=0)[1] == ["n"]


def test_decode_parquet_page_json_coerces_types():
    content = _parquet_bytes("SELECT DATE '2026-01-02' AS d, 1.5::DECIMAL(4,2) AS amt")
    rows, _ = query_service.decode_parquet_page(content, limit=10, offset=0)
    assert rows == [{"d": "2026-01-02", "amt": "1.50"}]


def test_decode_parquet_page_sends_wide_numbers_as_exact_strings():
    """By type, at any depth: a column keeps one JSON shape whatever its values."""
    content = _parquet_bytes(
        "SELECT 9007199254740993::BIGINT AS big, 1::BIGINT AS small, "
        "18446744073709551615::UBIGINT AS ubig, 123456789012345678.123::DECIMAL(38,3) AS dec, "
        "12345678901234567890123::DECIMAL(38,0) AS wide, 7::INTEGER AS i, 0.5::DOUBLE AS f, "
        "[1::BIGINT, NULL] AS l, {'a': 2.25::DECIMAL(5,2), 'b': 3} AS s, "
        "MAP {1::BIGINT: 4.5::DECIMAL(3,1)} AS m"
    )
    [row], _ = query_service.decode_parquet_page(content, limit=10, offset=0)
    assert row == {
        "big": "9007199254740993",
        "small": "1",
        "ubig": "18446744073709551615",
        "dec": "123456789012345678.123",
        "wide": "12345678901234567890123",
        "i": 7,
        "f": 0.5,
        "l": ["1", None],
        "s": {"a": "2.25", "b": 3},
        "m": {"1": "4.5"},
    }


# One column of every type DuckDB returns, a row of values and a row of NULLs.
_EVERY_TYPE = [
    ("true", "b"),
    ("1::TINYINT", "ti"),
    ("2::SMALLINT", "si"),
    ("3", "i"),
    ("4::UTINYINT", "ut"),
    ("5::USMALLINT", "us"),
    ("6::UINTEGER", "ui"),
    ("1.5::FLOAT", "f"),
    ("'nan'::DOUBLE", "d"),
    ("'x'", "v"),
    ("'{\"a\": 1}'::JSON", "j"),
    ("2::BIGINT", "bi"),
    ("3::UBIGINT", "ub"),
    ("4::HUGEINT", "hi"),
    ("0::DECIMAL(18,10)", "dec"),
    ("TIMESTAMP '2026-01-02 03:04:05.000006'", "ts"),
    ("DATE '2026-01-02'", "dt"),
    ("TIME '01:02:03'", "tm"),
    ("'00000000-0000-0000-0000-000000000001'::UUID", "u"),
    ("'ab'::BLOB", "bl"),
    ("[1::BIGINT, NULL]", "l"),
    ("[1, 2]::INTEGER[2]", "a"),
    ("{'a': 1.5::DECIMAL(3,1)}", "st"),
    ("MAP {1::BIGINT: 'v'}", "m"),
    ("'a'::ENUM('a', 'b')", "e"),
    ("INTERVAL 1 DAY", "iv"),
]


def test_decode_parquet_page_converts_every_type_as_each_cell_alone_would():
    """Converting by column must give exactly what converting each cell by its type
    gives, NULLs included."""
    values = ", ".join(v for v, _ in _EVERY_TYPE)
    nulls = ", ".join("NULL" for _ in _EVERY_TYPE)
    names = ", ".join(n for _, n in _EVERY_TYPE)
    content = _parquet_bytes(f"SELECT * FROM (VALUES ({values}), ({nulls})) AS t({names})")
    rows, columns = query_service.decode_parquet_page(content, limit=10, offset=0)

    with tempfile.NamedTemporaryFile(suffix=".parquet", delete=False) as fh:
        fh.write(content)
    try:
        cur = duckdb.connect().execute("SELECT * FROM read_parquet(?)", [fh.name])
        types = [d[1] for d in cur.description]
        expected = [
            {
                col: query_service._json_value(val, typ)
                for col, val, typ in zip(columns, record, types, strict=True)
            }
            for record in cur.fetchall()
        ]
    finally:
        os.unlink(fh.name)
    assert repr(rows) == repr(expected)  # repr: NaN is not equal to itself


def test_decode_parquet_page_imports_nothing(monkeypatch):
    """A bound parameter list had DuckDB look for pandas on every page, searching all
    of sys.path when it is not installed, with the GIL held."""
    import sys

    content = _parquet_bytes("SELECT 1::BIGINT AS n, TIMESTAMP '2026-01-02' AS ts")
    query_service.decode_parquet_page(content, limit=10, offset=0)
    looked_up: list[str] = []

    class _Recorder:
        def find_spec(self, name, path=None, target=None):
            looked_up.append(name)
            return None

    monkeypatch.setattr(sys, "meta_path", [_Recorder(), *sys.meta_path])
    query_service.decode_parquet_page(content, limit=10, offset=0)
    assert looked_up == []


def test_decode_parquet_page_handles_timestamptz():
    # DuckDB materializes a TIMESTAMP WITH TIME ZONE cell via pytz; without that
    # dep fetchall() raises and the rows endpoint 500s (issue #162).
    content = _parquet_bytes("SELECT TIMESTAMPTZ '2026-01-02 03:04:05+00' AS ts")
    rows, columns = query_service.decode_parquet_page(content, limit=10, offset=0)
    assert columns == ["ts"]
    assert rows[0]["ts"].startswith("2026-01-02")


async def _make_workspace(db_session):
    user = User(email="svc@test.local", password_hash=hash_password("pw"), name="Svc", role="user")
    db_session.add(user)
    await db_session.flush()
    return await seed_workspace(db_session, user_id=user.id, slug="svc-ws", name="Svc WS")


async def _agent_id(db_session) -> uuid.UUID:
    """A registered agent for a test row to be dispatched to."""
    agent = Agent(provider="null", lifecycle="running", name="runner", status="healthy")
    db_session.add(agent)
    await db_session.flush()
    return agent.id


def _probe(kind: str, catalog, schema: str = "main", table: str = "events") -> dict:
    """The probe ``dispatch_query`` records for a table of ``catalog``."""
    return {
        kind: {
            "catalog_id": str(catalog.id),
            "catalog": catalog.slug,
            "schema": schema,
            "table": table,
        }
    }


async def _apply(db_session, frame, polaris=None) -> None:
    """Apply ``frame`` as the agent its query was dispatched to."""
    row = await db_session.get(Query, uuid.UUID(frame.payload["query_id"]))
    assert row is not None and row.agent_id is not None, "dispatch the row to an agent first"
    await query_service.handle_agent_frame(db_session, frame, polaris, agent_id=row.agent_id)


async def _queued_query(db_session, ws, **kw):
    kw.setdefault("agent_id", await _agent_id(db_session))
    kw.setdefault("status", "queued")
    query = Query(workspace_id=ws.id, sql="SELECT 1", **kw)
    db_session.add(query)
    await db_session.commit()
    await db_session.refresh(query)
    return query


async def test_progress_stamps_running_at(db_session):
    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws)

    await _apply(
        db_session,
        Frame(type=FrameType.QUERY_PROGRESS, payload={"query_id": str(query.id)}),
    )

    await db_session.refresh(query)
    assert query.status == "running"
    assert query.running_at is not None


async def test_progress_stamps_running_at_for_every_origin(db_session):
    """The queue-wait histogram is interactive-only; the column is not.

    A scheduled or session run's queue wait is just as worth showing in the
    history table's duration breakdown.
    """
    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws, origin="scheduled")

    await _apply(
        db_session,
        Frame(type=FrameType.QUERY_PROGRESS, payload={"query_id": str(query.id)}),
    )

    await db_session.refresh(query)
    assert query.running_at is not None


async def test_progress_stamps_running_at_for_an_acked_session_statement(db_session, monkeypatch):
    """A statement's receipt ack already set status 'running' before it took the
    session lock. Its progress frame is what says it started executing; the queue
    histogram keeps its meaning (only a queued -> running transition feeds it)."""
    ws, _ = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session),
        workspace_id=ws.id,
        sql="SELECT 1",
        status="running",
        origin="session",
    )
    db_session.add(query)
    await db_session.commit()
    recorded: list[float] = []
    monkeypatch.setattr(query_service, "record_query_queue_wait", recorded.append)

    await _apply(
        db_session,
        Frame(type=FrameType.QUERY_PROGRESS, payload={"query_id": str(query.id)}),
    )

    await db_session.refresh(query)
    assert query.running_at is not None
    assert recorded == []


@pytest.mark.parametrize("terminal", ["done", "failed", "cancelled"])
async def test_a_late_progress_frame_never_resurrects_a_finished_query(db_session, terminal):
    ws, _ = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session), workspace_id=ws.id, sql="SELECT 1", status=terminal
    )
    db_session.add(query)
    await db_session.commit()

    await _apply(
        db_session,
        Frame(type=FrameType.QUERY_PROGRESS, payload={"query_id": str(query.id)}),
    )

    await db_session.refresh(query)
    assert query.status == terminal
    assert query.running_at is None


async def test_a_second_progress_frame_does_not_move_running_at(db_session):
    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws)
    progress = Frame(type=FrameType.QUERY_PROGRESS, payload={"query_id": str(query.id)})

    await _apply(db_session, progress)
    await db_session.refresh(query)
    first = query.running_at

    await _apply(db_session, progress)
    await db_session.refresh(query)
    assert query.running_at == first


async def test_done_backs_running_at_out_of_duration_when_progress_never_arrived(db_session):
    """A fast query reaches QUERY_DONE without ever emitting QUERY_PROGRESS.

    Leaving running_at null there would report the whole wall-clock as queue wait.
    """
    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws)

    await _apply(
        db_session,
        Frame(
            type=FrameType.QUERY_DONE,
            payload={"query_id": str(query.id), "status": "done", "duration_ms": 2000},
        ),
    )

    await db_session.refresh(query)
    assert query.running_at is not None
    elapsed = (query.finished_at - query.running_at).total_seconds()
    assert elapsed == pytest.approx(2.0, abs=0.1)


async def test_done_falls_back_to_finished_at_without_a_duration(db_session):
    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws)

    await _apply(
        db_session,
        Frame(
            type=FrameType.QUERY_DONE,
            payload={"query_id": str(query.id), "status": "failed", "error": "boom"},
        ),
    )

    await db_session.refresh(query)
    assert query.running_at == query.finished_at


async def test_done_preserves_a_running_at_already_stamped(db_session):
    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws)
    await _apply(
        db_session,
        Frame(type=FrameType.QUERY_PROGRESS, payload={"query_id": str(query.id)}),
    )
    await db_session.refresh(query)
    stamped = query.running_at

    await _apply(
        db_session,
        Frame(
            type=FrameType.QUERY_DONE,
            payload={"query_id": str(query.id), "status": "done", "duration_ms": 5},
        ),
    )

    await db_session.refresh(query)
    assert query.running_at == stamped


async def test_done_hands_its_waiter_the_result_file(db_session):
    """An agent sends a small result with QUERY_DONE; a request here waiting on the
    statement gets the file, and nothing keeps it after."""
    import base64

    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws)
    data = _parquet_bytes("SELECT 42 AS n")
    payload = {
        "query_id": str(query.id),
        "status": "done",
        "row_count": 1,
        "result_parquet": base64.b64encode(data).decode("ascii"),
    }
    with query_service.completion_waiter(query.id) as done:
        await _apply(db_session, Frame(type=FrameType.QUERY_DONE, payload=payload))

    assert done.result_parquet == data
    assert "result_parquet" not in done.row


@pytest.mark.parametrize(
    ("status", "encoded"),
    [("done", "not base64!"), ("done", 42), ("failed", base64.b64encode(b"x").decode())],
)
async def test_an_unusable_result_file_is_dropped(db_session, status, encoded):
    """The waiter then fetches the file from the agent, as it always did."""
    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws)
    payload = {"query_id": str(query.id), "status": status, "result_parquet": encoded}
    with query_service.completion_waiter(query.id) as done:
        await _apply(db_session, Frame(type=FrameType.QUERY_DONE, payload=payload))

    assert done.is_set()
    assert done.result_parquet is None


async def test_a_result_file_with_no_waiter_here_is_ignored(db_session):
    import base64

    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws)
    payload = {
        "query_id": str(query.id),
        "status": "done",
        "result_parquet": base64.b64encode(_parquet_bytes("SELECT 1")).decode("ascii"),
    }
    await _apply(db_session, Frame(type=FrameType.QUERY_DONE, payload=payload))
    await db_session.refresh(query)
    assert query.status == "done"


async def test_done_hands_its_waiter_the_terminal_row(db_session):
    """A request here waiting on the statement is given the row the handler
    committed, so it need not read it back; the row is exactly what a read sees."""
    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws)
    await _apply(
        db_session,
        Frame(type=FrameType.QUERY_PROGRESS, payload={"query_id": str(query.id)}),
    )

    with query_service.completion_waiter(query.id) as done:
        await _apply(
            db_session,
            Frame(
                type=FrameType.QUERY_DONE,
                payload={
                    "query_id": str(query.id),
                    "status": "done",
                    "row_count": 3,
                    "duration_ms": 5,
                    "result_schema": [{"name": "a", "type": "INTEGER"}],
                },
            ),
        )

    assert done.is_set()
    await db_session.refresh(query)
    assert done.row["status"] == "done"
    assert done.row["row_count"] == 3
    assert done.row["result_schema"] == [{"name": "a", "type": "INTEGER"}]
    assert done.row["running_at"] == query.running_at
    assert done.row["finished_at"] == query.finished_at
    assert done.row.keys() == {a.key for a in inspect(Query).column_attrs}


async def test_done_without_a_waiter_does_not_read_the_row_back(db_session):
    """Most completions have no request waiting on them here: they do not pay for
    returning a row whose SQL and profile can be large."""
    from sqlalchemy import event

    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws)
    updates = []

    def capture(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith("UPDATE QUERIES"):
            updates.append(statement)

    engine = db_session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        await _apply(
            db_session,
            Frame(
                type=FrameType.QUERY_DONE,
                payload={"query_id": str(query.id), "status": "done"},
            ),
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert len(updates) == 1
    assert "RETURNING" not in updates[0].upper()


async def test_query_done_upserts_table_stats(db_session):
    ws, catalog = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session),
        workspace_id=ws.id,
        sql="SELECT 1",
        status="running",
        origin="sample",
        probe=_probe("stats", catalog),
    )
    db_session.add(query)
    await db_session.commit()
    await db_session.refresh(query)

    frame = Frame(
        type=FrameType.QUERY_DONE,
        payload={
            "query_id": str(query.id),
            "status": "done",
            "row_count": 20,
            "stats_table": {"catalog": catalog.slug, "schema": "main", "table": "events"},
            "table_row_count": 42,
            "table_size_bytes": None,
        },
    )
    await _apply(db_session, frame)

    meta = (
        await db_session.execute(
            select(TableMetadata).where(
                TableMetadata.catalog_id == catalog.id,
                TableMetadata.schema_name == "main",
                TableMetadata.table_name == "events",
            )
        )
    ).scalar_one()
    assert meta.row_count == 42
    assert meta.size_bytes is None


async def test_query_done_upserts_stats_from_the_ducklake_probe(db_session):
    """The agent names the probe block after the format, so a DuckLake table's
    file count must not be dropped for arriving under a different key."""
    ws, catalog = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session),
        workspace_id=ws.id,
        sql="SELECT 1",
        status="running",
        origin="sample",
        probe=_probe("stats", catalog),
    )
    db_session.add(query)
    await db_session.commit()
    await db_session.refresh(query)

    frame = Frame(
        type=FrameType.QUERY_DONE,
        payload={
            "query_id": str(query.id),
            "status": "done",
            "stats_table": {"catalog": catalog.slug, "schema": "main", "table": "events"},
            "table_row_count": 42,
            "ducklake": {
                "snapshot_id": None,
                "snapshot_at": None,
                "data_file_count": 5,
                "has_deletes": True,
            },
        },
    )
    await _apply(db_session, frame)

    meta = (
        await db_session.execute(
            select(TableMetadata).where(
                TableMetadata.catalog_id == catalog.id,
                TableMetadata.schema_name == "main",
                TableMetadata.table_name == "events",
            )
        )
    ).scalar_one()
    assert meta.row_count == 42
    assert meta.data_file_count == 5
    assert meta.has_deletes is True
    # Left None, not faked: a DuckLake snapshot is catalog-wide.
    assert meta.snapshot_id is None


async def test_query_done_still_reads_the_iceberg_key(db_session):
    """An agent that predates catalog kinds still sends "iceberg"."""
    ws, catalog = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session),
        workspace_id=ws.id,
        sql="SELECT 1",
        status="running",
        origin="sample",
        probe=_probe("stats", catalog),
    )
    db_session.add(query)
    await db_session.commit()
    await db_session.refresh(query)

    frame = Frame(
        type=FrameType.QUERY_DONE,
        payload={
            "query_id": str(query.id),
            "status": "done",
            "stats_table": {"catalog": catalog.slug, "schema": "main", "table": "events"},
            "iceberg": {"data_file_count": 481, "has_deletes": False},
        },
    )
    await _apply(db_session, frame)

    meta = (
        await db_session.execute(
            select(TableMetadata).where(
                TableMetadata.catalog_id == catalog.id,
                TableMetadata.schema_name == "main",
                TableMetadata.table_name == "events",
            )
        )
    ).scalar_one()
    assert meta.data_file_count == 481
    assert meta.has_deletes is False


async def test_query_done_stores_the_iceberg_probe_size(db_session):
    """The probe's sum of live data-file bytes becomes the table's size: the
    Iceberg listing has none, so without it a schema's size read as 0."""
    ws, catalog = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session),
        workspace_id=ws.id,
        sql="SELECT 1",
        status="running",
        origin="sample",
        probe=_probe("stats", catalog),
    )
    db_session.add(query)
    await db_session.commit()
    await db_session.refresh(query)

    frame = Frame(
        type=FrameType.QUERY_DONE,
        payload={
            "query_id": str(query.id),
            "status": "done",
            "stats_table": {"catalog": catalog.slug, "schema": "main", "table": "events"},
            "table_row_count": 59_986_052,
            "table_size_bytes": None,
            "iceberg": {"data_file_count": 481, "data_file_size_bytes": 2_223_533_507},
        },
    )
    await _apply(db_session, frame)

    meta = (
        await db_session.execute(
            select(TableMetadata).where(
                TableMetadata.catalog_id == catalog.id,
                TableMetadata.schema_name == "main",
                TableMetadata.table_name == "events",
            )
        )
    ).scalar_one()
    assert meta.size_bytes == 2_223_533_507


async def test_query_done_persists_profile(db_session):
    ws, _catalog = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session), workspace_id=ws.id, sql="SELECT 1", status="running"
    )
    db_session.add(query)
    await db_session.commit()
    await db_session.refresh(query)

    profile = {
        "summary": {"latency_ms": 12.0, "peak_memory_bytes": 1024, "spill_bytes": 0},
        "tree": {"type": "PROJECTION", "children": []},
    }
    frame = Frame(
        type=FrameType.QUERY_DONE,
        payload={"query_id": str(query.id), "status": "done", "profile": profile},
    )
    await _apply(db_session, frame)
    await db_session.refresh(query)
    assert query.profile == profile


async def test_query_done_persists_result_schema(db_session):
    ws, _catalog = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session), workspace_id=ws.id, sql="SELECT 1", status="running"
    )
    db_session.add(query)
    await db_session.commit()
    await db_session.refresh(query)

    schema = [
        {"name": "ts", "type": "TIMESTAMP WITH TIME ZONE"},
        {"name": "amt", "type": "DECIMAL(38,10)"},
    ]
    frame = Frame(
        type=FrameType.QUERY_DONE,
        payload={"query_id": str(query.id), "status": "done", "result_schema": schema},
    )
    await _apply(db_session, frame)
    await db_session.refresh(query)
    assert query.result_schema == schema


async def test_query_done_without_result_schema_leaves_it_null(db_session):
    """An agent that predates the field reports nothing; the API stores nothing
    rather than deriving a schema from the (lossy) result Parquet."""
    ws, _catalog = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session), workspace_id=ws.id, sql="SELECT 1", status="running"
    )
    db_session.add(query)
    await db_session.commit()
    await db_session.refresh(query)

    frame = Frame(
        type=FrameType.QUERY_DONE,
        payload={"query_id": str(query.id), "status": "done", "row_count": 1},
    )
    await _apply(db_session, frame)
    await db_session.refresh(query)
    assert query.result_schema is None


async def test_session_statement_done_records_statement_metric(db_session):
    from api.config import settings
    from api.metrics import SQL_STATEMENTS

    ws, _catalog = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session),
        workspace_id=ws.id,
        sql="SELECT 1",
        status="running",
        origin="session",
    )
    db_session.add(query)
    await db_session.commit()
    await db_session.refresh(query)

    before = SQL_STATEMENTS.labels(settings.replica_id, "done")._value.get()
    frame = Frame(
        type=FrameType.QUERY_DONE,
        payload={"query_id": str(query.id), "status": "done", "row_count": 1},
    )
    await _apply(db_session, frame)
    await db_session.refresh(query)
    assert query.status == "done"
    assert SQL_STATEMENTS.labels(settings.replica_id, "done")._value.get() == before + 1


async def test_query_done_without_profile_stays_null(db_session):
    ws, _catalog = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session),
        workspace_id=ws.id,
        sql="CREATE TABLE t (x INT)",
        status="running",
    )
    db_session.add(query)
    await db_session.commit()
    await db_session.refresh(query)

    frame = Frame(
        type=FrameType.QUERY_DONE,
        payload={"query_id": str(query.id), "status": "done"},
    )
    await _apply(db_session, frame)
    await db_session.refresh(query)
    assert query.profile is None


async def test_done_frame_records_lineage(db_session):
    """A completed write leaves a lineage edge behind, from the same hook that
    persists table stats and health samples."""
    from api.models.lineage import LineageEdge

    ws, catalog = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session),
        workspace_id=ws.id,
        sql=(
            f"CREATE TABLE {catalog.slug}.analytics.dim "
            f"AS SELECT * FROM {catalog.slug}.analytics.src"
        ),
        status="queued",
        active_catalog=catalog.slug,
    )
    db_session.add(query)
    await db_session.commit()

    await _apply(
        db_session,
        Frame(type=FrameType.QUERY_DONE, payload={"query_id": str(query.id), "status": "done"}),
    )

    edges = (await db_session.execute(select(LineageEdge))).scalars().all()
    assert [(e.source_table, e.target_table) for e in edges] == [("src", "dim")]


async def test_failed_frame_records_no_lineage(db_session):
    from api.models.lineage import LineageEdge

    ws, catalog = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session),
        workspace_id=ws.id,
        sql=(
            f"CREATE TABLE {catalog.slug}.analytics.dim "
            f"AS SELECT * FROM {catalog.slug}.analytics.src"
        ),
        status="queued",
        active_catalog=catalog.slug,
    )
    db_session.add(query)
    await db_session.commit()

    await _apply(
        db_session,
        Frame(
            type=FrameType.QUERY_DONE,
            payload={"query_id": str(query.id), "status": "failed", "error": "boom"},
        ),
    )

    assert (await db_session.execute(select(LineageEdge))).scalars().all() == []


async def test_lineage_failure_does_not_break_frame_handling(db_session, monkeypatch):
    """Lineage runs on the agent's frame-receive path, so it must never be able to
    stall that path — a broken extractor costs an edge, not an agent."""
    from api.models.lineage import LineageEdge

    ws, catalog = await _make_workspace(db_session)
    # A statement that *would* produce an edge, so the assertions below can tell
    # a swallowed failure apart from a patch that never took effect.
    query = Query(
        agent_id=await _agent_id(db_session),
        workspace_id=ws.id,
        sql=(
            f"CREATE TABLE {catalog.slug}.analytics.dim "
            f"AS SELECT * FROM {catalog.slug}.analytics.src"
        ),
        status="queued",
        active_catalog=catalog.slug,
    )
    db_session.add(query)
    await db_session.commit()

    async def boom(*_args, **_kwargs):
        raise RuntimeError("extractor exploded")

    monkeypatch.setattr("api.services.lineage.ingest.record_execution_lineage", boom)

    await _apply(
        db_session,
        Frame(
            type=FrameType.QUERY_DONE,
            payload={"query_id": str(query.id), "status": "done", "row_count": 3},
        ),
    )

    await db_session.refresh(query)
    assert query.status == "done"
    assert query.row_count == 3
    assert (await db_session.execute(select(LineageEdge))).scalars().all() == []


async def _done_with_lineage_spy(db_session, monkeypatch, sql):
    """Finish a query with ``sql``; return what the lineage path read and recorded."""
    from api.models.lineage import LineageEdge
    from api.services.lineage import ingest

    ws, catalog = await _make_workspace(db_session)
    query = Query(
        agent_id=await _agent_id(db_session),
        workspace_id=ws.id,
        sql=sql.format(c=catalog.slug),
        status="queued",
        active_catalog=catalog.slug,
    )
    db_session.add(query)
    await db_session.commit()
    reads = []
    real = ingest.workspace_catalog_context

    async def counting(*args, **kwargs):
        reads.append(1)
        return await real(*args, **kwargs)

    monkeypatch.setattr(ingest, "workspace_catalog_context", counting)
    await _apply(
        db_session,
        Frame(type=FrameType.QUERY_DONE, payload={"query_id": str(query.id), "status": "done"}),
        polaris=object(),
    )
    edges = (await db_session.execute(select(LineageEdge))).scalars().all()
    return len(reads), len(edges)


async def test_a_read_only_statement_skips_lineage_entirely(db_session, monkeypatch):
    """A read establishes no relationship, so there is nothing to look up for it."""
    reads, edges = await _done_with_lineage_spy(
        db_session, monkeypatch, "SELECT * FROM {c}.analytics.src"
    )
    assert (reads, edges) == (0, 0)


async def test_a_script_that_writes_after_a_read_still_records_lineage(db_session, monkeypatch):
    """The skip looks at every statement, not the first: this one starts as a read."""
    reads, edges = await _done_with_lineage_spy(
        db_session,
        monkeypatch,
        "SELECT 1; CREATE TABLE {c}.analytics.dim AS SELECT * FROM {c}.analytics.src",
    )
    assert reads == 1  # read once and shared, not once per caller
    assert edges == 1


async def test_pick_agent_for(db_session):
    ws, _catalog = await _make_workspace(db_session)
    agent = Agent(
        provider="null",
        lifecycle="running",
        name="a",
        status="healthy",
        capabilities={"duckdb_version": "1.5.5", "extensions": ["iceberg", "httpfs"]},
    )
    db_session.add(agent)
    await db_session.commit()
    await db_session.refresh(agent)

    assert await query_service.pick_agent_for(db_session, ws) is None  # not connected

    registry.register(agent.id, object())  # type: ignore[arg-type]
    try:
        picked = await query_service.pick_agent_for(db_session, ws)
        assert picked is not None and picked.id == agent.id
    finally:
        registry.unregister(agent.id)


@pytest.fixture(autouse=True)
def _clear_registry():
    yield
    for cid in list(registry.connected_ids()):
        import uuid

        registry.unregister(uuid.UUID(cid))


# ── frames are bound to the agent that sent them ─────────────────────────────


async def test_another_agents_progress_changes_nothing(db_session):
    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws)

    await query_service.handle_agent_frame(
        db_session,
        Frame(type=FrameType.QUERY_PROGRESS, payload={"query_id": str(query.id), "pct": 50}),
        agent_id=await _agent_id(db_session),
    )

    await db_session.refresh(query)
    assert (query.status, query.progress, query.running_at) == ("queued", None, None)


async def test_another_agents_completion_changes_nothing(db_session):
    """Not the row, not a waiter here, and none of the follow-up writes."""
    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws, status="running")
    payload = {"query_id": str(query.id), "status": "done", "row_count": 9, "result_path": "/r"}
    frame = Frame(type=FrameType.QUERY_DONE, payload=payload)

    with query_service.completion_waiter(query.id) as done:
        await query_service.handle_agent_frame(
            db_session, frame, agent_id=await _agent_id(db_session)
        )

    assert not done.is_set()
    await db_session.refresh(query)
    assert (query.status, query.row_count, query.result_path) == ("running", None, None)
    assert (await db_session.execute(select(TableMetadata))).scalars().all() == []


@pytest.mark.parametrize("ended", ["cancelled", "failed"])
async def test_a_late_completion_keeps_a_run_as_it_ended(db_session, ended):
    ws, _ = await _make_workspace(db_session)
    query = await _queued_query(db_session, ws, status=ended)

    with query_service.completion_waiter(query.id) as done:
        await _apply(
            db_session,
            Frame(
                type=FrameType.QUERY_DONE,
                payload={"query_id": str(query.id), "status": "done", "row_count": 3},
            ),
        )

    assert not done.is_set()
    await db_session.refresh(query)
    assert (query.status, query.row_count) == (ended, None)


async def test_a_cancel_landing_mid_completion_drops_the_session_state(db_session, monkeypatch):
    """The read says running, but the run is cancelled before the conditional
    update: what the handler recorded for the session is rolled back with it."""
    import sqlalchemy as sa

    from api.models.sql_session import SqlSession
    from api.services.result_cache import session as session_cache

    ws, _ = await _make_workspace(db_session)
    agent_id = await _agent_id(db_session)
    session = SqlSession(workspace_id=ws.id, agent_id=agent_id, status="open")
    db_session.add(session)
    await db_session.flush()
    query = await _queued_query(
        db_session, ws, agent_id=agent_id, status="running", origin="session", session_id=session.id
    )

    async def cancel_meanwhile(db, statement, payload):
        await db.execute(
            sa.update(Query).where(Query.id == statement.id).values(status="cancelled")
        )
        await db.commit()
        session_row = await db.get(SqlSession, statement.session_id)
        session_row.cache_state = {"recorded": True}

    monkeypatch.setattr(session_cache, "record_completion", cancel_meanwhile)
    with query_service.completion_waiter(query.id) as done:
        await _apply(
            db_session,
            Frame(type=FrameType.QUERY_DONE, payload={"query_id": str(query.id), "status": "done"}),
        )

    assert not done.is_set()
    await db_session.refresh(query)
    await db_session.refresh(session)
    assert query.status == "cancelled"
    assert session.cache_state is None


@pytest.mark.parametrize(
    "sql", ["INSTALL httpfs", "SELECT * FROM read_parquet('/data/orders.parquet')"]
)
async def test_run_sync_query_refuses_what_the_query_gate_refuses(db_session, monkeypatch, sql):
    """SQL DuckHaven builds passes the same gate as a user's query: a refusal raises
    before a row is written or anything is dispatched."""
    import types
    import uuid

    from api.services.sql_guard import SQLNotAllowed

    ws, _ = await _make_workspace(db_session)

    async def no_dispatch(*args, **kwargs):
        raise AssertionError("a refused statement must not be dispatched")

    monkeypatch.setattr(query_service, "dispatch_query", no_dispatch)

    with pytest.raises(SQLNotAllowed):
        await query_service.run_sync_query(
            db_session,
            workspace=ws,
            agent=types.SimpleNamespace(id=uuid.uuid4()),
            user_id=uuid.uuid4(),
            sql=sql,
            origin="sample",
        )
    assert (await db_session.execute(select(Query))).scalars().all() == []


# ── a probe's result is recorded only for the table it asked about ───────────


class _Socket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, payload: str) -> None:
        self.sent.append(payload)


async def test_dispatch_records_the_probes_it_sends(db_session):
    ws, catalog = await _make_workspace(db_session)
    agent = Agent(
        provider="null",
        lifecycle="running",
        name="a",
        status="healthy",
        capabilities={"duckdb_version": "1.5.5", "extensions": ["httpfs", "iceberg"]},
    )
    db_session.add(agent)
    await db_session.flush()
    registry.register(agent.id, _Socket())  # type: ignore[arg-type]
    query = Query(workspace_id=ws.id, agent_id=agent.id, sql="SELECT 1")
    db_session.add(query)
    await db_session.flush()

    target = {"catalog": catalog.slug, "schema": "main", "table": "events"}
    await query_service.dispatch_query(
        db_session, query, stats_for=target, health_for={**target, "include_orphans": False}
    )

    await db_session.refresh(query)
    assert query.probe == {**_probe("stats", catalog), **_probe("health", catalog)}


# ── an agent can answer before dispatch returns ──────────────────────────────


@pytest_asyncio.fixture
async def own_connections(tmp_path):
    """Sessions on connections of their own, each seeing only what another has
    committed, as on Postgres. The in-memory database shares one connection."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'dispatch.db'}", connect_args={"timeout": 30}
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _wal(connection, _record):
        connection.execute("PRAGMA journal_mode=WAL")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


class _AnsweringAgent:
    """An agent that finishes each query before its send returns, as one with a
    warm connection can, reporting from a session of its own."""

    def __init__(self, sessions, agent_id: uuid.UUID) -> None:
        self.sessions, self.agent_id = sessions, agent_id

    async def send_text(self, payload: str) -> None:
        frame = Frame.model_validate_json(payload)
        for sent in frame.payload.get("queries") or [frame.payload]:
            done = Frame(
                type=FrameType.QUERY_DONE,
                payload={"query_id": sent["query_id"], "status": "done", "row_count": 1},
            )
            async with self.sessions() as db:
                await query_service.handle_agent_frame(db, done, agent_id=self.agent_id)


async def _dispatchable(db) -> tuple[Query, Agent]:
    ws, _ = await _make_workspace(db)
    agent = Agent(
        provider="null",
        lifecycle="running",
        name="warm",
        status="healthy",
        capabilities={
            "duckdb_version": "1.5.5",
            "extensions": ["httpfs", "iceberg"],
            "protocol_features": ["batch_dispatch"],
        },
    )
    db.add(agent)
    await db.commit()
    query = Query(workspace_id=ws.id, agent_id=agent.id, sql="SELECT 1")
    db.add(query)
    await db.flush()
    return query, agent


@pytest.mark.parametrize("batched", [False, True])
async def test_an_answer_that_comes_before_dispatch_returns_is_applied(own_connections, batched):
    async with own_connections() as db:
        query, agent = await _dispatchable(db)
        registry.register(agent.id, _AnsweringAgent(own_connections, agent.id))  # type: ignore[arg-type]
        try:
            if batched:
                assert await query_service.dispatch_batch(db, [query]) == [None]
            else:
                await query_service.dispatch_query(db, query)
        finally:
            registry.unregister(agent.id)

    async with own_connections() as db:
        row = await db.get(Query, query.id)
    assert (row.status, row.row_count) == ("done", 1)


async def test_a_frame_that_was_never_sent_leaves_its_run_failed(own_connections, monkeypatch):
    """The row is committed before the send, so a caller that lets its session
    roll back after a failed send must not leave a run queued for good."""

    async def unreachable(db, agent_id, payload):
        return False

    monkeypatch.setattr(query_service, "send_to_agent", unreachable)
    async with own_connections() as db:
        query, agent = await _dispatchable(db)
        registry.register(agent.id, _Socket())  # type: ignore[arg-type]
        try:
            with pytest.raises(query_service.AgentUnavailable):
                await query_service.dispatch_query(db, query)
        finally:
            registry.unregister(agent.id)
        await db.rollback()

    async with own_connections() as db:
        row = await db.get(Query, query.id)
    assert (row.status, row.error) == ("failed", "Agent not connected")
    assert row.finished_at is not None


def _stats_done(query, catalog_slug: str) -> Frame:
    return Frame(
        type=FrameType.QUERY_DONE,
        payload={
            "query_id": str(query.id),
            "status": "done",
            "stats_table": {"catalog": catalog_slug, "schema": "main", "table": "events"},
            "table_row_count": 42,
        },
    )


@pytest.mark.parametrize("probed", ["another table", "nothing"])
async def test_stats_for_a_table_not_probed_write_nothing(db_session, probed):
    ws, catalog = await _make_workspace(db_session)
    probe = _probe("stats", catalog, table="orders") if probed == "another table" else None
    query = await _queued_query(db_session, ws, status="running", probe=probe)

    await _apply(db_session, _stats_done(query, catalog.slug))

    assert (await db_session.execute(select(TableMetadata))).scalars().all() == []


async def test_stats_for_a_catalog_the_workspace_does_not_attach_write_nothing(db_session):
    ws, _ = await _make_workspace(db_session)
    owner = User(email="other@test.local", password_hash=hash_password("pw"), name="O", role="user")
    db_session.add(owner)
    await db_session.flush()
    _, foreign = await seed_workspace(db_session, user_id=owner.id, slug="other-ws", name="Other")
    query = await _queued_query(db_session, ws, status="running", probe=_probe("stats", foreign))

    await _apply(db_session, _stats_done(query, foreign.slug))

    assert (await db_session.execute(select(TableMetadata))).scalars().all() == []
