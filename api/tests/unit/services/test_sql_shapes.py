"""Statement shapes that a check of the statement's type does not show.

DuckDB 2.0 parses forms that 1.5 refuses, and types some of them ``SELECT``. The
checks read sqlglot's tree or DuckDB's tokens instead, so every case here holds
whichever DuckDB the API parses with. SQL is only parsed in these tests.
"""

from __future__ import annotations

import duckdb
import pytest

from api.services.grants import extract_table_refs, unmodeled_statement_reason
from api.services.result_cache import eligibility
from api.services.sql_denylist import ForeignAccessDenied, check_sql, has_nested_write
from api.services.sql_guard import SQLNotAllowed, assert_allowed, is_read_only, is_write
from api.services.statement_policy import (
    ICEBERG_METADATA_FUNCTIONS,
    StatementNotAllowed,
    assert_statement_allowed,
    path_reads,
)
from api.services.system_catalog import authorize


def _assert_refused(sql: str, rule: str) -> None:
    """By the shared check, and so by both gates."""
    with pytest.raises(ForeignAccessDenied) as exc:
        check_sql(sql)
    assert exc.value.rule == rule
    with pytest.raises(SQLNotAllowed):
        assert_allowed(sql)
    with pytest.raises(StatementNotAllowed):
        assert_statement_allowed(sql, staging_prefixes=[], managed_catalogs=set())


WRITE_IN_A_QUERY = [
    "WITH x AS (INSERT INTO t VALUES (1) RETURNING *) SELECT * FROM x",
    "WITH x AS (UPDATE t SET i = 1 RETURNING *) SELECT * FROM x",
    "WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x",
    "WITH x AS (WITH y AS (SELECT 1) DELETE FROM t RETURNING *) SELECT * FROM x",
    "CREATE TABLE u AS WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x",
    "CREATE VIEW v AS WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x",
    # sqlglot does not parse these, so the tokens decide.
    "WITH x AS (TRUNCATE t) SELECT 1",
    "WITH x AS (/* note */ TRUNCATE t) SELECT 1",
    "WITH x AS (WITH y AS (SELECT 'é') TRUNCATE t) SELECT 1",
    # sqlglot keeps this one as text.
    "CREATE TYPE e AS ENUM (WITH x AS (DELETE FROM t RETURNING c) SELECT c FROM x)",
]

NO_WRITE_IN_A_QUERY = [
    "DELETE FROM t",
    "WITH x AS (SELECT 1 AS i) DELETE FROM t WHERE i IN (SELECT i FROM x)",
    "INSERT INTO t SELECT * FROM u",
    "INSERT INTO t VALUES (1) ON CONFLICT (i) DO UPDATE SET i = 2",
    "MERGE INTO t USING u ON t.i = u.i WHEN MATCHED THEN UPDATE SET i = u.i "
    "WHEN NOT MATCHED THEN INSERT VALUES (u.i)",
    "TRUNCATE t",
    "SELECT truncate(1.5)",
    "SELECT '(delete' AS a",
    "ALTER TABLE t DROP COLUMN c",
    "CREATE TYPE e AS ENUM ('insert', 'delete')",
]


@pytest.mark.parametrize("sql", WRITE_IN_A_QUERY)
def test_a_write_inside_a_query_is_refused(sql: str) -> None:
    assert has_nested_write(sql)
    _assert_refused(sql, "nested_write")


@pytest.mark.parametrize("sql", NO_WRITE_IN_A_QUERY)
def test_a_write_of_its_own_is_not_one(sql: str) -> None:
    assert not has_nested_write(sql)
    check_sql(sql)


@pytest.mark.parametrize("sql", [WRITE_IN_A_QUERY[2], WRITE_IN_A_QUERY[6]])
def test_a_write_inside_a_query_is_a_write(sql: str, monkeypatch) -> None:
    """Whatever type the parser gives the statement."""
    as_select = duckdb.extract_statements("SELECT 1")
    monkeypatch.setattr("api.services.sql_guard.duckdb.extract_statements", lambda _: as_select)
    assert is_read_only(sql) is False
    assert is_write(sql) is True


