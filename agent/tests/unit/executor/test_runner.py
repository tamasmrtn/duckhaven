import time

import pytest

from agent.executor.runner import _result_schema, run_query_sync
from agent.executor.supervisor import run_query

# The admission manager normally supplies per-query sizing; tests that don't
# exercise sizing pass a fixed slice via this helper.
_MEM = 1024**3
_THREADS = 2


def _run(sql, result_path, **kwargs):
    kwargs.setdefault("memory_bytes", _MEM)
    kwargs.setdefault("threads", _THREADS)
    return run_query_sync(sql, result_path, **kwargs)


def test_simple_select_produces_parquet(tmp_path):
    result_path = tmp_path / "out.parquet"
    stats = _run("SELECT 42 AS answer", result_path)
    assert result_path.exists()
    assert stats["row_count"] == 1
    assert stats["wrote_result"] is True
    assert stats["duration_ms"] >= 0


def test_select_reports_result_bytes(tmp_path):
    """A materialized SELECT reports the Parquet result file's size."""
    result_path = tmp_path / "out.parquet"
    stats = _run("SELECT * FROM range(100) t(x)", result_path)
    assert stats["result_bytes"] == result_path.stat().st_size
    assert stats["result_bytes"] > 0


def test_ddl_runs_without_result_file(tmp_path):
    """Pure DDL executes but writes no Parquet and reports zero rows."""
    result_path = tmp_path / "out.parquet"
    stats = _run("CREATE TABLE t (x INT)", result_path)
    assert not result_path.exists()
    assert stats["wrote_result"] is False
    assert stats["row_count"] == 0
    assert stats["result_bytes"] is None
    assert stats["result_schema"] is None


def test_result_schema_reports_duckdb_type_spellings(tmp_path):
    """The reported types are DuckDB's own logical-type spellings, including
    parameterized and nested ones (the same strings DESCRIBE prints)."""
    result_path = tmp_path / "out.parquet"
    stats = _run(
        """
        SELECT
          TIMESTAMPTZ '2024-03-01 12:00:00+01' AS ts_tz,
          123.4567::DECIMAL(38,10) AS dec,
          'abc'::BLOB AS b,
          [1, 2, 3] AS lst,
          {'a': 1, 'b': 'x'} AS st,
          MAP {'k': 1} AS mp,
          NULL::INTEGER AS n
        """,
        result_path,
    )
    assert stats["result_schema"] == [
        {"name": "ts_tz", "type": "TIMESTAMP WITH TIME ZONE"},
        {"name": "dec", "type": "DECIMAL(38,10)"},
        {"name": "b", "type": "BLOB"},
        {"name": "lst", "type": "INTEGER[]"},
        {"name": "st", "type": "STRUCT(a INTEGER, b VARCHAR)"},
        {"name": "mp", "type": "MAP(VARCHAR, INTEGER)"},
        {"name": "n", "type": "INTEGER"},
    ]


def test_result_schema_survives_the_lossy_parquet_write(tmp_path):
    """The types come off the relation, not the Parquet file.

    DuckDB's Parquet writer degrades these four (HUGEINT is kept exact, but as
    DECIMAL(38,0)), so a schema derived from the materialized file would report
    the wrong type.
    """
    result_path = tmp_path / "out.parquet"
    stats = _run(
        "SELECT 123456789012345678901::HUGEINT AS h, 'e'::ENUM('e', 'f') AS en, "
        "[1, 2]::INT[2] AS arr, bitstring('0101', 4) AS bs",
        result_path,
    )
    assert stats["result_schema"] == [
        {"name": "h", "type": "HUGEINT"},
        {"name": "en", "type": "ENUM('e', 'f')"},
        {"name": "arr", "type": "INTEGER[2]"},
        {"name": "bs", "type": "BIT"},
    ]

    import duckdb

    conn = duckdb.connect()
    try:
        readback = conn.sql(f"SELECT * FROM read_parquet('{result_path}')")
        # What the API would have derived instead, had it read the file.
        assert [str(t) for t in readback.types] == [
            "DECIMAL(38,0)",
            "VARCHAR",
            "INTEGER[]",
            "VARCHAR",
        ]
    finally:
        conn.close()


def _read_back(result_path):
    import duckdb

    conn = duckdb.connect()
    try:
        rel = conn.sql(f"SELECT * FROM read_parquet('{result_path}')")
        return rel.columns, [str(t) for t in rel.types], rel.fetchall()
    finally:
        conn.close()


def test_wide_integers_are_written_exactly(tmp_path):
    """Parquet has no 128-bit integer; the default writer rounds HUGEINT through
    DOUBLE. `sum(BIGINT)` is HUGEINT, so this is every large aggregate."""
    from decimal import Decimal

    result_path = tmp_path / "out.parquet"
    stats = _run(
        "SELECT sum(x) AS total, 12345678901234567890123::HUGEINT AS h, "
        "18446744073709551617::UHUGEINT AS u "
        "FROM (VALUES (9007199254740993::BIGINT), (1::BIGINT)) t(x)",
        result_path,
    )
    _, types, rows = _read_back(result_path)
    assert types == ["DECIMAL(38,0)"] * 3
    assert rows == [
        (Decimal(9007199254740994), Decimal("12345678901234567890123"), Decimal(2**64 + 1))
    ]
    assert [c["type"] for c in stats["result_schema"]] == ["HUGEINT", "HUGEINT", "UHUGEINT"]


def test_nested_wide_integers_are_written_exactly(tmp_path):
    from decimal import Decimal

    result_path = tmp_path / "out.parquet"
    _run(
        "SELECT [12345678901234567890123::HUGEINT] AS l, "
        "{'x': 2::HUGEINT, 'HUGEINT': 'y'} AS s, MAP {1::HUGEINT: 2::UHUGEINT} AS m",
        result_path,
    )
    _, types, rows = _read_back(result_path)
    # The struct field named HUGEINT is a name, not a type: it keeps its VARCHAR.
    assert types == [
        "DECIMAL(38,0)[]",
        "STRUCT(x DECIMAL(38,0), HUGEINT VARCHAR)",
        "MAP(DECIMAL(38,0), DECIMAL(38,0))",
    ]
    assert rows == [
        (
            [Decimal("12345678901234567890123")],
            {"x": Decimal(2), "HUGEINT": "y"},
            {Decimal(1): Decimal(2)},
        )
    ]


def test_odd_and_duplicate_names_survive_the_exact_write(tmp_path):
    result_path = tmp_path / "out.parquet"
    stats = _run('SELECT 1::HUGEINT AS "we""ird.x", 2::HUGEINT AS a, 3 AS a', result_path)
    columns, _, rows = _read_back(result_path)
    assert columns[0] == 'we"ird.x'
    assert rows == [(1, 2, 3)]
    assert [c["name"] for c in stats["result_schema"]] == ['we"ird.x', "a", "a"]


