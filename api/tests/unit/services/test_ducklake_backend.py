"""The DuckLake backend's pure logic: naming, quoting, capabilities, gating.

Anything needing a live catalog database lives in
`api/tests/integration/test_ducklake_catalog.py`.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import HTTPException

from api.config import settings
from api.models.catalog import KIND_DUCKLAKE, Catalog
from api.services.catalog_backends import (
    CatalogBackendConflict,
    CatalogBackendError,
    CatalogBackendNotFound,
    CatalogBackendUnavailable,
)
from api.services.catalog_backends.ducklake import (
    _TYPE_TO_DUCKDB,
    DUCKLAKE_CAPABILITIES,
    DuckLakeCatalogBackend,
    _columns_by_table,
    _is_missing_relation,
    _quote,
    metadata_schema_for,
)


def _catalog(slug: str = "raw") -> Catalog:
    return Catalog(
        slug=slug, name=slug, kind=KIND_DUCKLAKE, metadata_schema=metadata_schema_for(slug)
    )


def test_metadata_schema_is_derived_from_the_slug():
    assert metadata_schema_for("raw") == "cat_raw"
    assert metadata_schema_for("my_catalog_2") == "cat_my_catalog_2"


def test_metadata_schema_refuses_to_exceed_the_postgres_identifier_limit():
    """Postgres truncates at 63 characters, leaving a schema that does not exist."""
    assert len(metadata_schema_for("a" * 59)) == 63
    with pytest.raises(CatalogBackendError, match="63-character"):
        metadata_schema_for("a" * 60)


def test_quote_doubles_embedded_quotes():
    assert _quote("cat_raw") == '"cat_raw"'
    assert _quote('we"ird') == '"we""ird"'


@pytest.mark.asyncio
async def test_operations_are_refused_while_ducklake_is_disabled():
    """Off by default: refused up front rather than failing with a connection error."""
    original = settings.ducklake_enabled
    settings.ducklake_enabled = False
    try:
        with pytest.raises(CatalogBackendUnavailable, match="DUCKLAKE_ENABLED"):
            await DuckLakeCatalogBackend().ensure(_catalog())
    finally:
        settings.ducklake_enabled = original


@pytest.mark.asyncio
async def test_a_catalog_without_a_metadata_schema_is_an_error_not_a_crash():
    original = settings.ducklake_enabled
    settings.ducklake_enabled = True
    try:
        broken = Catalog(slug="raw", name="raw", kind=KIND_DUCKLAKE, metadata_schema=None)
        with pytest.raises(CatalogBackendError, match="metadata schema"):
            await DuckLakeCatalogBackend().ensure(broken)
    finally:
        settings.ducklake_enabled = original


@pytest.mark.asyncio
async def test_deprovisioning_a_catalog_with_no_schema_is_a_no_op():
    """Drop is idempotent, matching the Polaris backend's NotFound tolerance."""
    await DuckLakeCatalogBackend().deprovision(
        Catalog(slug="raw", name="raw", kind=KIND_DUCKLAKE, metadata_schema=None)
    )


def _dbapi_error(sqlstate: str | None) -> Exception:
    """A SQLAlchemy-shaped wrapper around a driver error carrying a SQLSTATE."""
    orig = type("PGError", (Exception,), {"sqlstate": sqlstate})()
    return type("DBAPIError", (Exception,), {"orig": orig})()


def test_missing_relation_is_recognised_but_other_failures_are_not():
    """A never-attached catalog reads empty; a real failure still raises.

    Keyed on SQLSTATE: asyncpg does not guarantee its exception repr.
    """
    assert _is_missing_relation(_dbapi_error("42P01")) is True  # undefined_table
    assert _is_missing_relation(_dbapi_error("3F000")) is True  # invalid_schema_name
    assert _is_missing_relation(_dbapi_error("42501")) is False  # insufficient_privilege
    assert _is_missing_relation(_dbapi_error(None)) is False
    assert _is_missing_relation(Exception("connection refused")) is False
    # A driver exception raised directly, not wrapped.
    bare = type("PGError", (Exception,), {"sqlstate": "42P01"})()
    assert _is_missing_relation(bare) is True


def test_capabilities_are_stated_honestly():
    caps = DUCKLAKE_CAPABILITIES
    # The trade-off a user makes when choosing DuckLake, and the one thing it
    # does that Iceberg cannot.
    assert caps.external_engine_readable is False
    assert caps.supports_maintenance_apply is True
    # Relocating is a prefix copy plus one row, not a metadata-tree rewrite.
    assert caps.supports_storage_migration is True