def test_a_table_written_inside_a_query_needs_writer() -> None:
    refs = extract_table_refs("WITH x AS (UPDATE c.s.t SET i = 1 RETURNING *) SELECT * FROM x")
    assert [(r.table, r.is_target) for r in refs] == [("t", True)]


@pytest.mark.parametrize(
    ("sql", "ref"),
    [
        ("COMMENT ON TABLE c.s.t IS 'x'", ("c", "s", "t")),
        ("COMMENT ON COLUMN c.s.t.col IS 'x'", ("c", "s", "t")),
        ("COMMENT ON COLUMN s.t.col IS 'x'", (None, "s", "t")),
        ("COMMENT ON COLUMN t.col IS 'x'", (None, None, "t")),
    ],
)
def test_a_comment_writes_the_table_it_names(sql: str, ref: tuple) -> None:
    (found,) = extract_table_refs(sql)
    assert (found.catalog, found.schema, found.table) == ref
    assert found.is_target


@pytest.mark.parametrize(
    "sql", ["COMMENT ON COLUMN col IS 'x'", "COMMENT ON COLUMN c.s.a.t.col IS 'x'"]
)
def test_a_comment_whose_table_cannot_be_read_is_denied(sql: str) -> None:
    assert extract_table_refs(sql) == []  # which the access recorder relies on not raising
    assert "scoped catalog" in unmodeled_statement_reason(sql)
    assert unmodeled_statement_reason("COMMENT ON COLUMN s.t.col IS 'x'") is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM a.b.c.t",
        "COMMENT ON COLUMN a.b.c.t.col IS 'x'",
        'SELECT * FROM a."b"."c".t',
        "SELECT * FROM a.b.c.f(1)",
        "INSERT INTO a.b.c.t VALUES (1)",
        "CREATE TABLE a.b.c.t (i INT)",
        "ALTER TABLE a.b.c.t ADD COLUMN x INT",
        "DESCRIBE a.b.c.t",
        "SUMMARIZE a.b.c.t",
        "CREATE SCHEMA a.b.c",
        "CREATE SCHEMA IF NOT EXISTS a.b.c",
        'CREATE SCHEMA /* note */ a . "b" . c',
        "SELECT 'é'; CREATE SCHEMA a.b.c",
        "DROP SCHEMA IF EXISTS a.b.c CASCADE",
        "USE a.b.c",
    ],
)
def test_a_name_with_too_many_parts_is_refused(sql: str) -> None:
    _assert_refused(sql, "nested_name")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.b.t.c.field FROM a.b.t",
        "CREATE SCHEMA IF NOT EXISTS a.b",
        "CREATE SCHEMA a.b; SELECT a.b.t.c FROM a.b.t",
        "DROP SCHEMA a.b CASCADE",
        "SELECT schema FROM t",
    ],
)
def test_an_ordinary_name_is_allowed(sql: str) -> None:
    check_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TRIGGER g AFTER INSERT ON t FOR EACH STATEMENT INSERT INTO u SELECT 1",
        "CREATE TRIGGER IF NOT EXISTS g AFTER INSERT ON t FOR EACH STATEMENT DELETE FROM u",
        "DROP TRIGGER IF EXISTS g ON t",
        "DROP TRIGGER g ON t ((( unbalanced",
    ],
)
def test_triggers_are_refused(sql: str) -> None:
    _assert_refused(sql, "trigger")


@pytest.mark.parametrize("sql", ["UPDATE EXTENSIONS", "UPDATE EXTENSIONS (httpfs)"])
def test_updating_extensions_is_refused(sql: str) -> None:
    with pytest.raises(ForeignAccessDenied) as exc:
        check_sql(sql)
    assert exc.value.rule == "engine_write_function"
    with pytest.raises(StatementNotAllowed):
        assert_statement_allowed(sql, staging_prefixes=[], managed_catalogs=set())


def test_a_table_named_extensions_can_be_updated() -> None:
    check_sql("UPDATE extensions SET enabled = true")


