"""Unit tests for the scoped-grant resolution engine and SQL ref extraction."""

from __future__ import annotations

import duckdb
import pytest

from api.models.catalog_grant import CatalogGrant
from api.services.grants import (
    PG_CATALOG_VIEWS,
    SYSTEM_MAIN_LISTING_VIEWS,
    GrantDenied,
    access_tier,
    extract_table_refs,
    file_read_reason,
    is_exempt_ref,
    metadata_enumeration_reason,
    schema_visible,
    tier_rank,
)


def _grant(tier: str, schema: str | None = None, table: str | None = None) -> CatalogGrant:
    """A detached CatalogGrant for pure-function tests (no session needed)."""
    return CatalogGrant(tier=tier, schema_name=schema, table_name=table)


# --- access_tier: granularity, hierarchy, cap -------------------------------


def test_catalog_level_grant_covers_every_node():
    grants = [_grant("reader")]  # catalog-level (both NULL)
    assert access_tier(grants, "reader", "marketing", "leads") == "reader"
    assert access_tier(grants, "reader", "finance", "ledger") == "reader"
    assert access_tier(grants, "reader", None, None) == "reader"


def test_schema_grant_covers_only_its_schema():
    grants = [_grant("reader", schema="marketing")]
    assert access_tier(grants, "reader", "marketing", "leads") == "reader"
    assert access_tier(grants, "reader", "finance", "ledger") is None


def test_schema_grant_covers_future_table():
    """A schema-level grant covers a table created after the grant — no
    re-granting needed (future-grants-for-free)."""
    grants = [_grant("reader", schema="marketing")]
    # A brand-new table name never mentioned in any grant still resolves.
    assert access_tier(grants, "reader", "marketing", "brand_new_table") == "reader"


def test_table_grant_is_exact():
    grants = [_grant("reader", schema="marketing", table="leads")]
    assert access_tier(grants, "reader", "marketing", "leads") == "reader"
    assert access_tier(grants, "reader", "marketing", "other") is None
    # A table grant does not authorize acting on the whole schema.
    assert access_tier(grants, "reader", "marketing", None) is None


def test_highest_covering_grant_wins():
    grants = [_grant("metadata"), _grant("writer", schema="marketing")]
    assert access_tier(grants, "writer", "marketing", "leads") == "writer"
    assert access_tier(grants, "writer", "finance", "ledger") == "metadata"


def test_metadata_tier_resolves():
    grants = [_grant("metadata", schema="marketing", table="leads")]
    assert access_tier(grants, "reader", "marketing", "leads") == "metadata"


@pytest.mark.parametrize("tier", ["metadata", "reader", "writer"])
def test_each_tier_at_each_granularity(tier):
    for schema, table in [(None, None), ("s", None), ("s", "t")]:
        grants = [_grant(tier, schema=schema, table=table)]
        assert access_tier(grants, "writer", "s", "t") == tier


def test_role_cap_cannot_promote_reader():
    """A schema-level writer grant cannot promote a workspace `reader`."""
    grants = [_grant("writer", schema="marketing")]
    assert access_tier(grants, "reader", "marketing", "leads") == "reader"
    assert access_tier(grants, "writer", "marketing", "leads") == "writer"


def test_owner_role_caps_at_writer():
    grants = [_grant("writer")]
    assert access_tier(grants, "owner", "s", "t") == "writer"


def test_no_grant_no_access():
    assert access_tier([], "writer", "s", "t") is None


def test_no_membership_no_access():
    assert access_tier([_grant("writer")], None, "s", "t") is None


# --- schema_visible: list filtering -----------------------------------------


def test_schema_visible_via_catalog_grant():
    assert schema_visible([_grant("metadata")], "anything") is True


def test_schema_visible_via_table_grant_bubbles_up():
    grants = [_grant("reader", schema="marketing", table="leads")]
    assert schema_visible(grants, "marketing") is True
    assert schema_visible(grants, "finance") is False


def test_tier_rank_ordering():
    assert tier_rank("metadata") < tier_rank("reader") < tier_rank("writer")
    assert tier_rank(None) == -1