def test_every_offered_column_type_is_representable_in_ducklake():
    """AllowedColumnType is a Literal of eight scalars, all representable."""
    from api.schemas.catalog import AllowedColumnType

    assert set(AllowedColumnType.__args__) <= set(_TYPE_TO_DUCKDB)


# --- DDL generation ---------------------------------------------------------
# Asserts the SQL the backend emits and how it classifies the agent's answer;
# the integration suite executes the statements for real.


class _RecordingQueryService:
    """Stands in for services.query, capturing the dispatched SQL."""

    def __init__(self, status: str = "done", error: str | None = None, agent: object = True):
        self.sql: list[str] = []
        self.origin: list[str | None] = []
        self._status, self._error, self._agent = status, error, agent

    async def pick_agent_for(self, db, workspace, *, principal_id=None):  # noqa: ANN001
        return self._agent

    async def no_agent_error(self, db, workspace, *, principal_id, fallback):  # noqa: ANN001
        return HTTPException(
            status_code=503, detail={"error": "no_compute_available", "detail": fallback}
        )

    async def run_sync_query(self, db, **kwargs):  # noqa: ANN001
        self.sql.append(kwargs["sql"])
        self.origin.append(kwargs.get("origin"))
        return type("Q", (), {"status": self._status, "error": self._error})()


def _patch_query_service(monkeypatch, svc: _RecordingQueryService) -> _RecordingQueryService:
    """`_run_ddl` resolves `api.services.query`, so patch it on the package."""
    import api.services

    monkeypatch.setattr(api.services, "query", svc, raising=False)
    return svc


@pytest.fixture
def recording(monkeypatch):
    return _patch_query_service(monkeypatch, _RecordingQueryService())


def _ctx():
    from api.services.catalog_backends import WriteContext

    return WriteContext(workspace=object(), user=type("U", (), {"id": "u1"})(), db=object())


@pytest.mark.asyncio
async def test_create_schema_sql(recording):
    await DuckLakeCatalogBackend().create_schema(_catalog(), "staging", _ctx())
    assert recording.sql == [
        'CREATE SCHEMA "cat_raw_slug_placeholder"."staging"'.replace(
            "cat_raw_slug_placeholder", "raw"
        )
    ]
    # Metadata DDL stays out of the user's query history.
    assert recording.origin == ["metadata"]


@pytest.mark.asyncio
async def test_create_table_sql_carries_types_and_nullability(recording):
    from api.schemas.catalog import ColumnSpec

    backend = DuckLakeCatalogBackend()
    columns = [
        ColumnSpec(name="id", type="BIGINT", nullable=False),
        ColumnSpec(name="label", type="VARCHAR", nullable=True),
        ColumnSpec(name="amount", type="DECIMAL", nullable=True),
    ]

    # get_table reads the result back; short-circuit it.
    async def _get_table(*a, **k):
        return None

    backend.get_table = _get_table  # type: ignore[method-assign]
    await backend.create_table(_catalog(), "staging", "orders", columns, _ctx())
    assert recording.sql == [
        'CREATE TABLE "raw"."staging"."orders" '
        '("id" BIGINT NOT NULL, "label" VARCHAR, "amount" DECIMAL(38,9))'
    ]


@pytest.mark.asyncio
async def test_drop_statements(recording):
    backend = DuckLakeCatalogBackend()
    await backend.delete_table(_catalog(), "staging", "orders", _ctx())
    await backend.delete_schema(_catalog(), "staging", _ctx())
    assert recording.sql == [
        'DROP TABLE "raw"."staging"."orders"',
        'DROP SCHEMA "raw"."staging"',
    ]


@pytest.mark.asyncio
async def test_cascade_drops_a_schema_in_one_statement(recording):
    """DuckLake DDL is one agent round-trip per statement, so cascade does 50
    tables in one rather than 50 dispatches on one request."""
    await DuckLakeCatalogBackend().delete_schema(_catalog(), "staging", _ctx(), cascade=True)
    assert recording.sql == ['DROP SCHEMA "raw"."staging" CASCADE']