def test_a_hugeint_past_38_digits_fails_and_leaves_no_file(tmp_path):
    """Rounding silently is what this replaced; failing says how to get the value."""
    import duckdb

    result_path = tmp_path / "out.parquet"
    with pytest.raises(duckdb.ConversionException, match="CAST that column to VARCHAR"):
        _run("SELECT 170141183460469231731687303715884105727::HUGEINT AS big", result_path)
    assert not result_path.exists()


def test_result_schema_is_read_before_the_result_is_written(tmp_path, monkeypatch):
    """DuckDB 2.0 re-binds an executed relation the next time its types are read,
    which costs a full bind of the query; read before the write, they are free."""
    from agent.executor import runner

    calls = []
    real_schema, real_write = runner._result_schema, runner._write_result
    monkeypatch.setattr(
        runner, "_result_schema", lambda rel: calls.append("schema") or real_schema(rel)
    )
    monkeypatch.setattr(
        runner, "_write_result", lambda rel, path: calls.append("write") or real_write(rel, path)
    )

    stats = _run("SELECT 1 AS x", tmp_path / "out.parquet")

    assert calls == ["schema", "write"]
    assert stats["result_schema"] == [{"name": "x", "type": "INTEGER"}]


def test_result_schema_capture_failure_degrades_to_none():
    """A capture failure yields no schema rather than failing the query."""

    class Broken:
        columns = ["a"]

        @property
        def types(self):
            raise RuntimeError("relation gone")

    assert _result_schema(Broken()) is None


def test_dml_reports_affected_count(tmp_path):
    """A multi-statement DDL+DML script runs directly and reports the affected
    row count from the final statement (no result file)."""
    result_path = tmp_path / "out.parquet"
    stats = _run(
        "CREATE TABLE t (x INT); INSERT INTO t VALUES (1), (2), (3)",
        result_path,
    )
    assert not result_path.exists()
    assert stats["wrote_result"] is False
    assert stats["row_count"] == 3


def test_multiple_rows(tmp_path):
    result_path = tmp_path / "out.parquet"
    stats = _run("SELECT unnest([1,2,3]) AS n", result_path)
    assert stats["row_count"] == 3


@pytest.mark.parametrize(("mem_bytes", "threads"), [(4 * 1024**3, 3), (16 * 1024**3, 8)])
def test_duckdb_pinned_to_granted_slice(tmp_path, mem_bytes, threads):
    """Every session pins DuckDB memory_limit AND threads to the slice the
    admission manager granted -- never a static default, and never DuckDB's
    cgroup-blind default thread count."""
    result_path = tmp_path / "out.parquet"
    run_query_sync(
        "SELECT current_setting('memory_limit') AS m, current_setting('threads') AS t",
        result_path,
        memory_bytes=mem_bytes,
        threads=threads,
    )
    import duckdb

    row = duckdb.connect().execute(f"SELECT * FROM read_parquet('{result_path}')").fetchone()
    mem_setting, threads_setting = row
    assert int(threads_setting) == threads
    # Asserted against the granted bytes directly, NOT by round-tripping the same
    # expression the runner uses: that only proves the runner agrees with itself.
    # It did, while handing DuckDB a `GB` suffix for a value computed in GiB --
    # DuckDB reads GB as 10**9, so every slot was ~7% smaller than granted.
    # The parametrized sizes are whole GiB, which DuckDB displays exactly.
    assert mem_setting == f"{mem_bytes // 1024**3}.0 GiB"


class _RecordingConn:
    """A real DuckDB connection that records the SQL it is asked to run."""

    def __init__(self) -> None:
        import duckdb

        self.conn = duckdb.connect()
        self.sql: list[str] = []

    def execute(self, sql: str):
        self.sql.append(sql)
        return self.conn.execute(sql)

    def sets(self) -> int:
        return sum(s.startswith("SET memory_limit") for s in self.sql)


def test_an_unchanged_memory_limit_is_not_set_again():
    """The first SET after a query costs milliseconds even for the same value,
    and a held session applies the same value before and after every statement."""
    from agent.executor.runner import apply_memory_limit

    conn = _RecordingConn()
    apply_memory_limit(conn, 2 * 1024**3)
    apply_memory_limit(conn, 2 * 1024**3)
    assert conn.sets() == 1

    apply_memory_limit(conn, 3 * 1024**3)
    assert conn.sets() == 2
    assert conn.conn.execute("SELECT current_setting('memory_limit')").fetchone()[0] == "3.0 GiB"


def test_a_memory_limit_changed_behind_its_back_is_set_again():
    """The sandbox leaves memory_limit writable, so a statement could move it; the
    next apply must put the granted value back rather than trust what it set."""
    from agent.executor.runner import apply_memory_limit

    conn = _RecordingConn()
    apply_memory_limit(conn, 2 * 1024**3)
    conn.conn.execute("SET memory_limit='8GiB'")

    apply_memory_limit(conn, 2 * 1024**3)

    assert conn.sets() == 2
    assert conn.conn.execute("SELECT current_setting('memory_limit')").fetchone()[0] == "2.0 GiB"


def test_a_new_connection_gets_its_memory_limit_set():
    from agent.executor.runner import apply_memory_limit

    first, second = _RecordingConn(), _RecordingConn()
    apply_memory_limit(first, 2 * 1024**3)
    apply_memory_limit(second, 2 * 1024**3)
    assert (first.sets(), second.sets()) == (1, 1)


async def test_timeout_interrupts_running_query(tmp_path):
    """A wall-clock timeout interrupts the in-flight DuckDB query (G-D2-a):
    the call raises TimeoutError far sooner than the query would complete on
    its own, proving the interrupt stopped real work rather than just the
    awaiting coroutine."""
    result_path = tmp_path / "out.parquet"
    # A 10^12-row cross join with a per-row computation: minutes of work if it
    # ran to completion, so finishing under the budget can only mean interrupt.
    sql = "SELECT sum(t1.range + t2.range) FROM range(1000000) t1, range(1000000) t2"

    start = time.monotonic()
    with pytest.raises(TimeoutError):
        await run_query(sql, result_path, timeout_s=0.5, memory_bytes=_MEM, threads=_THREADS)
    elapsed = time.monotonic() - start
    assert elapsed < 10, f"interrupt did not stop the query promptly ({elapsed:.1f}s)"


def test_invalid_sql_raises(tmp_path):
    result_path = tmp_path / "out.parquet"
    with pytest.raises(Exception):
        _run("THIS IS NOT VALID SQL !!!", result_path)


def test_empty_result_produces_zero_rows(tmp_path):
    result_path = tmp_path / "out.parquet"
    stats = _run("SELECT 1 WHERE 1=0", result_path)
    assert result_path.exists()
    assert stats["row_count"] == 0