def _base_table(*path: str) -> dict:
    """A relation as DuckDB 2.0 serializes it: a longer name keeps its first part
    and its last two beside the whole path."""
    return {
        "type": "BASE_TABLE",
        "catalog_name": path[0],
        "schema_name": path[-2],
        "table_name": path[-1],
        "qualified_name": {"path": list(path)},
    }


def test_the_result_cache_refuses_a_write_inside_a_query() -> None:
    with pytest.raises(eligibility.Ineligible) as exc:
        eligibility._walk({"cte_map": {}, "query": {"type": "DELETE_QUERY_NODE"}}, [], set())
    assert exc.value.reason == "not_select"


def test_the_result_cache_refuses_a_name_with_too_many_parts() -> None:
    eligibility._walk(_base_table("a", "b", "t"), [], set())
    with pytest.raises(eligibility.Ineligible) as exc:
        eligibility._walk(_base_table("a", "b", "c", "t"), [], set())
    assert exc.value.reason == "unsupported_relation"


def test_a_longer_name_is_not_one_of_the_system_catalogs_tables() -> None:
    found: list[tuple[str, str, str]] = []
    authorize._base_tables(_base_table("duckhaven", "access", "audit"), found)
    authorize._base_tables(_base_table("duckhaven", "x", "access", "audit"), found)
    assert found == [("duckhaven", "access", "audit"), ("duckhaven", "x.access", "audit")]


@pytest.mark.parametrize(
    ("call", "rule"),
    [
        ("sqlite_scan('f', 't')", "foreign_database_function"),
        ("query('SELECT 1')", "sql_string_function"),
    ],
)
def test_calls_in_a_statement_sqlglot_keeps_as_text_are_checked(call: str, rule: str) -> None:
    _assert_refused(f"CREATE TYPE e AS ENUM (SELECT x FROM {call})", rule)


# --- Reads the engine sees and a second parser may not ----------------------

_LOCAL = "r.parquet"
_TABLE_READS = [
    f"TABLE '{_LOCAL}'",
    f'TABLE "{_LOCAL}"',
    "TABLE r.parquet",
    f"TABLE/* note */'{_LOCAL}'",
    f"TABLE -- note\n'{_LOCAL}'",
    f"SELECT * FROM (TABLE '{_LOCAL}')",
    f"SELECT * FROM (TABLE '{_LOCAL}') AS q",
    f"SELECT * FROM (TABLE '{_LOCAL}' ORDER BY a)",
    f"SELECT * FROM t JOIN (TABLE '{_LOCAL}') q USING (a)",
    f"WITH x AS (TABLE '{_LOCAL}') SELECT * FROM x",
    f"SELECT 1 UNION ALL TABLE '{_LOCAL}'",
    f"SELECT EXISTS(TABLE '{_LOCAL}')",
    f"SELECT * FROM t WHERE a IN (TABLE '{_LOCAL}')",
    f"INSERT INTO t TABLE '{_LOCAL}'",
    f"INSERT INTO t (TABLE '{_LOCAL}')",
    f"CREATE TABLE x AS TABLE '{_LOCAL}'",
    f"CREATE TABLE x AS SELECT * FROM (TABLE '{_LOCAL}')",
    f"CREATE VIEW v AS TABLE '{_LOCAL}'",
    f"MERGE INTO t USING (TABLE '{_LOCAL}') s ON t.a = s.a WHEN MATCHED THEN DO NOTHING",
    # sqlglot cannot model these, so the names are read from the tokens.
    f"CREATE TABLE x AS SELECT (TABLE t) FROM/**/'{_LOCAL}'",
    f"CREATE TABLE x AS SELECT (TABLE t) FROM t, '{_LOCAL}'",
]


@pytest.mark.parametrize("sql", _TABLE_READS)
def test_table_command_reads_follow_the_file_rule(sql):
    with pytest.raises(SQLNotAllowed):
        assert_allowed(sql)
    with pytest.raises(StatementNotAllowed):
        assert_statement_allowed(sql, staging_prefixes=["s3://w/s/"], managed_catalogs=set())