@pytest.mark.asyncio
async def test_no_agent_explains_why_one_is_needed(monkeypatch):
    """With nothing running it answers the code the web app offers to start compute on."""
    _patch_query_service(monkeypatch, _RecordingQueryService(agent=None))
    with pytest.raises(HTTPException) as exc:
        await DuckLakeCatalogBackend().create_schema(_catalog(), "staging", _ctx())
    assert exc.value.status_code == 503
    assert exc.value.detail["error"] == "no_compute_available"
    assert "runs on an agent" in exc.value.detail["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("Schema with name staging already exists", CatalogBackendConflict),
        ("Table with name orders does not exist", CatalogBackendNotFound),
        ("connection reset by peer", CatalogBackendUnavailable),
    ],
)
async def test_agent_failures_map_to_the_seam_vocabulary(monkeypatch, error, expected):
    """A DuckLake DDL failure maps to the same HTTP status as a Polaris one."""
    _patch_query_service(monkeypatch, _RecordingQueryService(status="failed", error=error))
    with pytest.raises(expected):
        await DuckLakeCatalogBackend().create_schema(_catalog(), "staging", _ctx())


# --- Views ------------------------------------------------------------------

_MADE, _ALTERED = datetime(2026, 1, 2, tzinfo=UTC), datetime(2026, 3, 4, tzinfo=UTC)


@pytest.mark.asyncio
async def test_views_are_read_live_from_ducklake_view():
    backend = DuckLakeCatalogBackend()
    rows = _FakeRows([("daily", "uuid-9")])
    backend._rows = rows  # type: ignore[method-assign]

    [view] = await backend.list_views(_catalog(), "analytics")

    assert (view.name, view.table_type, view.table_id) == ("daily", "VIEW", "uuid-9")
    assert "ducklake_view" in rows.sql[0]
    assert "v.end_snapshot IS NULL" in rows.sql[0]


@pytest.mark.asyncio
async def test_a_views_definition_names_its_own_catalog():
    backend = DuckLakeCatalogBackend()
    backend._rows = _FakeRows(  # type: ignore[method-assign]
        [("uuid-9", "SELECT a FROM {DUCKLAKE_CATALOG}.s.t", "per day", _MADE, _ALTERED)]
    )

    view = await backend.get_view(_catalog("raw"), "s", "daily")

    assert view.view_definition == "SELECT a FROM raw.s.t"
    assert (view.comment, view.created, view.last_modified) == ("per day", _MADE, _ALTERED)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("comment", "properties"), [("a table", {"comment": "a table"}), (None, {})]
)
async def test_a_tables_comment_is_also_a_property_as_icebergs_is(comment, properties):
    backend = DuckLakeCatalogBackend()

    async def rows(catalog, sql, params, *, operation="read"):
        if operation == "get_table":
            return [(3, "uuid-1", 1, 100, comment, _MADE)]
        return [("id", "int32", True, 1, "the id")]

    backend._rows = rows  # type: ignore[method-assign]

    table = await backend.get_table(_catalog(), "s", "t")

    assert (table.comment, table.properties) == (comment, properties)
    assert [c.description for c in table.columns] == ["the id"]


@pytest.mark.asyncio
async def test_a_views_comment_is_also_a_property():
    backend = DuckLakeCatalogBackend()
    backend._rows = _FakeRows(  # type: ignore[method-assign]
        [("uuid-9", "SELECT 1", "per day", _MADE, _ALTERED)]
    )

    view = await backend.get_view(_catalog(), "s", "daily")

    assert view.properties == {"comment": "per day"}


@pytest.mark.asyncio
async def test_a_missing_view_is_not_found():
    backend = DuckLakeCatalogBackend()
    backend._rows = _FakeRows([])  # type: ignore[method-assign]

    with pytest.raises(CatalogBackendNotFound):
        await backend.get_view(_catalog(), "s", "nope")


# --- Snapshot derivation and the purge contract -----------------------------


class _FakeRows:
    """Stands in for the catalog database, capturing the SQL it is asked for."""

    def __init__(self, rows: list) -> None:
        self.rows, self.sql, self.operations = rows, [], []

    async def __call__(self, catalog, sql, params, *, operation="read"):  # noqa: ANN001
        self.sql.append(" ".join(sql.split()))
        self.operations.append(operation)
        return self.rows