# DuckDB reports all of these as StatementType.SELECT, so they reach the
# materialize path -- but none of them is a legal source for `COPY (...) TO`,
# which accepts only a table name or a query. Materializing them by string-
# building a COPY therefore failed with a ParserException instead of returning
# rows; `DESCRIBE` broke `dbt snapshot` outright. Wrapping the body in
# `SELECT * FROM (...)` rescues the first three but NOT `PRAGMA`, which is why
# the runner materializes through the relational API instead.
@pytest.mark.parametrize(
    ("sql", "expected_rows"),
    [
        ("DESCRIBE (SELECT 1 AS a, 2 AS b)", 2),
        ("DESCRIBE SELECT 1 AS a", 1),
        ("SHOW DATABASES", 1),
        ("SUMMARIZE SELECT 1 AS a", 1),
        ("PRAGMA version", 1),
        ("PRAGMA database_list", 1),
    ],
)
def test_select_shaped_meta_statements_materialize(tmp_path, sql, expected_rows):
    """Statements DuckDB types as SELECT return a result grid, not a parser error."""
    result_path = tmp_path / "out.parquet"
    stats = _run(sql, result_path)
    assert result_path.exists()
    assert stats["wrote_result"] is True
    assert stats["row_count"] == expected_rows


def test_describe_result_carries_the_column_metadata(tmp_path):
    """The materialized DESCRIBE holds DuckDB's real describe columns -- the
    metadata dbt/dlt read for column schema and schema evolution."""
    import duckdb

    result_path = tmp_path / "out.parquet"
    _run("DESCRIBE (SELECT 1 AS a, 'x' AS b)", result_path)
    rows = duckdb.connect().execute(
        f"SELECT column_name, column_type FROM read_parquet('{result_path}') ORDER BY column_name"
    )
    assert rows.fetchall() == [("a", "INTEGER"), ("b", "VARCHAR")]


def test_select_profile_reports_true_result_row_count(tmp_path):
    """DuckDB's profile reports the copy's returned-row count (1), not the
    SELECT's result size, so the runner overwrites `rows_returned` with the true
    count. Guards that fixup -- and the result_bytes accounting beside it."""
    result_path = tmp_path / "out.parquet"
    stats = _run("SELECT * FROM range(37) t(n)", result_path)
    assert stats["row_count"] == 37
    assert stats["profile"] is not None
    assert stats["profile"]["summary"]["rows_returned"] == 37
    assert stats["result_bytes"] == result_path.stat().st_size


def test_iceberg_metadata_parses_snapshot_and_deletes():
    """The probe maps iceberg_snapshots + iceberg_metadata rows to the wire
    shape, classifying data/delete files via the newer `manifest_content`."""
    from agent.executor.runner import _iceberg_metadata

    conn = _HealthConn(
        files=[("s3://b/t/data/a.parquet", "m1", 100), ("s3://b/t/data/b.parquet", "m1", 200)],
        delete_files=[("DELETE", "s3://b/t/data/d.parquet", "m2", 4096)],
    )
    meta = _iceberg_metadata(conn, "cat", "analytics", "events")
    assert meta["snapshot_id"] == 123456789
    assert meta["snapshot_at"].startswith("2024-")
    assert meta["data_file_count"] == 2
    # The extension's size column, data files only: deletes are not the table's data.
    assert meta["data_file_size_bytes"] == 300
    assert meta["has_deletes"] is True
    assert conn.footer_reads == []  # sizes were listed, so no footer was read


def test_iceberg_metadata_legacy_content_schema_sizes_from_footers():
    """Older extensions classify via `content` (DATA/POSITION_DELETES/...), and
    none that DuckHaven pins exposes a size column: the size comes from the
    data files' Parquet footers."""
    from agent.executor.runner import _iceberg_metadata

    conn = _HealthConn(
        files=[("s3://b/t/data/a.parquet", "m1", None), ("s3://b/t/data/b.parquet", "m1", None)],
        delete_files=[("POSITION_DELETES", "s3://b/t/data/d.parquet", "m2", None)],
        columns=("content", "file_path", "manifest_path"),
        parquet_sizes=[("a.parquet", 1_000), ("b.parquet", 3_000), ("d.parquet", 99)],
    )
    meta = _iceberg_metadata(conn, "cat", "analytics", "events")
    assert meta["data_file_count"] == 2
    assert meta["has_deletes"] is True
    assert meta["data_file_size_bytes"] == 4_000
    # Only data files are read, never the delete file.
    assert conn.footer_reads == [["s3://b/t/data/a.parquet", "s3://b/t/data/b.parquet"]]


def test_iceberg_metadata_samples_footers_on_a_wide_table():
    """Opening a table must stay cheap: past the probe's cap it reads an evenly
    spaced sample of footers and scales the total."""
    from agent.executor.runner import _PROBE_FOOTER_READS, _iceberg_metadata

    count = _PROBE_FOOTER_READS * 3 + 7
    files = [(f"s3://b/t/data/{i}.parquet", "m1", None) for i in range(count)]
    conn = _HealthConn(
        files=files,
        columns=("manifest_content", "file_path", "manifest_path"),
        parquet_sizes=[(f"{i}.parquet", 1_000) for i in range(count)],
    )
    meta = _iceberg_metadata(conn, "cat", "analytics", "events")
    assert len(conn.footer_reads[0]) == _PROBE_FOOTER_READS
    assert meta["data_file_size_bytes"] == 1_000 * count


def test_iceberg_metadata_keeps_its_counts_when_footers_fail():
    """A failed footer read leaves the size unknown, not the whole probe."""
    from agent.executor.runner import _iceberg_metadata

    class NoFooters(_HealthConn):
        def execute(self, sql, *args):
            if "parquet_file_metadata" in sql:
                raise RuntimeError("HTTP 403")
            return super().execute(sql, *args)

    conn = NoFooters(
        files=[("s3://b/t/data/a.parquet", "m1", None)],
        columns=("manifest_content", "file_path", "manifest_path"),
    )
    meta = _iceberg_metadata(conn, "cat", "analytics", "events")
    assert meta["data_file_count"] == 1
    assert meta["has_deletes"] is False
    assert meta["data_file_size_bytes"] is None


def test_iceberg_metadata_and_deep_health_agree_on_a_tables_size():
    """Both probes size data files through the same code, so the table's size
    in the catalog and its bytes on the health page are the same figure."""
    from agent.executor.runner import _iceberg_metadata, collect_table_health

    files = [(f"s3://b/t/data/{i}.parquet", "m1", None) for i in range(5)]
    kwargs = {
        "files": files,
        "listed": [f[0] for f in files],
        "columns": ("manifest_content", "file_path", "manifest_path"),
        "parquet_sizes": [(f"{i}.parquet", 1_000 * (i + 1)) for i in range(5)],
    }
    meta = _iceberg_metadata(_HealthConn(**kwargs), "cat", "analytics", "events")
    health = collect_table_health(
        _HealthConn(**kwargs),
        "cat",
        "analytics",
        "events",
        target_file_bytes=128 * 1024**2,
        include_orphans=True,
    )
    assert meta["data_file_size_bytes"] == health["total_data_bytes"] == 15_000