# --- extract_table_refs ------------------------------------------------------


def _tuples(sql):
    return {(r.catalog, r.schema, r.table, r.is_target) for r in extract_table_refs(sql)}


def test_extract_qualified_select():
    assert _tuples("SELECT * FROM cat.sch.tbl") == {("cat", "sch", "tbl", False)}


def test_extract_join_lists_every_source():
    refs = _tuples("SELECT * FROM sch.a x JOIN other b ON x.id=b.id")
    assert (None, "sch", "a", False) in refs
    assert (None, None, "other", False) in refs


@pytest.mark.parametrize(
    ("sql", "tables"),
    [
        # A CTE is visible to what follows it, in the query it belongs to.
        ("WITH t AS (SELECT 1 AS x) SELECT * FROM t", []),
        ("WITH t AS (SELECT 1 AS x) SELECT (SELECT x FROM t), EXISTS (FROM t)", []),
        ("WITH t AS (SELECT 1 AS x) SELECT * FROM (SELECT * FROM (SELECT * FROM t))", []),
        ("WITH t AS (SELECT 1 AS x) SELECT 2 UNION ALL SELECT * FROM t", []),
        ("WITH t AS (SELECT 1 AS x) (SELECT * FROM t)", []),
        ("WITH t AS (SELECT 1 AS x), a AS (SELECT * FROM t) SELECT * FROM a", []),
        ("SELECT * FROM (WITH t AS (SELECT 1 AS x) SELECT * FROM t)", []),
        ("CREATE TABLE u AS WITH t AS (SELECT 1 AS x) SELECT * FROM t", ["u"]),
        ("INSERT INTO u WITH t AS (SELECT 1 AS x) SELECT * FROM t", ["u"]),
        # Anywhere else the name is the table's.
        ("WITH t AS (SELECT * FROM t) SELECT * FROM t", ["t"]),
        ("WITH a AS (SELECT * FROM t), t AS (SELECT 1 AS x) SELECT * FROM a", ["t"]),
        ("SELECT * FROM t UNION ALL (WITH t AS (SELECT 1 AS x) SELECT x FROM t)", ["t"]),
        ("(WITH t AS (SELECT 1 AS x) SELECT x FROM t) UNION ALL SELECT * FROM t", ["t"]),
        ("SELECT * FROM (WITH t AS (SELECT 1 AS x) SELECT * FROM t), t AS r", ["t"]),
        ("WITH a AS (WITH t AS (SELECT 1 AS x) SELECT * FROM t) SELECT * FROM a, t", ["t"]),
        ("SELECT x FROM t WHERE x IN (WITH t AS (SELECT 1 AS x) SELECT x FROM t)", ["t"]),
        ("INSERT INTO u WITH t AS (SELECT * FROM t) SELECT * FROM t", ["t", "u"]),
        # A CTE is not something a statement can write.
        ("WITH t AS (SELECT 1 AS x) INSERT INTO t SELECT * FROM t", ["t"]),
        # Only the second half of a recursive CTE reads the CTE.
        ("WITH RECURSIVE t AS (SELECT 1 UNION ALL SELECT x FROM t) SELECT * FROM t", []),
        ("WITH RECURSIVE t AS (SELECT x FROM t UNION ALL SELECT x FROM t) SELECT * FROM t", ["t"]),
        ("WITH RECURSIVE t AS (SELECT * FROM t) SELECT * FROM t", ["t"]),
        ("WITH RECURSIVE t AS (SELECT 1 EXCEPT SELECT x FROM t) SELECT * FROM t", ["t"]),
        ("WITH t AS (SELECT 1 UNION ALL SELECT x FROM t) SELECT * FROM t", ["t"]),
        (
            "WITH RECURSIVE t AS (SELECT 1 UNION ALL SELECT x FROM u), u AS (SELECT 1 AS x) "
            "SELECT * FROM t",
            ["u"],
        ),
        # A name with a schema is never a CTE's.
        ("WITH t AS (SELECT 1 AS x) SELECT * FROM s.t", ["t"]),
        ("WITH RECURSIVE t AS (SELECT * FROM t EXCEPT SELECT 1) SELECT * FROM t", ["t"]),
        ("WITH RECURSIVE a AS (SELECT * FROM t), t AS (SELECT 1 AS x) SELECT * FROM a", ["t"]),
    ],
)
def test_extract_takes_a_name_as_a_cte_only_where_duckdb_does(sql, tables):
    assert sorted({r.table for r in extract_table_refs(sql)}) == tables