@pytest.mark.asyncio
async def test_snapshot_derivation_covers_files_deletes_and_the_table_itself():
    """History unions the table, data-file, delete-file and inlined-change sources."""
    from datetime import UTC, datetime

    backend = DuckLakeCatalogBackend()
    rows = _FakeRows(
        [
            (7, datetime(2026, 9, 1, 12, 0, tzinfo=UTC), 2, 7),
            (4, datetime(2026, 8, 1, 12, 0, tzinfo=UTC), 1, 7),
        ]
    )
    backend._rows = rows  # type: ignore[method-assign]
    got = await backend.list_snapshots(_catalog(), "analytics", "t")

    sql = rows.sql[0]
    assert "ducklake_table" in sql
    assert "ducklake_data_file" in sql
    assert "ducklake_delete_file" in sql
    assert "ducklake_snapshot_changes" in sql
    # Newest first; the catalog's current snapshot is current, and all are
    # catalog-granularity.
    assert [s.snapshot_id for s in got] == [7, 4]
    assert [s.is_current for s in got] == [True, False]
    assert all(s.granularity == "catalog" for s in got)


@pytest.mark.asyncio
async def test_a_snapshot_is_current_only_when_it_is_the_catalogs_current_one():
    """Another table's later commit leaves this table's newest snapshot not current."""
    from datetime import UTC, datetime

    backend = DuckLakeCatalogBackend()
    rows = _FakeRows(
        [
            (7, datetime(2026, 9, 1, 12, 0, tzinfo=UTC), 2, 9),
            (4, datetime(2026, 8, 1, 12, 0, tzinfo=UTC), 1, 9),
        ]
    )
    backend._rows = rows  # type: ignore[method-assign]
    got = await backend.list_snapshots(_catalog(), "analytics", "t")

    assert [s.is_current for s in got] == [False, False]
    assert "(SELECT max(snapshot_id) FROM {schema}.ducklake_snapshot)" in rows.sql[0]


@pytest.mark.asyncio
async def test_a_table_with_no_history_returns_nothing_rather_than_failing():
    backend = DuckLakeCatalogBackend()
    backend._rows = _FakeRows([])  # type: ignore[method-assign]
    assert await backend.list_snapshots(_catalog(), "analytics", "t") == []


def test_naive_snapshot_timestamps_are_read_as_utc():
    """A naive datetime read as local time would shift every snapshot."""
    from datetime import UTC, datetime

    from api.services.catalog_backends.ducklake import _epoch_ms

    aware = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)
    naive = datetime(2026, 9, 1, 12, 0)
    assert _epoch_ms(naive) == _epoch_ms(aware)


@pytest.mark.asyncio
async def test_a_purge_failure_never_blocks_the_drop(monkeypatch, caplog):
    """A storage failure leaves orphaned objects and a loud log, not an
    un-droppable catalog."""
    import api.services.catalog_backends.ducklake as mod
    import api.services.session_credentials as creds

    def _boom(*a, **k):
        raise RuntimeError("object store unreachable")

    monkeypatch.setattr(mod, "_purge_s3_prefix", _boom)
    # `_purge_data` imports these lazily, so they are patched at their source.
    monkeypatch.setattr(creds, "build_storage_block", lambda *a, **k: {"type": "s3"})
    monkeypatch.setattr(creds, "ducklake_data_path", lambda c: "s3://w/raw/")

    from api.models.storage_backend import StorageBackend

    cat = _catalog()
    cat.storage_backend = StorageBackend(kind="object_store", name="b", root_uri="")
    with caplog.at_level("WARNING"):
        await DuckLakeCatalogBackend()._purge_data(cat)
    assert "orphaned" in caplog.text


@pytest.mark.asyncio
async def test_inlined_writes_are_matched_a_token_at_a_time():
    """A substring match for table 1 would also match table 13; `_` is escaped."""
    backend = DuckLakeCatalogBackend()
    rows = _FakeRows([])
    backend._rows = rows  # type: ignore[method-assign]
    await backend.list_snapshots(_catalog(), "analytics", "t")

    sql = rows.sql[0]
    assert "string_to_array(c.changes_made, ',')" in sql
    assert "split_part(tok, ':', 2) = tbl.table_id::text" in sql
    assert "ESCAPE" in sql


@pytest.mark.asyncio
async def test_schema_changes_are_matched_by_their_altered_table_token():
    """An ALTER or a COMMENT leaves no file or table row, only `altered_table:<id>`."""
    backend = DuckLakeCatalogBackend()
    rows = _FakeRows([])
    backend._rows = rows  # type: ignore[method-assign]
    await backend.list_snapshots(_catalog(), "analytics", "t")

    assert "tok LIKE 'altered@_table:%' ESCAPE '@'" in rows.sql[0]


@pytest.mark.asyncio
async def test_a_table_carries_the_size_the_catalog_already_knows():
    """ducklake_table_stats' byte total is surfaced without an agent probe."""
    backend = DuckLakeCatalogBackend()
    backend._rows = _FakeRows(  # type: ignore[method-assign]
        [("events", "uuid-1", 5000, 20994)]
    )
    tables = await backend.list_tables(_catalog(), "analytics")

    assert [t.size_bytes for t in tables] == [20994]