def test_iceberg_metadata_best_effort_on_failure():
    """A probe failure (e.g. an older iceberg extension) degrades to all-null."""
    from agent.executor.runner import _iceberg_metadata

    class BoomConn:
        def execute(self, sql):
            raise RuntimeError("no such function: iceberg_snapshots")

    assert _iceberg_metadata(BoomConn(), "cat", "analytics", "events") == {
        "snapshot_id": None,
        "snapshot_at": None,
        "data_file_count": None,
        "data_file_size_bytes": None,
        "has_deletes": None,
    }


def test_ducklake_health_reports_file_and_snapshot_metrics():
    """The DuckLake probe fills the same keys as the Iceberg one."""
    from agent.executor.runner import collect_ducklake_table_health

    class FakeConn:
        def execute(self, sql, params=None):
            if "ducklake_snapshots" in sql:
                self._row = (19, 0.4571759)
            elif "ducklake_list_files" in sql:
                # 5 files, 2.2 GB, 444 MB average, 1 under target.
                self._row = (5, 2223533507, 444706701, 1)
            elif "ducklake_data_file" in sql:  # the table-scoped snapshot lookup
                self._row = (10,)
            else:  # pragma: no cover
                raise AssertionError(sql)
            return self

        def fetchone(self):
            return self._row

    health = collect_ducklake_table_health(
        FakeConn(),
        "lake",
        "sf10",
        "lineitem",
        target_file_bytes=128 * 1024**2,
        metadata_schema="cat_lake",
    )
    # Catalog-scoped, matching expiry.
    assert health["snapshot_count"] == 19
    assert health["oldest_snapshot_age_days"] == 0.4572
    # Table-scoped: the scanner compares this to decide whether to re-probe.
    assert health["snapshot_id"] == 10
    assert health["data_file_count"] == 5
    assert health["total_data_bytes"] == 2223533507
    assert health["avg_file_bytes"] == 444706701
    assert health["small_file_ratio"] == 0.2
    # No DuckLake counterpart (metadata is Postgres rows), so the manifest
    # rewrite drops out rather than prescribing a command that does not exist.
    assert health["manifest_count"] is None
    assert health["metadata_bytes"] is None
    # Orphans need the deep tier and a metadata schema.
    assert health["orphan_file_count"] is None


def _ducklake_metadata(changes: list[tuple[int, str]], data_file_begin: int | None = None):
    """A DuckDB database laid out like a DuckLake catalog's Postgres metadata.

    Table 6 is ``s.events``; table 13 is ``s.other``, to show that a token for
    one table is not read as a change to another.
    """
    import duckdb

    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS \"__ducklake_metadata_c\"")
    con.execute('CREATE SCHEMA "__ducklake_metadata_c".cat')
    meta = '"__ducklake_metadata_c".cat'
    con.execute(f"CREATE TABLE {meta}.ducklake_schema(schema_id BIGINT, schema_name VARCHAR)")
    con.execute(
        f"CREATE TABLE {meta}.ducklake_table(table_id BIGINT, schema_id BIGINT, "
        "table_name VARCHAR, begin_snapshot BIGINT, end_snapshot BIGINT)"
    )
    for name in ("ducklake_data_file", "ducklake_delete_file"):
        con.execute(
            f"CREATE TABLE {meta}.{name}(table_id BIGINT, begin_snapshot BIGINT, "
            "end_snapshot BIGINT)"
        )
    con.execute(
        f"CREATE TABLE {meta}.ducklake_snapshot_changes(snapshot_id BIGINT, changes_made VARCHAR)"
    )
    con.execute(f"INSERT INTO {meta}.ducklake_schema VALUES (1, 's')")
    con.execute(
        f"INSERT INTO {meta}.ducklake_table VALUES (6, 1, 'events', 10, NULL), "
        "(13, 1, 'other', 12, NULL)"
    )
    if data_file_begin is not None:
        con.execute(f"INSERT INTO {meta}.ducklake_data_file VALUES (6, {data_file_begin}, NULL)")
    for snapshot_id, made in changes:
        con.execute(
            f"INSERT INTO {meta}.ducklake_snapshot_changes VALUES (?, ?)", [snapshot_id, made]
        )
    return con


def test_ducklake_table_snapshot_follows_a_schema_change_after_the_last_write():
    """An ALTER leaves no file or table row, only a token, and it is a change."""
    from agent.executor.runner import _ducklake_table_snapshot

    con = _ducklake_metadata(
        [(11, "inserted_into_table:6"), (12, "altered_table:6"), (13, "altered_table:6")],
        data_file_begin=11,
    )
    assert _ducklake_table_snapshot(con, "c", "s", "events", metadata_schema="cat") == 13


def test_ducklake_table_snapshot_follows_an_inlined_write():
    from agent.executor.runner import _ducklake_table_snapshot

    con = _ducklake_metadata([(11, "inserted_into_table:6"), (14, "inlined_insert:6")], 11)
    assert _ducklake_table_snapshot(con, "c", "s", "events", metadata_schema="cat") == 14


def test_ducklake_table_snapshot_ignores_other_tables_tokens():
    """`altered_table:60`, `altered_table:13` and a commit naming another table
    are not changes to table 6."""
    from agent.executor.runner import _ducklake_table_snapshot

    con = _ducklake_metadata(
        [
            (11, "inserted_into_table:6"),
            (12, "altered_table:13"),
            (13, "altered_table:60,inlined_insert:13"),
            (14, "altered_table:16"),
        ],
        data_file_begin=11,
    )
    assert _ducklake_table_snapshot(con, "c", "s", "events", metadata_schema="cat") == 11


def test_ducklake_health_is_best_effort_per_field():
    """A failing probe costs its own fields only."""
    from agent.executor.runner import collect_ducklake_table_health

    class HalfBrokenConn:
        def execute(self, sql, params=None):
            if "ducklake_snapshots" in sql:
                raise RuntimeError("no such function: ducklake_snapshots")
            self._row = (3, 300, 100, 0)
            return self

        def fetchone(self):
            return self._row

    health = collect_ducklake_table_health(
        HalfBrokenConn(), "lake", "analytics", "events", target_file_bytes=1024
    )
    assert health["snapshot_count"] is None
    assert health["data_file_count"] == 3
    assert health["small_file_ratio"] == 0.0


def test_ducklake_health_counts_orphans_exactly_on_the_deep_tier():
    """DuckLake schedules superseded files, so the count is exact."""
    from agent.executor.runner import collect_ducklake_table_health

    class FakeConn:
        def execute(self, sql, params=None):
            if "ducklake_snapshots" in sql:
                self._row = (2, 2, 1.0)
            elif "ducklake_list_files" in sql:
                self._row = (4, 4000, 1000, 0)
            elif "ducklake_files_scheduled_for_deletion" in sql:
                assert "__ducklake_metadata_lake" in sql
                assert params == ["analytics", "events"]
                self._row = (3,)
            elif "ducklake_data_file" in sql:  # the table-scoped snapshot lookup
                self._row = (7,)
            else:  # pragma: no cover
                raise AssertionError(sql)
            return self

        def fetchone(self):
            return self._row

    health = collect_ducklake_table_health(
        FakeConn(),
        "lake",
        "analytics",
        "events",
        target_file_bytes=128 * 1024**2,
        metadata_schema="cat_lake",
        include_orphans=True,
    )
    assert health["orphan_file_count"] == 3
    # No size column, so bytes use the live average; the count is exact.
    assert health["orphan_bytes"] == 3000