def test_extract_excludes_cte_alias():
    refs = extract_table_refs("WITH foo AS (SELECT * FROM realtbl) SELECT * FROM foo")
    names = {r.table for r in refs}
    assert "realtbl" in names
    assert "foo" not in names


def test_extract_insert_select_target_vs_source():
    refs = {
        (r.table, r.is_target)
        for r in extract_table_refs("INSERT INTO cat.s.t SELECT * FROM cat.s.src")
    }
    assert ("t", True) in refs
    assert ("src", False) in refs


def test_extract_merge_target_and_source():
    sql = "MERGE INTO cat.s.t USING cat.s.src ON t.id=src.id WHEN MATCHED THEN DELETE"
    refs = {(r.table, r.is_target) for r in extract_table_refs(sql)}
    assert ("t", True) in refs
    assert ("src", False) in refs


def test_extract_update_with_subquery_source():
    sql = "UPDATE cat.s.t SET x=1 WHERE id IN (SELECT id FROM cat.s.other)"
    refs = {(r.table, r.is_target) for r in extract_table_refs(sql)}
    assert ("t", True) in refs
    assert ("other", False) in refs


def test_extract_drop_target():
    refs = extract_table_refs("DROP TABLE cat.s.t")
    assert len(refs) == 1 and refs[0].is_target and refs[0].table == "t"


def test_extract_drop_multi_table_targets():
    # sqlglot >=30.18 parses a comma-separated DROP's targets into a `tables`
    # list rather than a single `this` — both tables must still resolve as
    # write targets.
    refs = extract_table_refs("DROP TABLE cat.s.t1, cat.s.t2")
    assert len(refs) == 2 and all(r.is_target for r in refs)
    assert {r.table for r in refs} == {"t1", "t2"}


@pytest.mark.parametrize("sql", ["TRUNCATE TABLE cat.s.t", "TRUNCATE cat.s.t"])
def test_extract_truncate_target(sql):
    # sqlglot parses TRUNCATE to its own node whose target lives in `expressions`,
    # not `this` — so it needs `writer`, like the DELETE DuckDB turns it into.
    refs = extract_table_refs(sql)
    assert len(refs) == 1 and refs[0].is_target and refs[0].table == "t"


def test_extract_alter_target():
    refs = extract_table_refs("ALTER TABLE cat.s.t ADD COLUMN c INTEGER")
    assert len(refs) == 1 and refs[0].is_target and refs[0].table == "t"


def test_extract_cross_catalog_join():
    refs = _tuples("SELECT * FROM cat_a.s.t JOIN cat_b.s.u ON t.id=u.id")
    assert ("cat_a", "s", "t", False) in refs
    assert ("cat_b", "s", "u", False) in refs


def test_extract_parse_failure_is_denied():
    with pytest.raises(GrantDenied):
        extract_table_refs("SELECT FROM WHERE ) (")


# --- exemptions --------------------------------------------------------------


def test_system_catalog_and_info_schema_exempt():
    assert is_exempt_ref("duckhaven", "info_schema") is True
    assert is_exempt_ref(None, "information_schema") is True
    assert is_exempt_ref("mycatalog", "analytics") is False


# --- DESCRIBE is metadata-only ----------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "DESCRIBE cat.s.t",
        # The subquery form dlt and dbt emit, since `information_schema.columns`
        # cannot introspect an attached Iceberg relation.
        "SELECT * FROM (DESCRIBE cat.s.t)",
        "SELECT column_name, column_type FROM (DESCRIBE cat.s.t) WHERE column_name <> 'x'",
    ],
)
def test_describe_ref_is_metadata_only(sql):
    """DESCRIBE reads a relation's shape, never its rows, so it needs only the
    `metadata` tier — the same tier the REST browse endpoint requires to return
    the identical column list."""
    refs = extract_table_refs(sql)
    assert len(refs) == 1
    assert refs[0].table == "t"
    assert refs[0].is_metadata_only is True
    assert refs[0].is_target is False