@pytest.mark.asyncio
async def test_a_table_with_no_stats_row_reports_no_size():
    """A table written but never stat-ted; None, not a confident zero."""
    backend = DuckLakeCatalogBackend()
    backend._rows = _FakeRows([("events", "uuid-1", None, None)])  # type: ignore[method-assign]
    tables = await backend.list_tables(_catalog(), "analytics")

    assert tables[0].size_bytes is None


@pytest.mark.asyncio
async def test_each_metadata_read_is_named_for_its_metric_label():
    """The operation label is a fixed name, keeping label cardinality bounded."""
    backend = DuckLakeCatalogBackend()
    rows = _FakeRows([])
    backend._rows = rows  # type: ignore[method-assign]

    await backend.list_schemas(_catalog())
    await backend.list_tables(_catalog(), "analytics")
    await backend.list_snapshots(_catalog(), "analytics", "t")

    assert rows.operations == ["list_schemas", "list_tables", "list_snapshots"]


# --- Error taxonomy ---------------------------------------------------------
# DuckLake DDL errors come back as text, so the seam's exception is chosen by
# matching it. Real messages captured from DuckDB 1.5.5; a missing schema says
# "not found", not "does not exist".


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ('Catalog Error: Schema with name "analytics" already exists!', CatalogBackendConflict),
        ('Catalog Error: Table with name "events" already exists!', CatalogBackendConflict),
        ("Catalog Error: Table with name nope does not exist!", CatalogBackendNotFound),
        (
            'Binder Error: Schema "nope" not found in DuckLakeCatalog "lake"',
            CatalogBackendNotFound,
        ),
        ("IO Error: could not reach the object store", CatalogBackendUnavailable),
    ],
)
@pytest.mark.asyncio
async def test_a_real_duckdb_failure_maps_to_the_right_seam_error(message, expected, monkeypatch):
    """Drives `_run_ddl` with messages DuckDB actually emits."""
    from types import SimpleNamespace

    from api.services import query as query_service

    async def _agent(db, workspace, *, principal_id=None):  # noqa: ANN001
        return SimpleNamespace(id="agent-1")

    async def _run(db, **kwargs):  # noqa: ANN001
        return SimpleNamespace(status="failed", error=message)

    monkeypatch.setattr(query_service, "pick_agent_for", _agent)
    monkeypatch.setattr(query_service, "run_sync_query", _run)

    ctx = SimpleNamespace(db=None, workspace=SimpleNamespace(id="ws"), user=SimpleNamespace(id="u"))
    with pytest.raises(expected):
        await DuckLakeCatalogBackend()._run_ddl(_catalog(), "CREATE SCHEMA x", ctx, what="create")


@pytest.mark.asyncio
async def test_ddl_with_no_agent_says_why_rather_than_timing_out(monkeypatch):
    """A DuckLake catalog can be browsed with no compute, but not changed --
    only the extension can commit its DDL. The 503 should explain that."""
    from types import SimpleNamespace

    from api.services import query as query_service

    async def _none(db, workspace, *, principal_id=None):  # noqa: ANN001
        return None

    async def _nothing_runs(db, workspace, **kwargs):  # noqa: ANN001, ANN003
        return query_service.ComputeDecision(
            query_service.Placement.UNAVAILABLE, reason="no_compute"
        )

    monkeypatch.setattr(query_service, "pick_agent_for", _none)
    monkeypatch.setattr(query_service, "resolve_compute", _nothing_runs)

    ctx = SimpleNamespace(db=None, workspace=SimpleNamespace(id="ws"), user=SimpleNamespace(id="u"))
    with pytest.raises(HTTPException) as exc:
        await DuckLakeCatalogBackend()._run_ddl(_catalog(), "CREATE SCHEMA x", ctx, what="create")
    assert exc.value.status_code == 503
    assert exc.value.detail["error"] == "no_compute_available"
    assert "only the DuckLake extension" in exc.value.detail["detail"]