def test_health_probe_picks_the_probe_for_the_catalogs_kind(tmp_path, monkeypatch):
    """The Iceberg functions produced an all-null sample for every DuckLake
    table, and it must not require a Polaris block a DuckLake-only workspace
    does not have."""
    from agent.executor import runner as runner_module

    calls: list[str] = []

    def fake_ducklake(conn, catalog, schema, table, **kwargs):
        calls.append("ducklake")
        return {"catalog": catalog, "schema": schema, "table": table, "data_file_count": 5}

    def fake_iceberg(conn, catalog, schema, table, **kwargs):
        calls.append("iceberg")
        return {"catalog": catalog, "schema": schema, "table": table}

    monkeypatch.setattr(runner_module, "collect_ducklake_table_health", fake_ducklake)
    monkeypatch.setattr(runner_module, "collect_table_health", fake_iceberg)
    stats = _run(
        "SELECT 1",
        tmp_path / "out.parquet",
        catalogs=[{"slug": "memory", "kind": "ducklake", "metadata_schema": "cat_memory"}],
        health_for={"catalog": "memory", "schema": "main", "table": "events"},
    )

    assert calls == ["ducklake"]
    assert stats["health"]["data_file_count"] == 5


def test_ducklake_metadata_counts_files_and_deletes():
    """Both counts come from one ducklake_list_files pass."""
    from agent.executor.runner import _ducklake_metadata

    class FakeConn:
        def execute(self, sql, params=None):
            assert "ducklake_list_files" in sql
            assert params == ["cat", "events", "analytics"]
            self._row = (5, True)
            return self

        def fetchone(self):
            return self._row

    meta = _ducklake_metadata(FakeConn(), "cat", "analytics", "events")
    assert meta["data_file_count"] == 5
    assert meta["has_deletes"] is True
    # Catalog-wide commits; never faked as per-table.
    assert meta["snapshot_id"] is None
    assert meta["snapshot_at"] is None


def test_ducklake_metadata_best_effort_on_failure():
    """A probe failure degrades to all-null."""
    from agent.executor.runner import _ducklake_metadata

    class BoomConn:
        def execute(self, sql, params=None):
            raise RuntimeError("no such function: ducklake_list_files")

    assert _ducklake_metadata(BoomConn(), "cat", "analytics", "events") == {
        "snapshot_id": None,
        "snapshot_at": None,
        "data_file_count": None,
        "has_deletes": None,
    }


def test_catalog_kind_resolves_by_slug():
    """The probe picks its format from the target catalog."""
    from agent.executor.runner import _catalog_kind

    catalogs = [
        {"slug": "berg", "kind": "iceberg_polaris"},
        {"slug": "lake", "kind": "ducklake"},
        {"slug": "legacy"},
    ]
    assert _catalog_kind(catalogs, "lake") == "ducklake"
    assert _catalog_kind(catalogs, "berg") == "iceberg_polaris"
    # A pre-kinds attach entry, and an un-attached slug, both mean Iceberg.
    assert _catalog_kind(catalogs, "legacy") == "iceberg_polaris"
    assert _catalog_kind(catalogs, "absent") == "iceberg_polaris"


def test_stats_for_skips_the_iceberg_probe_on_a_ducklake_catalog(tmp_path):
    """The Iceberg probe fails with "is not an Iceberg table" on every field,
    leaving file counts empty and logging two warnings per table."""
    result_path = tmp_path / "out.parquet"

    def seed(conn):
        conn.execute("CREATE TABLE main.events AS SELECT * FROM range(3) t(id)")

    stats = _run(
        "SELECT * FROM main.events",
        result_path,
        catalogs=[{"slug": "memory", "kind": "ducklake"}],
        polaris={"endpoint": "http://polaris:8181/api/catalog"},
        stats_for={"catalog": "memory", "schema": "main", "table": "events"},
        on_connect=seed,
    )
    # The row count is format-agnostic.
    assert stats["table_row_count"] == 3
    assert "iceberg" not in stats
    # The DuckLake probe ran and degrades to all-null here; the point is which
    # probe was chosen.
    assert "ducklake" in stats


def test_stats_for_uses_the_iceberg_probe_on_an_iceberg_catalog(tmp_path):
    """The Iceberg path is unchanged."""
    result_path = tmp_path / "out.parquet"

    def seed(conn):
        conn.execute("CREATE TABLE main.events AS SELECT * FROM range(3) t(id)")

    stats = _run(
        "SELECT * FROM main.events",
        result_path,
        catalogs=[{"slug": "memory", "kind": "iceberg_polaris"}],
        polaris={"endpoint": "http://polaris:8181/api/catalog"},
        stats_for={"catalog": "memory", "schema": "main", "table": "events"},
        on_connect=seed,
    )
    assert stats["table_row_count"] == 3
    assert "iceberg" in stats
    assert "ducklake" not in stats


def test_select_captures_normalized_profile(tmp_path):
    """A materialized SELECT returns a normalized profile: query summary with
    latency + peak memory, and an operator tree with actual cardinalities."""
    result_path = tmp_path / "out.parquet"
    stats = _run(
        "SELECT x % 10 g, count(*) c FROM range(50000) t(x) GROUP BY g ORDER BY c",
        result_path,
        enable_profiling=True,
    )
    profile = stats["profile"]
    assert profile is not None
    summary = profile["summary"]
    assert summary["latency_ms"] > 0
    assert summary["peak_memory_bytes"] >= 0
    assert set(summary) >= {"latency_ms", "peak_memory_bytes", "spill_bytes"}
    # rows_returned reflects the real result size (10 groups), not the COPY's
    # returned-row count of 1.
    assert summary["rows_returned"] == 10 == stats["row_count"]
    # The admission reservation the query ran under is recorded on the summary.
    assert summary["reserved_memory_bytes"] == _MEM
    assert summary["reserved_threads"] == _THREADS
    assert profile["tree"]["type"]  # operator tree present


def test_one_shot_profile_carries_the_admission_wait(tmp_path):
    """The dispatch path's measured queue wait lands in the query's own profile."""
    stats = _run(
        "SELECT 1 AS x", tmp_path / "out.parquet", enable_profiling=True, admission_wait_ms=250.0
    )
    assert stats["profile"]["summary"]["admission_wait_ms"] == 250.0


def test_profiling_disabled_yields_null_profile(tmp_path):
    result_path = tmp_path / "out.parquet"
    stats = _run("SELECT 1 AS x", result_path, enable_profiling=False)
    assert stats["profile"] is None


