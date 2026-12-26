"""Foreign-database and DuckLake-metadata denials, shared by both statement gates.

Both holes open once agents load the `postgres` extension, and statement-type
checks alone cannot see them: `postgres_query(...)` is a SELECT, and an UPDATE
against `__ducklake_metadata_*` is an UPDATE.
"""

from __future__ import annotations

import pytest

from api.services.sql_denylist import (
    CREDENTIAL_FUNCTIONS,
    ENGINE_WRITE_FUNCTIONS,
    SQL_STRING_FUNCTIONS,
    SQL_STRING_TABLE_MACROS,
    ForeignAccessDenied,
    check_sql,
)
from api.services.sql_guard import SQLNotAllowed, assert_allowed
from api.services.statement_policy import StatementNotAllowed, assert_statement_allowed

_STAGING = ["s3://warehouse/analytics/_staging/sess-1/"]
_MANAGED = {"sales", "analytics", "raw"}

# Every one of these is an otherwise-allowed statement type.
DENIED = [
    # Foreign-database functions.
    "SELECT * FROM postgres_query('__ducklake_metadata_raw', 'SELECT 1')",
    "SELECT * FROM postgres_scan('dbname=x', 'public', 't')",
    "SELECT * FROM postgres_scan_pushdown('dbname=x', 'public', 't')",
    "SELECT * FROM mysql_query('m', 'SELECT 1')",
    "SELECT * FROM sqlite_scan('f.db', 't')",
    # Nested rather than top-level.
    "SELECT * FROM (SELECT * FROM postgres_query('m', 'SELECT 1')) x",
    "WITH q AS (SELECT * FROM postgres_query('m', 'SELECT 1')) SELECT * FROM q",
    "INSERT INTO t SELECT * FROM postgres_query('m', 'SELECT 1')",
    # DuckLake's internal catalog metadata, read and write.
    "SELECT count(*) FROM __ducklake_metadata_raw.cat_raw.ducklake_data_file",
    "UPDATE __ducklake_metadata_raw.cat_raw.ducklake_data_file SET record_count = 0",
    "DELETE FROM __ducklake_metadata_raw.cat_raw.ducklake_snapshot",
    "DROP TABLE __ducklake_metadata_raw.cat_raw.ducklake_table",
    # Two-part and bare references.
    "SELECT * FROM __ducklake_metadata_raw.ducklake_table",
    "SELECT * FROM __ducklake_metadata_raw",
    # DuckLake maintenance verbs, reachable from `FROM` as a plain SELECT.
    "SELECT * FROM ducklake_cleanup_old_files('raw', cleanup_all => true)",
    "SELECT * FROM ducklake_expire_snapshots('raw', versions => [2])",
    "SELECT * FROM ducklake_merge_adjacent_files('raw')",
    "SELECT * FROM ducklake_rewrite_data_files('raw', 't')",
    "SELECT * FROM ducklake_add_data_files('raw', 't', 's3://attacker/x.parquet')",
    # Prefix-denied, so a future verb is refused by default.
    "SELECT * FROM ducklake_some_future_verb('raw')",
    # Case must not be an escape.
    "SELECT * FROM POSTGRES_QUERY('m', 'SELECT 1')",
    # Neither may quoting or qualifying the name.
    "SELECT * FROM \"postgres_query\"('m', 'SELECT 1')",
    "SELECT * FROM \"ducklake_merge_adjacent_files\"('raw')",
    "SELECT * FROM main.postgres_query('m', 'SELECT 1')",
    "SELECT * FROM __DUCKLAKE_METADATA_RAW.cat_raw.ducklake_table",
]

# Denial must not over-match: none of these reaches a foreign database.
ALLOWED = [
    "SELECT 'postgres_query' AS harmless",
    "SELECT * FROM analytics.metadata",
    "SELECT * FROM raw.info_schema.tables",
    "SELECT postgres_query_count FROM t",
    "CREATE TABLE ducklake_table (x INT)",
    "SELECT * FROM raw.analytics.ducklake_data_file",
    "SELECT * FROM t AT (VERSION => 3)",
    # The read-only DuckLake surface is a method on the attached catalog and
    # carries no `ducklake_` prefix.
    "SELECT * FROM dl.snapshots()",
    "SELECT * FROM raw.table_changes('t', 1, 2)",
    # A table whose name begins with the prefix is not a function.
    "SELECT * FROM analytics.ducklake_report",
    # The aggregate shares a name with a denied table macro.
    "SELECT histogram(amount) FROM raw.s.t",
    "SELECT histogram(amount, [10, 20]) FROM raw.s.t",
    # Denied names as data or columns, not calls.
    "SELECT query, query_table FROM raw.s.t",
    "SELECT 'query_table' AS harmless",
    "SELECT * FROM raw.s.query",
]


@pytest.mark.parametrize("sql", DENIED)
def test_check_sql_denies(sql: str) -> None:
    with pytest.raises(ForeignAccessDenied):
        check_sql(sql)


@pytest.mark.parametrize("sql", ALLOWED)
def test_check_sql_allows(sql: str) -> None:
    check_sql(sql)