@pytest.mark.parametrize(
    "sql",
    [
        "DESCRIBE PIVOT cat.s.t ON a USING sum(b)",
        "DESCRIBE SELECT * FROM (PIVOT cat.s.t ON a USING sum(b))",
        "SELECT * FROM (DESCRIBE (PIVOT cat.s.t ON a USING sum(b)))",
        "DESCRIBE SELECT * FROM cat.s.t PIVOT (sum(b) FOR a IN (1, 2))",
        "DESCRIBE UNPIVOT cat.s.t ON a, b INTO NAME k VALUE v",
    ],
)
def test_described_pivot_is_not_metadata_only(sql):
    """A PIVOT names its output columns after values it reads from the table, so
    describing one returns data. Every pivot form under a DESCRIBE keeps needing
    `reader`, not just the `metadata` tier."""
    refs = extract_table_refs(sql)
    assert [(r.table, r.is_metadata_only) for r in refs] == [("t", False)]


@pytest.mark.parametrize("sql", ["SUMMARIZE cat.s.t", "SELECT * FROM cat.s.t"])
def test_row_reading_refs_are_not_metadata_only(sql):
    """SUMMARIZE scans the rows to compute its statistics, so it must keep
    needing `reader` — it is not introspection despite returning a shape-like grid."""
    refs = extract_table_refs(sql)
    assert refs[0].is_metadata_only is False


# --- unfilterable metadata enumeration ---------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM information_schema.schemata",
        # dbt-duckdb qualifies with the `system` catalog; same schema, same leak.
        "SELECT * FROM system.information_schema.tables",
        "SELECT * FROM INFORMATION_SCHEMA.COLUMNS",
        # The meta table functions are a second door onto the same listing, and
        # they parse as a table with an empty name so `extract_table_refs` never
        # sees them.
        "SELECT * FROM duckdb_tables()",
        "SELECT * FROM duckdb_schemas()",
        "SELECT database_name FROM duckdb_columns() WHERE table_name = 'x'",
        "SHOW TABLES",
        "SHOW ALL TABLES",
        "PRAGMA show_tables",
        "PRAGMA database_list",
        # Names one table, but only as a string literal — there is no `exp.Table`
        # to resolve a tier against, so it would read any table's columns unchecked.
        "PRAGMA table_info('cat.s.t')",
        "SELECT * FROM duckdb_indexes()",
        "SELECT * FROM duckdb_sequences()",
        "SELECT * FROM duckdb_dependencies()",
        "SELECT * FROM duckdb_external_file_cache()",
        "PRAGMA show_tables_expanded",
        "PRAGMA storage_info('cat.s.t')",
        "PRAGMA metadata_info",
        # Quoting the name is the same call.
        'SELECT * FROM "duckdb_tables"()',
        "PRAGMA \"table_info\"('cat.s.t')",
        # Any statement in a multi-statement body is enough.
        "SELECT 1; SELECT * FROM duckdb_tables()",
        # DuckDB's Postgres-compatible catalog spans every attachment too: from an
        # open catalog, pg_tables and pg_attribute list a scoped one's tables and
        # columns (verified live on DuckDB 1.5).
        "SELECT * FROM pg_catalog.pg_tables",
        "SELECT * FROM system.pg_catalog.pg_tables",
        "SELECT * FROM PG_CATALOG.PG_CLASS",
        "SELECT attname FROM pg_catalog.pg_attribute",
        # pg_catalog is on DuckDB's search path, so the bare names resolve to it.
        "SELECT schemaname, tablename FROM pg_tables",
        "SELECT relname FROM pg_class",
        "SELECT a.attname FROM pg_attribute a JOIN pg_class c ON a.attrelid = c.oid",
        "SELECT nspname FROM pg_namespace",
        'SELECT * FROM "pg_views"',
        "SELECT * FROM cat.s.t WHERE EXISTS (SELECT 1 FROM pg_indexes)",
        # DuckDB folds a quoted identifier's case when resolving it.
        'SELECT * FROM "PG_Tables"',
        # A CTE named after a view does not hide the view it reads, at the top
        # level or nested: both of these list every attached catalog.
        "WITH pg_tables AS (SELECT * FROM pg_tables) SELECT tablename FROM pg_tables",
        "WITH x AS (SELECT * FROM (WITH pg_tables AS (SELECT 1 AS y) SELECT y FROM pg_tables)) "
        "SELECT tablename FROM pg_tables",
        # So the guard refuses the name even when a CTE would shadow it.
        "WITH pg_tables AS (SELECT 1 AS x) SELECT * FROM pg_tables",
        # The SQLite-compatible listing and the `duckdb_*` views, which resolve
        # without parentheses: both live in `system.main` and span every catalog.
        "SELECT name FROM sqlite_master",
        "SELECT name FROM main.sqlite_master",
        "SELECT name FROM system.main.sqlite_master",
        "SELECT name FROM sqlite_schema",
        "SELECT table_name FROM duckdb_tables",
        "SELECT table_name FROM main.duckdb_columns",
        "SELECT database_name FROM pragma_database_list",
    ],
)
def test_metadata_enumeration_is_rejected(sql):
    reason = metadata_enumeration_reason(sql)
    assert reason is not None
    # The message has to tell the caller where to go instead.
    assert "DESCRIBE" in reason