def test_ddl_has_no_profile(tmp_path):
    result_path = tmp_path / "out.parquet"
    stats = _run("CREATE TABLE t (x INT)", result_path, enable_profiling=True)
    assert stats["profile"] is None


def test_profile_temp_file_cleaned_up(tmp_path):
    result_path = tmp_path / "out.parquet"
    _run("SELECT 1 AS x", result_path, enable_profiling=True)
    assert not (tmp_path / "out.profile.json").exists()


def test_forced_spill_reports_spill_bytes(tmp_path):
    """A large sort under a tiny memory_limit spills to a temp dir; the profile's
    query-level spill_bytes is positive (DuckDB reports spill at the root)."""
    import duckdb

    conn = duckdb.connect()
    conn.execute(f"SET temp_directory='{tmp_path / 'spill'}'")
    conn.execute("CREATE TABLE big AS SELECT i id, 'str' || i s FROM range(3000000) t(i)")
    result_path = tmp_path / "out.parquet"
    stats = run_query_sync(
        "SELECT s, count(*) c FROM big GROUP BY s ORDER BY c DESC, s",
        result_path,
        memory_bytes=200 * 1024**2,  # 200 MB forces spill
        threads=2,
        conn=conn,
        enable_profiling=True,
    )
    assert stats["profile"]["summary"]["spill_bytes"] > 0