@pytest.mark.parametrize(
    "sql",
    [
        "TABLE t",
        "TABLE cat.s.t",
        'TABLE "Order Lines"',
        "SELECT * FROM (TABLE cat.s.t)",
        "WITH x AS (TABLE t) SELECT * FROM x",
        'CREATE TABLE "daily.csv" (a INTEGER)',
        'CREATE OR REPLACE TEMP TABLE "daily.csv" (a INTEGER)',
        'DROP TABLE "daily.csv"',
        'ALTER TABLE "daily.csv" ADD COLUMN b INTEGER',
        "SELECT 'a/b' AS \"table\", 'c/d' AS x",
    ],
)
def test_the_table_rule_leaves_catalog_names_alone(sql):
    assert_allowed(sql)
    assert_statement_allowed(sql, staging_prefixes=[], managed_catalogs=set())


def test_a_table_command_may_read_what_a_from_may():
    assert_allowed("SELECT * FROM (TABLE 's3://bucket/x.parquet')")
    assert_statement_allowed(
        "SELECT * FROM (TABLE 's3://w/s/x.parquet')",
        staging_prefixes=["s3://w/s/"],
        managed_catalogs=set(),
    )


@pytest.mark.parametrize(
    "sql",
    [
        "TABLE 'https://host/x.parquet'",
        "SELECT * FROM (TABLE 'https://host/x.parquet')",
        "CREATE TABLE x AS TABLE 'https://host/x.parquet'",
    ],
)
def test_path_reads_reports_a_table_command(sql):
    assert ("FROM", "https://host/x.parquet") in path_reads(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE SECRET s (TYPE s3)",
        "CREATE/**/SECRET s (TYPE s3)",
        "CREATE /* note */ SECRET s (TYPE s3)",
        "CREATE -- note\nSECRET s (TYPE s3)",
        "CREATE OR /**/ REPLACE SECRET s (TYPE s3)",
        "CREATE TEMPORARY/**/SECRET s (TYPE s3)",
        "/* a */ CREATE PERSISTENT /* b */ SECRET s (TYPE s3)",
        "DROP /**/ SECRET s",
        "SELECT 1; CREATE/**/SECRET s (TYPE s3)",
    ],
)
def test_secret_ddl_is_refused_however_it_is_spaced(sql):
    with pytest.raises(SQLNotAllowed, match="SECRET"):
        assert_allowed(sql)
    with pytest.raises(StatementNotAllowed):
        assert_statement_allowed(sql, staging_prefixes=[], managed_catalogs=set())


def test_a_column_named_secret_can_be_dropped():
    assert_allowed("ALTER TABLE t DROP secret")
    assert_allowed("CREATE TABLE secret (a INTEGER)")


@pytest.mark.parametrize("name", sorted(ICEBERG_METADATA_FUNCTIONS))
def test_iceberg_metadata_functions_follow_the_file_rule(name):
    for arg in ("'/data/t'", "'../t'", "'/data' || '/t'", '"/data/t"'):
        with pytest.raises(SQLNotAllowed):
            assert_allowed(f"SELECT * FROM {name}({arg})")
    with pytest.raises(StatementNotAllowed):
        assert_statement_allowed(
            f"SELECT * FROM {name}('s3://elsewhere/t')",
            staging_prefixes=["s3://w/s/"],
            managed_catalogs=set(),
        )
    for arg in ("'cat.s.t'", "cat.s.t"):
        assert_allowed(f"SELECT * FROM {name}({arg})")
        assert_statement_allowed(
            f"SELECT * FROM {name}({arg})", staging_prefixes=[], managed_catalogs=set()
        )


def test_iceberg_metadata_functions_are_checked_in_unmodeled_sql():
    with pytest.raises(SQLNotAllowed):
        assert_allowed("CREATE TABLE x AS SELECT (TABLE t) FROM iceberg_metadata('/data/t')")
    assert_allowed("CREATE TABLE x AS SELECT (TABLE t) FROM iceberg_metadata('cat.s.t')")