@pytest.mark.parametrize(
    "sql",
    [
        # DESCRIBE names its object, so it is grant-checked per object instead.
        "DESCRIBE cat.s.t",
        "SELECT * FROM (DESCRIBE cat.s.t)",
        # Touches no catalog object at all.
        "PRAGMA version",
        "SELECT * FROM cat.s.t",
        "SELECT * FROM cat.s.t JOIN cat.s.u ON t.id = u.id",
        # Names shared with the refused functions, used as columns or tables.
        "SELECT snapshots, settings FROM cat.s.t",
        "SELECT * FROM cat.s.settings",
        "SELECT * FROM cat.s.table_info",
        # A qualified table that happens to share a listing view's name.
        "SELECT * FROM cat.s.pg_tables",
        "SELECT * FROM s.pg_class",
        "SELECT * FROM cat.main.sqlite_master",
        "SELECT * FROM s.duckdb_tables",
        # The names DuckDB lists no catalog objects under stay callable.
        "SELECT * FROM duckdb_types()",
    ],
)
def test_ordinary_statements_are_not_enumeration(sql):
    assert metadata_enumeration_reason(sql) is None


def test_the_refused_views_match_the_ones_duckdb_defines():
    """A DuckDB upgrade that adds a listing view should fail here, not leak."""
    views = duckdb.connect().sql(
        "SELECT schema_name, view_name FROM duckdb_views() "
        "WHERE internal AND schema_name IN ('main', 'pg_catalog')"
    )
    defined = {schema: set() for schema in ("main", "pg_catalog")}
    for schema, view in views.fetchall():
        defined[schema].add(view)
    assert defined["pg_catalog"] == PG_CATALOG_VIEWS
    # Neither lists catalog objects: types and the connection's own log lines.
    assert defined["main"] - {"duckdb_types", "duckdb_logs"} == SYSTEM_MAIN_LISTING_VIEWS


def test_enumeration_check_fails_closed_on_unparseable_sql():
    with pytest.raises(GrantDenied):
        metadata_enumeration_reason("SELECT FROM WHERE ) (")