@pytest.mark.parametrize("sql", DENIED)
def test_sql_guard_rejects(sql: str) -> None:
    """The one-shot /queries path re-raises as its own 422-shaped error."""
    with pytest.raises(SQLNotAllowed):
        assert_allowed(sql)


@pytest.mark.parametrize("sql", DENIED)
def test_statement_policy_rejects(sql: str) -> None:
    """The SQL-session path rejects the same corpus, with a rule slug."""
    with pytest.raises(StatementNotAllowed) as excinfo:
        assert_statement_allowed(sql, staging_prefixes=_STAGING, managed_catalogs=_MANAGED)
    assert excinfo.value.rule in {
        "foreign_database_function",
        "ducklake_metadata_access",
        "ducklake_maintenance_function",
    }


def test_maintenance_denial_has_its_own_rule() -> None:
    """Its own rule, so the rejection metric can tell maintenance from foreign access."""
    with pytest.raises(ForeignAccessDenied) as exc:
        check_sql("SELECT * FROM ducklake_cleanup_old_files('raw', cleanup_all => true)")
    assert exc.value.rule == "ducklake_maintenance_function"
    assert "does not run it from user SQL" in str(exc.value)


def test_rules_are_distinct() -> None:
    with pytest.raises(ForeignAccessDenied) as fn:
        check_sql("SELECT * FROM postgres_query('m', 'SELECT 1')")
    assert fn.value.rule == "foreign_database_function"
    with pytest.raises(ForeignAccessDenied) as md:
        check_sql("SELECT * FROM __ducklake_metadata_raw.cat_raw.ducklake_table")
    assert md.value.rule == "ducklake_metadata_access"


def test_unparseable_sql_falls_back_to_a_lexical_check() -> None:
    """Unparseable SQL is refused lexically rather than waved through."""
    sql = "SELECT * FROM postgres_query('m', 'SELECT 1') ((( unbalanced"
    with pytest.raises(ForeignAccessDenied):
        check_sql(sql)


def test_existing_allowlist_behaviour_is_unchanged() -> None:
    """The new pass did not narrow the ordinary corpus."""
    for sql in ("SELECT 1", "INSERT INTO t VALUES (1)", "CREATE TABLE t (x INT)"):
        assert_allowed(sql)


# --- CHECKPOINT ------------------------------------------------------------
# Runs every maintenance verb without the ducklake_ prefix.


@pytest.mark.parametrize(
    "sql",
    [
        "CHECKPOINT",
        "CHECKPOINT lake",
        "checkpoint  lake",
        "FORCE CHECKPOINT lake",
    ],
)
def test_checkpoint_is_denied_by_name(sql):
    """Denied for being CHECKPOINT, not incidentally as an unmodelled parse node."""
    with pytest.raises(ForeignAccessDenied) as exc:
        check_sql(sql)
    assert exc.value.rule == "ducklake_checkpoint"


def test_a_column_named_checkpoint_is_not_a_checkpoint():
    """Only the statement root is considered, so ordinary SQL is unaffected."""
    check_sql("SELECT checkpoint FROM events")
    check_sql("SELECT 1 AS checkpoint")


def test_checkpoint_is_refused_by_both_statement_gates():
    """The two gates share this module precisely so they cannot drift."""
    with pytest.raises(SQLNotAllowed):
        assert_allowed("CHECKPOINT lake")
    with pytest.raises(StatementNotAllowed):
        assert_statement_allowed("CHECKPOINT lake", staging_prefixes=[], managed_catalogs={"lake"})


def test_copy_from_database_is_refused_by_both_statement_gates():
    """Export runs this from the control plane; user SQL must still be refused.

    Caught by the COPY target rule and the type allowlist, not this module.
    """
    sql = "COPY FROM DATABASE lake TO ice"
    with pytest.raises(SQLNotAllowed):
        assert_allowed(sql)
    with pytest.raises(StatementNotAllowed) as exc:
        assert_statement_allowed(sql, staging_prefixes=[], managed_catalogs={"lake", "ice"})
    # Denied on the COPY target, before the grant layer sees its bogus
    # `TableRef(table="DATABASE")`.
    assert exc.value.rule == "copy_path"


# --- Functions a static check cannot see past -------------------------------
# They take SQL or a table name inside a string, return credentials, or change
# shared engine state. Denied in every workspace, by both statement gates.

_BY_RULE = {
    "sql_string_function": SQL_STRING_FUNCTIONS,
    "credential_function": CREDENTIAL_FUNCTIONS,
    "engine_write_function": ENGINE_WRITE_FUNCTIONS,
}