def test_capture_profile_best_effort_on_missing_or_bad_file(tmp_path):
    """A missing or malformed profile file degrades to None, never raises."""
    import duckdb

    from agent.executor.runner import _capture_profile

    conn = duckdb.connect()
    assert _capture_profile(conn, tmp_path / "nope.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert _capture_profile(conn, bad) is None


class _HealthConn:
    """Routes the metadata and health probes' queries by inspecting the SQL text.

    ``iceberg_metadata`` has both a ``LIMIT 0`` column-introspection call and a
    file listing; ``iceberg_snapshots`` is queried four ways (count, latest
    snapshot id, latest id with its timestamp, oldest timestamp); ``glob`` lists
    the data and metadata directories for orphan detection; the footer size
    probe reads ``parquet_file_metadata``.
    """

    def __init__(
        self,
        *,
        files,
        delete_files=(),
        listed=None,
        metadata_listed=None,
        columns=("manifest_content", "file_path", "manifest_path", "file_size_in_bytes"),
        parquet_sizes=None,
        snapshot_count=7,
        latest_snapshot_id=123456789,
        latest_timestamp_ms=1715780580000,
        oldest_timestamp_ms=None,
    ):
        self.files = files  # list of (file_path, manifest_path, size) for DATA files
        self.delete_files = delete_files  # list of (content, file_path, manifest_path, size)
        self.listed = listed or []
        self.metadata_listed = metadata_listed or []
        self._columns = columns
        self.parquet_sizes = parquet_sizes or []  # (file_name, size) from the footers
        self.snapshot_count = snapshot_count
        self.latest_snapshot_id = latest_snapshot_id
        self.latest_timestamp_ms = latest_timestamp_ms
        self.oldest_timestamp_ms = oldest_timestamp_ms
        self.footer_reads: list[list[str]] = []  # the paths each footer probe read
        self._last = ""

    def execute(self, sql, *args):
        self._last = sql
        if "LIMIT 0" in sql:
            self.description = [(c,) for c in self._columns]
        if "parquet_file_metadata" in sql:
            self.footer_reads.append(list(args[0]["files"]))
        return self

    def fetchone(self):
        if "min(timestamp_ms)" in self._last:
            return (self.oldest_timestamp_ms,)
        if "snapshot_id, timestamp_ms" in self._last:
            return (self.latest_snapshot_id, self.latest_timestamp_ms)
        if "ORDER BY sequence_number DESC" in self._last:
            return (self.latest_snapshot_id,)
        if "iceberg_snapshots" in self._last:
            return (self.snapshot_count,)
        return None

    def fetchall(self):
        if "glob" in self._last:
            if "/metadata/" in self._last:
                return [(f,) for f in self.metadata_listed]
            return [(f,) for f in self.listed]
        if "parquet_file_metadata" in self._last:
            sizes = dict(self.parquet_sizes)
            read = self.footer_reads[-1]
            return [(sizes[p.rsplit("/", 1)[-1]],) for p in read if p.rsplit("/", 1)[-1] in sizes]
        if "iceberg_metadata" in self._last:
            has_size = any("size" in c for c in self._columns)
            data = [("DATA", p, m, sz if has_size else None) for p, m, sz in self.files]
            return data + list(self.delete_files)
        return []


def test_collect_table_health_computes_distribution():
    from agent.executor.runner import collect_table_health

    files = [
        ("s3://b/t/data/a.parquet", "m1", 10),
        ("s3://b/t/data/b.parquet", "m1", 200 * 1024**2),
        ("s3://b/t/data/c.parquet", "m2", 5),
    ]
    health = collect_table_health(
        _HealthConn(files=files), "cat", "analytics", "events", target_file_bytes=128 * 1024**2
    )
    assert health["snapshot_count"] == 7
    assert health["data_file_count"] == 3
    assert health["manifest_count"] == 2
    assert health["total_data_bytes"] == 10 + 200 * 1024**2 + 5
    # two of three files are below the 128 MiB target.
    assert health["small_file_ratio"] == round(2 / 3, 4)
    # orphans not requested -> left null.
    assert health["orphan_file_count"] is None


def test_collect_table_health_size_fallback_via_parquet():
    from agent.executor.runner import collect_table_health

    # No size column in iceberg_metadata (the DuckDB <= 1.5.3 reality): on the deep
    # tier, sizes are derived from the Parquet footers instead.
    files = [
        ("s3://b/t/data/a.parquet", "m1", None),
        ("s3://b/t/data/b.parquet", "m1", None),
        ("s3://b/t/data/c.parquet", "m2", None),
    ]
    conn = _HealthConn(
        files=files,
        listed=[f[0] for f in files],  # no orphans
        columns=("manifest_content", "file_path", "manifest_path"),  # no size column
        parquet_sizes=[
            ("a.parquet", 10),
            ("b.parquet", 200 * 1024**2),
            ("c.parquet", 5),
        ],
    )
    health = collect_table_health(
        conn, "cat", "analytics", "events", target_file_bytes=128 * 1024**2, include_orphans=True
    )
    assert health["total_data_bytes"] == 10 + 200 * 1024**2 + 5
    assert health["avg_file_bytes"] == (10 + 200 * 1024**2 + 5) // 3
    # two of three files are below the 128 MiB target.
    assert health["small_file_ratio"] == round(2 / 3, 4)


def test_collect_table_health_size_fallback_is_deep_tier_only():
    from agent.executor.runner import collect_table_health

    # Without the deep tier, a missing size column leaves sizes unmeasured rather
    # than paying the per-file footer reads on every cheap cycle.
    files = [("s3://b/t/data/a.parquet", "m1", None)]
    conn = _HealthConn(
        files=files,
        columns=("manifest_content", "file_path", "manifest_path"),
        parquet_sizes=[("a.parquet", 10)],
    )
    health = collect_table_health(
        conn, "cat", "analytics", "events", target_file_bytes=128 * 1024**2
    )
    assert health["data_file_count"] == 1
    assert health["total_data_bytes"] is None
    assert health["small_file_ratio"] is None


def test_collect_table_health_orphan_estimate():
    from agent.executor.runner import collect_table_health

    files = [
        ("s3://b/t/data/a.parquet", "m1", 100),
        ("s3://b/t/data/b.parquet", "m1", 100),
    ]
    listed = [
        "s3://b/t/data/a.parquet",
        "s3://b/t/data/b.parquet",
        "s3://b/t/data/orphan-1.parquet",
        "s3://b/t/data/orphan-2.parquet",
    ]
    health = collect_table_health(
        _HealthConn(files=files, listed=listed),
        "cat",
        "analytics",
        "events",
        target_file_bytes=128 * 1024**2,
        include_orphans=True,
    )
    assert health["orphan_file_count"] == 2
    # estimated from the live average file size (100 bytes each).
    assert health["orphan_bytes"] == 200


def test_collect_table_health_reports_snapshot_id_and_age():
    from agent.executor.runner import collect_table_health

    files = [("s3://b/t/data/a.parquet", "m1", 10)]
    oldest_ms = int(time.time() * 1000) - 3 * 86_400_000  # 3 days old
    conn = _HealthConn(files=files, latest_snapshot_id=123456789, oldest_timestamp_ms=oldest_ms)
    health = collect_table_health(
        conn, "cat", "analytics", "events", target_file_bytes=128 * 1024**2
    )
    assert health["snapshot_id"] == 123456789
    assert health["oldest_snapshot_age_days"] == pytest.approx(3.0, abs=0.01)


def test_collect_table_health_snapshot_age_from_datetime_timestamp():
    from datetime import UTC, datetime, timedelta

    from agent.executor.runner import collect_table_health

    # Newer iceberg extensions return timestamp_ms as a TIMESTAMP, not an
    # epoch-millis int (same split _snapshot_meta already handles above).
    files = [("s3://b/t/data/a.parquet", "m1", 10)]
    oldest_dt = datetime.now(UTC) - timedelta(days=3)
    conn = _HealthConn(files=files, oldest_timestamp_ms=oldest_dt)
    health = collect_table_health(
        conn, "cat", "analytics", "events", target_file_bytes=128 * 1024**2
    )
    assert health["oldest_snapshot_age_days"] == pytest.approx(3.0, abs=0.01)


def test_collect_table_health_orphan_estimate_includes_metadata():
    from agent.executor.runner import collect_table_health

    # The live manifest path is referenced, so only the stray metadata file is
    # orphaned; the data directory has no orphans.
    files = [("s3://b/t/data/a.parquet", "s3://b/t/metadata/v1.metadata.json", 100)]
    conn = _HealthConn(
        files=files,
        listed=["s3://b/t/data/a.parquet"],
        metadata_listed=[
            "s3://b/t/metadata/v1.metadata.json",
            "s3://b/t/metadata/orphan.metadata.json",
        ],
    )
    health = collect_table_health(
        conn, "cat", "analytics", "events", target_file_bytes=128 * 1024**2, include_orphans=True
    )
    assert health["orphan_file_count"] == 1
    assert health["orphan_bytes"] == 100


def test_collect_table_health_best_effort_on_failure():
    from agent.executor.runner import collect_table_health

    class BoomConn:
        def execute(self, sql, *args):
            raise RuntimeError("no iceberg extension")

    health = collect_table_health(BoomConn(), "cat", "analytics", "events", target_file_bytes=1)
    assert health["schema"] == "analytics"
    assert health["data_file_count"] is None
    assert health["snapshot_count"] is None


def test_stats_for_reports_table_row_count(tmp_path):
    """When asked, the runner reports the true table row count (size stays null)."""
    result_path = tmp_path / "out.parquet"

    def seed(conn):
        conn.execute("CREATE TABLE main.events AS SELECT * FROM range(3) t(id)")

    stats = _run(
        "SELECT * FROM main.events",
        result_path,
        stats_for={"catalog": "memory", "schema": "main", "table": "events"},
        on_connect=seed,
    )
    assert stats["row_count"] == 3
    assert stats["table_row_count"] == 3
    assert stats["table_size_bytes"] is None


def test_stats_for_counts_a_table_whose_name_holds_a_double_quote(tmp_path):
    """The count probe quotes the name it is given, so a name holding `"` names
    exactly that table."""
    result_path = tmp_path / "out.parquet"

    def seed(conn):
        conn.execute('CREATE TABLE main."say ""hi""" AS SELECT * FROM range(5) t(id)')
        conn.execute("CREATE TABLE main.say AS SELECT * FROM range(2) t(id)")

    stats = _run(
        "SELECT 1",
        result_path,
        stats_for={"catalog": "memory", "schema": "main", "table": 'say "hi"'},
        on_connect=seed,
    )
    assert stats["table_row_count"] == 5


def test_iceberg_probes_quote_the_table_they_name():
    """The metadata and health probes name the table as one quoted identifier."""
    from agent.executor.runner import _iceberg_metadata, collect_table_health

    seen: list[str] = []

    class RecordingConn:
        def execute(self, sql, *args):
            seen.append(sql)
            raise RuntimeError("no iceberg extension")

    _iceberg_metadata(RecordingConn(), "cat", "analytics", 'say "hi"')
    collect_table_health(RecordingConn(), "cat", "analytics", 'say "hi"', target_file_bytes=1)
    probes = [sql for sql in seen if "say" in sql]
    assert probes
    assert all('"cat"."analytics"."say ""hi"""' in sql for sql in probes)


# ── per-statement peak/spill on a held connection ─────────────────────────────


def test_second_statement_on_a_held_connection_reports_its_own_peak(tmp_path):
    """DuckDB's peak-memory metric is a high-water mark for the whole connection,
    not the statement. A held SQL session reuses one connection for its whole
    life, so before this every statement after the first reported the heaviest
    earlier statement's peak as its own — wrong numbers in the profile UI for any
    query that was not the first one run on a session."""
    import duckdb

    from agent.executor.runner import run_statement_sync

    conn = duckdb.connect()
    watermarks: dict[str, int] = {}

    heavy = run_statement_sync(
        "SELECT i % 3000000 g, count(*) c FROM range(5000000) t(i) GROUP BY 1 ORDER BY c DESC",
        tmp_path / "heavy.parquet",
        conn=conn,
        memory_bytes=_MEM,
        threads=_THREADS,
        watermarks=watermarks,
    )
    heavy_peak = heavy["profile"]["summary"]["peak_memory_bytes"]
    assert heavy_peak > 0, "the heavy statement should report a real peak"

    light = run_statement_sync(
        "SELECT 1 AS n",
        tmp_path / "light.parquet",
        conn=conn,
        memory_bytes=_MEM,
        threads=_THREADS,
        watermarks=watermarks,
    )
    light_summary = light["profile"]["summary"]

    assert light_summary["peak_memory_bytes"] < heavy_peak, (
        "SELECT 1 must not inherit the previous statement's peak"
    )
    # total_memory_allocated is DuckDB's only genuinely per-statement memory
    # metric, and is what the UI can show when the delta is 0.
    assert (
        light_summary["memory_allocated_bytes"]
        < heavy["profile"]["summary"]["memory_allocated_bytes"]
    )


def test_one_shot_queries_still_report_the_raw_peak(tmp_path):
    """The watermark subtraction must not change the per-query path: a fresh
    connection starts at zero, so the delta is the raw value."""
    result_path = tmp_path / "out.parquet"
    stats = _run(
        "SELECT i % 100000 g, count(*) FROM range(500000) t(i) GROUP BY 1",
        result_path,
        enable_profiling=True,
    )
    assert stats["profile"]["summary"]["peak_memory_bytes"] > 0


# ── is_cheap_statement: ANALYZE and VACUUM share a DuckDB statement type ──────
#
# DuckDB types both bare `ANALYZE` and `ANALYZE <table>` as
# `StatementType.VACUUM` -- the same type a real `VACUUM` gets -- so `ANALYZE`
# used to be listed as its own cheap statement type and never matched anything,
# silently falling to the fallback bucket (a third of the whole agent) for a
# statement that moves no data.


def test_analyze_is_cheap():
    from agent.executor.runner import is_cheap_statement

    assert is_cheap_statement("ANALYZE")
    assert is_cheap_statement("ANALYZE my_table")
    assert is_cheap_statement("analyze my_table")  # case-insensitive


def test_plain_vacuum_is_not_cheap():
    """Only ANALYZE is known to be cheap; a real VACUUM shares ANALYZE's
    statement type but isn't assumed cheap without evidence either way."""
    from agent.executor.runner import is_cheap_statement

    assert not is_cheap_statement("VACUUM")


def test_set_and_transaction_are_still_cheap():
    """Unchanged by the ANALYZE/VACUUM disambiguation."""
    from agent.executor.runner import is_cheap_statement

    assert is_cheap_statement("SET threads=2")
    assert is_cheap_statement("BEGIN TRANSACTION")


def test_a_statement_without_a_type_is_neither_cheap_nor_a_select():
    """DuckDB 2 raises for the type of a statement its binding has no name for."""
    from agent.executor.runner import _is_single_select, is_cheap_statement

    for sql in ("UPDATE EXTENSIONS", "CONNECT 'x'"):
        assert not is_cheap_statement(sql)
        assert not _is_single_select(sql)


def test_a_select_is_not_cheap():
    from agent.executor.runner import is_cheap_statement

    assert not is_cheap_statement("SELECT 1")


def test_open_and_attach_enables_httpfs_connection_caching(monkeypatch):
    """Without this, DuckDB dials a fresh TCP connection per object and leaves it
    in TIME_WAIT. An SF10 Iceberg scan is ~500 objects, so concurrent readers burn
    the container's whole ephemeral port range and every later connect fails with
    "Could not connect to server" -- measured at 18/54 statements surviving three
    18-way rounds, against 54/54 with caching on.

    Asserted on the SQL rather than on behaviour because the failure needs a real
    object store and tens of thousands of sockets to reproduce.
    """
    from agent.executor import runner as runner_module

    executed: list[str] = []

    class FakeConn:
        def execute(self, sql, *args, **kwargs):
            executed.append(sql)
            return self

        def fetchall(self):
            return []

        def close(self):
            pass

    monkeypatch.setattr(runner_module.duckdb, "connect", lambda *a, **k: FakeConn())

    runner_module.open_and_attach(
        catalogs=[{"slug": "c", "backend": {"kind": "object_store", "root_uri": "s3://b"}}],
        active_catalog="c",
        polaris=None,
    )

    assert any("httpfs_connection_caching" in s and "true" in s.lower() for s in executed), executed
    # Only after httpfs is loaded -- the setting belongs to that extension.
    load_at = next(i for i, s in enumerate(executed) if s.strip() == "LOAD httpfs")
    set_at = next(i for i, s in enumerate(executed) if "httpfs_connection_caching" in s)
    assert set_at > load_at


def test_attach_never_caps_iceberg_metadata_staleness():
    """The result cache admits a result only if every table kept its version from
    dispatch to completion, which assumes each statement reads the catalog's
    current metadata. `MAX_TABLE_STALENESS` would let a connection reuse stale
    table metadata and break that, so the attach must never set it."""
    from agent.executor import runner

    executed: list[str] = []

    class _Conn:
        def execute(self, sql, *args):
            executed.append(str(sql))
            return self

    runner._attach_catalogs(
        _Conn(),
        catalogs=[
            {
                "slug": "lake",
                "polaris_name": "lake",
                "backend": {"kind": "s3"},
                "default_schema": "analytics",
            }
        ],
        active_catalog="lake",
        polaris={"endpoint": "http://polaris", "client_id": "c", "client_secret": "s"},
    )
    assert any("ATTACH" in sql for sql in executed)
    assert not any("MAX_TABLE_STALENESS" in sql.upper() for sql in executed)


# ── writes_data: which statements write rows into data files ────────────────


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE t AS SELECT 1",
        "create or replace table c.s.t as with a as (select 1) select * from a",
        "CREATE TEMP TABLE t AS (SELECT 1)",
        "CREATE TABLE IF NOT EXISTS t WITH ('k'='v') AS FROM u",
        "-- nightly\nCREATE TABLE t AS\n  SELECT 1",
        "INSERT INTO t VALUES (1)",
        "WITH a AS (SELECT 1) INSERT INTO t SELECT * FROM a",
        "UPDATE t SET a = 1",
        "MERGE INTO t USING s ON t.a = s.a WHEN MATCHED THEN DELETE",
        "COPY t FROM 'x.csv'",
        "CREATE SCHEMA s; INSERT INTO s.t VALUES (1)",
    ],
)
def test_writes_data_covers_statements_that_write_rows(sql):
    from agent.executor.runner import writes_data

    assert writes_data(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "CREATE TABLE t (a INT)",
        "CREATE TABLE t (a INT, b INT AS (a + 1))",
        "CREATE VIEW v AS SELECT 1",
        "CREATE SCHEMA s",
        "DELETE FROM t",
        "ALTER TABLE t ADD COLUMN b INT",
        "DROP TABLE t",
        "SET threads = 1",
        "this is not sql",
    ],
)
def test_writes_data_leaves_other_statements_alone(sql):
    from agent.executor.runner import writes_data

    assert not writes_data(sql)