@pytest.mark.parametrize(
    "sql",
    [
        # These name their table only as a string, so there is no object to check.
        "SELECT * FROM pragma_table_info('cat.s.t')",
        "SELECT * FROM pragma_show('cat.s.t')",
        "SELECT * FROM pragma_storage_info('cat.s.t')",
        "SELECT * FROM pragma_metadata_info('cat')",
        "SELECT * FROM iceberg_metadata('cat.s.t')",
        "SELECT * FROM iceberg_snapshots('cat.s.t')",
        "SELECT * FROM iceberg_column_stats('cat.s.t')",
        "SELECT * FROM iceberg_partition_stats('cat.s.t')",
        "SELECT * FROM iceberg_table_properties('cat.s.t')",
        "SELECT * FROM iceberg_schema_properties('cat.s')",
        "SELECT * FROM \"pragma_table_info\"('cat.s.t')",
        "SELECT * FROM main.iceberg_snapshots('cat.s.t')",
        "WITH x AS (SELECT * FROM pragma_show('cat.s.t')) SELECT * FROM x",
    ],
)
def test_string_named_functions_are_rejected(sql):
    reason = metadata_enumeration_reason(sql)
    assert reason is not None
    assert "DESCRIBE" in reason


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM cat.snapshots()",
        "SELECT * FROM cat.table_info()",
        "SELECT * FROM cat.table_changes('t', 0, 3)",
        "SELECT * FROM cat.table_insertions('s', 't', 0, 3)",
        "SELECT * FROM cat.table_deletions('s', 't', 0, 3)",
        "SELECT * FROM cat.current_snapshot()",
        "SELECT * FROM cat.last_committed_snapshot()",
        "SELECT * FROM cat.options()",
        # They also resolve unqualified, or under a schema, against the active
        # DuckLake catalog, so the qualifier cannot tell which catalog they read.
        "SELECT * FROM snapshots()",
        "SELECT * FROM s.table_changes('t', 0, 3)",
        'SELECT * FROM "cat"."snapshots"()',
    ],
)
def test_ducklake_catalog_methods_are_rejected(sql):
    reason = metadata_enumeration_reason(sql)
    assert reason is not None
    assert "History" in reason


def test_a_ducklake_method_spelling_sqlglot_cannot_parse_fails_closed():
    """`cat.settings()` does not parse; an unparseable statement is refused."""
    with pytest.raises(GrantDenied):
        metadata_enumeration_reason("SELECT * FROM cat.settings()")


def test_string_named_rejection_names_the_scoped_catalog():
    reason = metadata_enumeration_reason("SELECT * FROM iceberg_snapshots('x.s.t')", ["hr"])
    assert reason is not None
    assert "`hr` is attached in scoped mode" in reason


_SESSION_STAGING = ["s3://warehouse/cat/_staging/sess-1/"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_parquet('s3://warehouse/cat/s/t/data/x.parquet')",
        "SELECT * FROM 's3://warehouse/cat/s/t/data/x.parquet'",
        "SELECT * FROM read_csv('s3://warehouse/x.csv')",
        "SELECT * FROM read_duckdb('s3://warehouse/x.duckdb')",
        "SELECT * FROM iceberg_scan('s3://warehouse/cat/s/t')",
        "SELECT * FROM \"glob\"('s3://warehouse/*')",
        "SELECT 1; SELECT * FROM read_text('s3://warehouse/x')",
        # Relative file names and the SUMMARIZE string form are file reads too.
        "SELECT * FROM 'result.parquet'",
        "SELECT * FROM '.hidden-file'",
        "SUMMARIZE 'result.parquet'",
    ],
)
def test_file_reads_are_refused_without_a_staging_prefix(sql):
    reason = file_read_reason(sql, [])
    assert reason is not None
    assert "staging prefix" in reason


def test_a_session_may_read_its_own_staging():
    sql = "SELECT * FROM read_parquet('s3://warehouse/cat/_staging/sess-1/in.parquet')"
    assert file_read_reason(sql, _SESSION_STAGING) is None
    other = "SELECT * FROM read_parquet('s3://warehouse/cat/s/t/data/x.parquet')"
    assert file_read_reason(other, _SESSION_STAGING) is not None


@pytest.mark.parametrize(
    "sql",
    ["SELECT * FROM cat.s.t", "SELECT 's3://warehouse/x' AS url", "SELECT * FROM range(3)"],
)
def test_statements_without_a_file_read_pass(sql):
    assert file_read_reason(sql, []) is None


def test_file_read_check_fails_closed_on_unparseable_sql():
    with pytest.raises(GrantDenied):
        file_read_reason("SELECT FROM WHERE ) (", [])