FUNCTION_DENIALS = [
    (f"SELECT * FROM {name}('x')", rule)
    for rule, names in _BY_RULE.items()
    for name in sorted(names)
] + [
    # The table macros, wherever a table function goes.
    *[
        (f"SELECT * FROM {name}('raw.s.t', amount)", "sql_string_function")
        for name in sorted(SQL_STRING_TABLE_MACROS)
    ],
    ("SELECT * FROM histogram(raw.s.t, amount) AS h", "sql_string_function"),
    ("SELECT * FROM raw.s.u, histogram_values('raw.s.t', amount)", "sql_string_function"),
    # Spelling must not matter: quoted, qualified, upper-case.
    ("SELECT * FROM \"query_table\"('raw.s.t')", "sql_string_function"),
    ("SELECT * FROM main.query_table('raw.s.t')", "sql_string_function"),
    ("SELECT * FROM system.main.query('SELECT 1')", "sql_string_function"),
    ("SELECT * FROM QUERY_TABLE('raw.s.t')", "sql_string_function"),
    # Nor may nesting.
    ("WITH q AS (SELECT * FROM query('SELECT 1')) SELECT * FROM q", "sql_string_function"),
    ("INSERT INTO t SELECT * FROM query_table('raw.s.t')", "sql_string_function"),
    ("SELECT (SELECT count(*) FROM duckdb_secrets())", "credential_function"),
    ("SELECT * FROM raw.merge_adjacent_files()", "engine_write_function"),
]


@pytest.mark.parametrize(("sql", "rule"), FUNCTION_DENIALS)
def test_functions_past_a_static_check_are_denied(sql: str, rule: str) -> None:
    with pytest.raises(ForeignAccessDenied) as exc:
        check_sql(sql)
    assert exc.value.rule == rule
    with pytest.raises(SQLNotAllowed):
        assert_allowed(sql)
    with pytest.raises(StatementNotAllowed) as policy:
        assert_statement_allowed(sql, staging_prefixes=_STAGING, managed_catalogs=_MANAGED)
    assert policy.value.rule == rule


def test_the_foreign_database_list_covers_the_postgres_extras() -> None:
    for sql in (
        "SELECT * FROM postgres_attach('dbname=x')",
        "SELECT * FROM postgres_configure_pool(max_connections => 1)",
        "SELECT * FROM pg_clear_cache()",
        "SELECT * FROM postgres_clear_cache()",
        "SELECT postgres_pin_connection('x')",
        "SELECT postgres_close_pinned_connection('x')",
    ):
        with pytest.raises(ForeignAccessDenied) as exc:
            check_sql(sql)
        assert exc.value.rule == "foreign_database_function"


def test_unparseable_sql_is_denied_on_a_call_not_a_word() -> None:
    """The lexical fallback must not refuse every broken statement saying `query`."""
    with pytest.raises(ForeignAccessDenied) as exc:
        check_sql("SELECT * FROM \"query\" ('SELECT 1') ((( unbalanced")
    assert exc.value.rule == "sql_string_function"
    check_sql("SELECT query FROM t ((( unbalanced")


@pytest.mark.parametrize(
    "key",
    [
        "(SELECT max(x) FROM raw.s.u)",
        "a IN (SELECT x FROM raw.s.u)",
        "((SELECT 1) UNION (SELECT 2))",
        "ARRAY(FROM raw.s.u)",
        "a IN (VALUES (1))",
        "(TABLE raw.s.u)",
        "(WITH c AS (SELECT 1) FROM c)",
        # Statements DuckDB takes as a subquery, which sqlglot reads as something else:
        # `(SHOW u)` as a column named show, aliased u.
        "(SHOW u)",
        "(SHOW TABLES)",
        "(DESC u)",
        "(DESCRIBE u)",
        "a IN (SUMMARIZE u)",
        "( /* c */ (show u))",
    ],
)
@pytest.mark.parametrize(
    "statement",
    [
        "ALTER TABLE raw.s.t SET SORTED BY (a, {key} DESC)",
        "CREATE TABLE raw.s.t SORTED BY ({key}) AS SELECT 1 AS a",
        "CREATE TABLE raw.s.t (a INT) SORTED BY ({key})",
    ],
)
def test_a_subquery_in_a_sort_key_is_refused_on_both_paths(statement: str, key: str) -> None:
    sql = statement.format(key=key)
    with pytest.raises(SQLNotAllowed, match="sort key cannot contain a subquery"):
        assert_allowed(sql)
    with pytest.raises(StatementNotAllowed) as excinfo:
        assert_statement_allowed(sql, staging_prefixes=_STAGING, managed_catalogs=_MANAGED)
    assert excinfo.value.rule == "sort_key_subquery"


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER TABLE raw.s.t SET SORTED BY (lower(a), (b + 1) DESC)",
        "ALTER TABLE raw.s.t SET SORTED BY (extract(epoch FROM a), trim(BOTH FROM b))",
        "ALTER TABLE raw.s.t SET SORTED BY (values, lower(values))",
        "CREATE TABLE raw.s.t SORTED BY (a) AS (SELECT 1 AS a)",
        "CREATE TABLE raw.s.t SORTED BY (a) AS WITH c AS (SELECT 1 AS a) SELECT * FROM c",
        "SELECT 'SORTED BY ((SELECT 1))' AS words",
    ],
)
def test_a_sort_key_without_a_subquery_is_admitted(sql: str) -> None:
    assert_allowed(sql)
    assert_statement_allowed(sql, staging_prefixes=_STAGING, managed_catalogs=_MANAGED)