@pytest.mark.asyncio
async def test_ddl_the_query_gate_refuses_is_a_bad_request(monkeypatch):
    """DuckLake DDL passes the query gate; a refusal surfaces as a bad request."""
    from types import SimpleNamespace

    from api.services import query as query_service
    from api.services.catalog_backends import CatalogBackendBadRequest

    async def _agent(db, workspace, *, principal_id=None):  # noqa: ANN001
        return SimpleNamespace(id="agent-1")

    async def no_dispatch(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("a refused statement must not be dispatched")

    monkeypatch.setattr(query_service, "pick_agent_for", _agent)
    monkeypatch.setattr(query_service, "dispatch_query", no_dispatch)

    ctx = SimpleNamespace(db=None, workspace=SimpleNamespace(id="ws"), user=SimpleNamespace(id="u"))
    with pytest.raises(CatalogBackendBadRequest, match="Could not create"):
        await DuckLakeCatalogBackend()._run_ddl(_catalog(), "INSTALL httpfs", ctx, what="create")


def test_ducklake_columns_are_typed_as_duckdb_shows_them():
    """Rows as `ducklake_column` holds them for a table made on DuckDB 1.5.6:
    `(table_id, column_id, parent_column, name, column_type, nulls_allowed)`,
    each with its `ducklake_column_tag` comment beside it."""
    rows = [
        (1, 1, None, "id", "int64", False, "the key"),
        (1, 2, None, "point", "struct", True, None),
        (1, 3, 2, "x", "int32", True, None),
        (1, 4, 2, "y z", "varchar", True, None),
        (1, 5, None, "tags", "list", True, None),
        (1, 6, 5, "element", "varchar", True, None),
        (1, 7, None, "attrs", "map", True, None),
        (1, 8, 7, "key", "varchar", True, None),
        (1, 9, 7, "value", "struct", True, None),
        (1, 10, 9, "r", "float64", True, None),
        (2, 11, None, "price", "decimal(10,2)", True, None),
    ]

    columns = _columns_by_table(rows)

    assert [(c.name, c.position, c.duckdb_type, c.nullable) for c in columns[1]] == [
        ("id", 0, "BIGINT", False),
        ("point", 1, 'STRUCT(x INTEGER, "y z" VARCHAR)', True),
        ("tags", 2, "VARCHAR[]", True),
        ("attrs", 3, "MAP(VARCHAR, STRUCT(r DOUBLE))", True),
    ]
    assert [c.description for c in columns[1]] == ["the key", None, None, None]
    assert [(c.type_text, c.duckdb_type) for c in columns[2]] == [
        ("decimal(10,2)", "DECIMAL(10,2)")
    ]


async def test_ducklake_macros_are_listed_by_overload(monkeypatch):
    """Rows as DuckLake holds them on DuckDB 1.5.6 for `analytics.add_tax(x, rate :=
    0.2)`, a table macro `recent(n INTEGER)` and a macro `twoway` with two overloads."""

    async def rows(self, catalog, sql, params, *, operation="read"):  # noqa: ANN001, ARG001
        if operation == "describe_catalog_macros":
            return [
                ("analytics", 2, "add_tax", 0, "scalar", "(x * (1 + rate))"),
                ("main", 3, "recent", 0, "table", 'SELECT "range" AS i FROM "range"(n)'),
                ("main", 4, "twoway", 0, "scalar", "a"),
                ("main", 4, "twoway", 1, "scalar", "(a + b)"),
            ]
        return [
            (2, 0, "x", "unknown"),
            (2, 0, "rate", "unknown"),
            (3, 0, "n", "int32"),
            (4, 0, "a", "unknown"),
            (4, 1, "a", "unknown"),
            (4, 1, "b", "unknown"),
        ]

    monkeypatch.setattr(DuckLakeCatalogBackend, "_rows", rows)

    routines = await DuckLakeCatalogBackend()._routines(_catalog())

    assert [
        (r.schema_name, r.name, r.overload, r.routine_type, r.parameters) for r in routines
    ] == [
        ("analytics", "add_tax", 0, "macro", ["x", "rate"]),
        ("main", "recent", 0, "table_macro", ["n INTEGER"]),
        ("main", "twoway", 0, "macro", ["a"]),
        ("main", "twoway", 1, "macro", ["a", "b"]),
    ]
    assert routines[1].definition == 'SELECT "range" AS i FROM "range"(n)'


async def test_a_catalog_without_macros_lists_none(monkeypatch):
    async def rows(self, catalog, sql, params, *, operation="read"):  # noqa: ANN001, ARG001
        assert operation == "describe_catalog_macros", "parameters need not be read"
        return []

    monkeypatch.setattr(DuckLakeCatalogBackend, "_rows", rows)

    assert await DuckLakeCatalogBackend()._routines(_catalog()) == []
