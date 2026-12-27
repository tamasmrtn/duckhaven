"""The DuckLake catalog backend.

Metadata lives in ``ducklake_*`` tables in one schema of the ``ducklake``
database. Reads go straight to Postgres, so browsing works with no compute
attached. Writes are dispatched to an agent, because only the DuckLake
extension can safely commit them. This is the authoritative store, not a
cache, so it does not violate I3.

Rows are versioned by ``[begin_snapshot, end_snapshot)``; "currently exists"
is ``end_snapshot IS NULL``.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from api.config import settings
from api.db.entra import attach_entra_auth
from api.db.session import engine_kwargs
from api.metrics import record_ducklake_query
from api.services.catalog_backends import (
    CatalogBackendBadRequest,
    CatalogBackendConflict,
    CatalogBackendError,
    CatalogBackendNotFound,
    CatalogBackendUnavailable,
    CatalogCapabilities,
    CatalogColumnInfo,
    CatalogDescription,
    CatalogRoutineInfo,
    CatalogSchemaInfo,
    CatalogTableInfo,
    SnapshotInfo,
    TableVersion,
    WriteContext,
)
from api.services.catalog_types import ducklake_type
from api.services.sql_guard import SQLNotAllowed
from duckhaven_shared.sql import quote_ident as _quote

if TYPE_CHECKING:  # pragma: no cover - typing only
    from api.models.catalog import Catalog
    from api.schemas.catalog import ColumnSpec

logger = logging.getLogger(__name__)

DUCKLAKE_CAPABILITIES = CatalogCapabilities(
    # File paths are relative to the catalog's data path, so relocating is a
    # prefix copy plus one row.
    supports_storage_migration=True,
    external_engine_readable=False,
    supports_maintenance_apply=True,
    supports_iceberg_export=True,
    supports_agentless_ddl=False,
    supported_storage_kinds=("object_store", "s3", "adls_gen2"),
)

# ducklake_column type spelling -> DuckHaven display type. Unknown types pass through.
_DUCKLAKE_TYPE_DISPLAY: dict[str, str] = {
    "int8": "TINYINT",
    "int16": "SMALLINT",
    "int32": "INTEGER",
    "int64": "BIGINT",
    "uint8": "UTINYINT",
    "uint16": "USMALLINT",
    "uint32": "UINTEGER",
    "uint64": "UBIGINT",
    "float32": "FLOAT",
    "float64": "DOUBLE",
    "varchar": "VARCHAR",
    "boolean": "BOOLEAN",
    "date": "DATE",
    "blob": "BLOB",
}

# `ducklake_snapshot_changes` verbs that rewrite a table's files without changing
# its data: flushing inlined rows to Parquet, merging small files, and rewriting
# files to drop deleted rows. Verified against the DuckLake extension on DuckDB
# 1.5.5; the catalog database stores these raw spellings (`ducklake_snapshots()`
# shows friendlier names). Any other verb that names a table changes it.
_DATA_EQUIVALENT_VERBS = frozenset({"inline_flush", "merge_adjacent", "rewrite_delete"})

_TYPE_TO_DUCKDB: dict[str, str] = {
    "INTEGER": "INTEGER",
    "BIGINT": "BIGINT",
    "DOUBLE": "DOUBLE",
    "VARCHAR": "VARCHAR",
    "BOOLEAN": "BOOLEAN",
    "DATE": "DATE",
    "TIMESTAMP": "TIMESTAMP",
    "DECIMAL": "DECIMAL(38,9)",
}

# Serializes changes to DuckLake roles and grants ("dhdl"). One key for every
# catalog, not one per catalog: `GRANT ... ON DATABASE` rewrites the database's
# single pg_database row whichever role it names, and PostgreSQL fails concurrent
# rewrites of a system-catalog row with "tuple concurrently updated".
_GRANTS_LOCK_KEY = 0x6468646C

# Whether a catalog's role, schema and every grant `ensure` makes are already in
# place. Read-only, so concurrent browses never conflict on it.
_ACCESS_IN_PLACE_SQL = """
SELECT r.oid IS NOT NULL AND n.oid IS NOT NULL
   AND has_database_privilege(r.oid, CAST(:database AS text), 'CONNECT')
   AND has_database_privilege(r.oid, CAST(:database AS text), 'TEMPORARY')
   AND has_schema_privilege(r.oid, n.oid, 'USAGE')
   AND has_schema_privilege(r.oid, n.oid, 'CREATE')
   AND NOT EXISTS (
       SELECT 1 FROM pg_class c
       WHERE c.relnamespace = n.oid AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
         AND NOT (
             has_table_privilege(r.oid, c.oid, 'SELECT')
             AND (NOT CAST(:dml AS boolean) OR (
                 has_table_privilege(r.oid, c.oid, 'INSERT')
                 AND has_table_privilege(r.oid, c.oid, 'UPDATE')
                 AND has_table_privilege(r.oid, c.oid, 'DELETE')))))
   AND NOT EXISTS (
       SELECT 1
       FROM (VALUES ('r', 'SELECT', false), ('r', 'INSERT', true), ('r', 'UPDATE', true),
                    ('r', 'DELETE', true), ('S', 'USAGE', false), ('S', 'SELECT', false))
            AS want (objtype, privilege, dml)
       WHERE (CAST(:dml AS boolean) OR NOT want.dml)
         AND NOT EXISTS (
             SELECT 1 FROM pg_default_acl d, aclexplode(d.defaclacl) a
             WHERE d.defaclnamespace = n.oid
               AND d.defaclrole = (SELECT oid FROM pg_roles WHERE rolname = current_user)
               AND d.defaclobjtype = CAST(want.objtype AS "char")
               AND a.grantee = r.oid AND a.privilege_type = want.privilege))
FROM (SELECT (SELECT oid FROM pg_roles WHERE rolname = :role) AS oid) AS r,
     (SELECT (SELECT oid FROM pg_namespace WHERE nspname = :schema) AS oid) AS n
"""

_engine: AsyncEngine | None = None


def get_engine() -> AsyncEngine:
    """The owner-credential engine for metadata reads and schema DDL.

    Module-level because `backend_for` is called from routers with no app
    state. Configured like the control-plane engine, Entra auth included.
    """
    global _engine
    if _engine is None:
        url = settings.ducklake_database_url
        _engine = create_async_engine(url, **engine_kwargs(url))
        if settings.db_auth_mode == "entra":
            attach_entra_auth(_engine)
    return _engine


async def ping() -> None:
    """Readiness check for the catalog database, which has its own pool and role."""
    async with get_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))


# A catalog's DuckLake format ("version" in its ducklake_metadata table), once
# known. It never changes under DuckHaven, which never asks the extension to
# migrate a catalog, so a known format is cached for the life of the process.
_formats: dict[Any, str] = {}


async def catalog_format(catalog: Catalog) -> str | None:
    """The format a DuckLake catalog's metadata is in, or None if it has none yet.

    The ``ducklake_*`` tables are created by the extension on the first ATTACH. None
    therefore means "not created yet" — and, conservatively, "could not be read": an
    attach then asks for ``DUCKLAKE_CREATE_FORMAT``, which changes no catalog that
    exists and fails on one in a newer format.
    """
    if (known := _formats.get(catalog.id)) is not None:
        return known
    schema = catalog.metadata_schema
    if not schema:
        return None
    try:
        async with get_engine().connect() as conn:
            row = (
                await conn.execute(
                    text(
                        f"SELECT value FROM {_quote(schema)}.ducklake_metadata "
                        "WHERE key = 'version'"
                    )
                )
            ).first()
    except Exception as exc:  # noqa: BLE001 - an unknown format is handled conservatively
        if not _is_missing_relation(exc):
            logger.warning("Could not read DuckLake catalog %s format: %s", catalog.slug, exc)
        return None
    if row is None:
        return None
    _formats[catalog.id] = row[0]
    return row[0]


async def catalog_formats(catalogs: list[Catalog]) -> dict[str, str | None]:
    """``catalog_format`` for each DuckLake catalog among ``catalogs``, by slug."""
    from api.models.catalog import KIND_DUCKLAKE

    return {c.slug: await catalog_format(c) for c in catalogs if c.kind == KIND_DUCKLAKE}


async def dispose_engine() -> None:
    """Close the pool. Called from the app lifespan and by tests."""
    global _engine
    if _engine is not None:
        await _engine.dispose()
        _engine = None


def ducklake_identifiers(slug: str) -> tuple[str, str]:
    """The Postgres schema and login role for a catalog.

    Injection-safe: `validate_catalog_slug` constrains the slug to
    ``^[a-z][a-z0-9_]*$``.
    """
    schema, role = f"cat_{slug}", f"dl_{slug}"
    too_long = max(schema, role, key=len)
    if len(too_long) > 63:  # Postgres truncates longer identifiers.
        raise CatalogBackendError(
            f"Catalog name {slug!r} is too long: its metadata schema and role would "
            "exceed Postgres's 63-character identifier limit."
        )
    return schema, role


def metadata_schema_for(slug: str) -> str:
    """The Postgres schema a catalog's ducklake_* tables live in."""
    return ducklake_identifiers(slug)[0]


def agent_role_for(slug: str) -> str:
    """The PostgreSQL login this catalog's agents authenticate with."""
    return ducklake_identifiers(slug)[1]


def ducklake_role_password(catalog: Catalog) -> str:
    """This catalog's PostgreSQL password, from its own credential row.

    Deliberately no fallback to a deployment-wide password: that would silently
    void per-catalog isolation for older catalogs.
    """
    # During creation the row cannot exist yet, so the password rides on the object.
    if pending := getattr(catalog, "pending_ducklake_password", None):
        return pending
    credential = catalog.ducklake_credential
    if credential is None or not credential.token:
        raise CatalogBackendUnavailable(
            f"DuckLake catalog {catalog.slug!r} has no metadata credential. Run "
            "POST /api/admin/catalogs/ducklake/reconcile-roles to create one."
        )
    return credential.token


def new_role_password() -> str:
    """A fresh password for a catalog's PostgreSQL role."""
    return secrets.token_urlsafe(32)


class DuckLakeCatalogBackend:
    """Catalog metadata served by a DuckLake catalog in Postgres."""

    kind = "ducklake"

    def capabilities(self) -> CatalogCapabilities:
        return DUCKLAKE_CAPABILITIES

    # --- Lifecycle ----------------------------------------------------------

    async def ensure(
        self, catalog: Catalog, *, grant_dml: bool = True, reset_password: bool = False
    ) -> None:
        """Create the metadata schema, role and grants for this catalog.

        Idempotent, called on browse. The ``ducklake_*`` tables are left to the
        extension's first ATTACH so they track its spec version.

        It writes nothing when everything is already in place: PostgreSQL fails
        concurrent GRANTs on the same object with "tuple concurrently updated",
        even GRANTs that change nothing. A heal holds an advisory lock for the
        same reason.

        ``grant_dml=False`` leaves write access alone, so a browse during a
        storage migration does not re-grant the writes the freeze revoked.

        The role's password is set when the role is created. ``reset_password``
        re-applies the stored one, which is how provisioning, rotation and
        reconciliation make it take effect.
        """
        if not settings.ducklake_enabled:
            raise CatalogBackendUnavailable(
                "DuckLake support is disabled. Set DUCKLAKE_ENABLED=true to enable it."
            )
        schema = catalog.metadata_schema
        if not schema:
            raise CatalogBackendError("DuckLake catalog has no metadata schema recorded")

        agent_role = agent_role_for(catalog.slug)
        password = ducklake_role_password(catalog)
        try:
            async with get_engine().begin() as conn:
                if not reset_password and await conn.scalar(
                    text(_ACCESS_IN_PLACE_SQL).bindparams(
                        database=settings.ducklake_agent_database,
                        dml=grant_dml,
                        role=agent_role,
                        schema=schema,
                    )
                ):
                    return
                await conn.execute(
                    text("SELECT pg_advisory_xact_lock(:key)").bindparams(key=_GRANTS_LOCK_KEY)
                )
                # One login per catalog, so a bypassed statement gate still
                # cannot reach another catalog.
                exists = await conn.scalar(
                    text("SELECT 1 FROM pg_roles WHERE rolname = :role").bindparams(role=agent_role)
                )
                if not exists or reset_password:
                    # CREATE/ALTER ROLE take no bind parameters, so the password
                    # goes through a transaction-local setting and is quoted
                    # server-side with format(%L).
                    await conn.execute(
                        text("SELECT set_config('duckhaven.role_password', :pw, true)").bindparams(
                            pw=password
                        )
                    )
                    verb = "CREATE" if not exists else "ALTER"
                    await conn.execute(
                        text(
                            f"DO $do$ BEGIN EXECUTE format("
                            f"'{verb} ROLE %I {'LOGIN ' if not exists else 'WITH '}PASSWORD %L', "
                            f"'{agent_role}', current_setting('duckhaven.role_password')); END $do$"
                        )
                    )
                # TEMPORARY: the extension's `set_option` uses a temp table, and
                # PUBLIC's implicit grant was revoked on this database.
                await conn.execute(
                    text(
                        f"GRANT CONNECT, TEMPORARY ON DATABASE "
                        f"{_quote(settings.ducklake_agent_database)} TO {_quote(agent_role)}"
                    )
                )
                await conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {_quote(schema)}"))
                # CREATE lets the extension build its tables on first attach.
                await conn.execute(
                    text(f"GRANT USAGE, CREATE ON SCHEMA {_quote(schema)} TO {_quote(agent_role)}")
                )
                write = ", INSERT, UPDATE, DELETE" if grant_dml else ""
                await conn.execute(
                    text(
                        f"GRANT SELECT{write} ON ALL TABLES IN SCHEMA "
                        f"{_quote(schema)} TO {_quote(agent_role)}"
                    )
                )
                # Covers tables the extension creates later.
                await conn.execute(
                    text(
                        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {_quote(schema)} "
                        f"GRANT SELECT{write} ON TABLES TO {_quote(agent_role)}"
                    )
                )
                await conn.execute(
                    text(
                        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {_quote(schema)} "
                        f"GRANT USAGE, SELECT ON SEQUENCES TO {_quote(agent_role)}"
                    )
                )
        except CatalogBackendError:
            raise
        except Exception as exc:  # noqa: BLE001 - any driver failure is upstream
            raise CatalogBackendUnavailable(f"Could not reach the DuckLake catalog: {exc}") from exc

    async def provision(self, catalog: Catalog) -> None:
        # A role left behind by a dropped catalog of the same name keeps its old
        # password unless this one is applied.
        await self.ensure(catalog, reset_password=True)

    async def deprovision(self, catalog: Catalog) -> None:
        """Drop the catalog: purge its data files, then its metadata schema.

        Data is deleted by prefix rather than ``ducklake_cleanup_*`` because the
        catalog is already detached. Data goes first so a failure is retryable.
        """
        if catalog.storage_backend is not None:
            await self._purge_data(catalog)

        schema = catalog.metadata_schema
        if not schema:
            return
        try:
            async with get_engine().begin() as conn:
                await conn.execute(text(f"DROP SCHEMA IF EXISTS {_quote(schema)} CASCADE"))
        except Exception as exc:  # noqa: BLE001
            raise CatalogBackendUnavailable(
                f"Could not drop the DuckLake metadata schema: {exc}"
            ) from exc
        await self._drop_role(catalog)

    async def _drop_role(self, catalog: Catalog) -> None:
        """Drop the catalog's login role, after its schema is gone.

        Best-effort, like ``_purge_data``: a leftover role must not make the
        catalog undroppable.
        """
        role = agent_role_for(catalog.slug)
        try:
            async with get_engine().begin() as conn:
                exists = await conn.scalar(
                    text("SELECT 1 FROM pg_roles WHERE rolname = :role").bindparams(role=role)
                )
                if not exists:
                    return
                await conn.execute(text(f"REASSIGN OWNED BY {_quote(role)} TO CURRENT_USER"))
                await conn.execute(text(f"DROP OWNED BY {_quote(role)}"))
                await conn.execute(text(f"DROP ROLE IF EXISTS {_quote(role)}"))
        except Exception as exc:  # noqa: BLE001 - never block the drop
            logger.warning(
                "Could not drop the PostgreSQL role for DuckLake catalog %s; it remains "
                "with no schema to reach and needs manual cleanup: %s",
                catalog.slug,
                exc,
            )

    async def _purge_data(self, catalog: Catalog) -> None:
        """Delete everything under the catalog's data path. Best-effort; logs on failure."""
        from api.services.session_credentials import build_storage_block, ducklake_data_path

        try:
            data_path = ducklake_data_path(catalog)
            block = await asyncio.to_thread(build_storage_block, catalog.storage_backend, data_path)
            purge = _purge_azure_prefix if block.get("type") == "azure" else _purge_s3_prefix
            await asyncio.to_thread(purge, block, data_path)
        except Exception as exc:  # noqa: BLE001 - never block the drop
            logger.warning(
                "Could not purge data for DuckLake catalog %s; objects may be orphaned "
                "under its prefix and need manual cleanup: %s",
                catalog.slug,
                exc,
            )

    # --- Metadata reads -----------------------------------------------------

    async def _rows(
        self, catalog: Catalog, sql: str, params: dict[str, Any], *, operation: str = "read"
    ) -> list[Any]:
        """Run one read against this catalog's metadata schema.

        Missing tables mean the catalog was never attached, so reads return
        empty. ``operation`` is the metric label; kept caller-supplied so the
        label set stays bounded.
        """
        schema = catalog.metadata_schema
        if not schema:
            raise CatalogBackendError("DuckLake catalog has no metadata schema recorded")
        started = time.perf_counter()
        try:
            async with get_engine().connect() as conn:
                result = await conn.execute(text(sql.format(schema=_quote(schema))), params)
                rows = list(result.all())
            record_ducklake_query(operation, "ok", time.perf_counter() - started)
            return rows
        except Exception as exc:  # noqa: BLE001
            status = "empty" if _is_missing_relation(exc) else "error"
            record_ducklake_query(operation, status, time.perf_counter() - started)
            if _is_missing_relation(exc):
                logger.info(
                    "DuckLake catalog %s has no metadata tables yet (never attached)",
                    catalog.slug,
                )
                return []
            raise CatalogBackendUnavailable(f"Could not read DuckLake metadata: {exc}") from exc

    async def list_schemas(self, catalog: Catalog) -> list[CatalogSchemaInfo]:
        rows = await self._rows(
            catalog,
            "SELECT schema_name FROM {schema}.ducklake_schema "
            "WHERE end_snapshot IS NULL ORDER BY schema_name",
            {},
            operation="list_schemas",
        )
        return [CatalogSchemaInfo(name=r[0], catalog_name=catalog.slug) for r in rows]

    async def list_tables(self, catalog: Catalog, schema: str) -> list[CatalogTableInfo]:
        rows = await self._rows(
            catalog,
            "SELECT t.table_name, t.table_uuid, s.record_count, s.file_size_bytes "
            "FROM {schema}.ducklake_table t "
            "JOIN {schema}.ducklake_schema sc ON sc.schema_id = t.schema_id "
            "LEFT JOIN {schema}.ducklake_table_stats s ON s.table_id = t.table_id "
            "WHERE t.end_snapshot IS NULL AND sc.end_snapshot IS NULL "
            "AND sc.schema_name = :schema ORDER BY t.table_name",
            {"schema": schema},
            operation="list_tables",
        )
        return [
            _table_info(
                catalog,
                schema,
                name=r[0],
                table_uuid=r[1],
                record_count=r[2],
                size_bytes=r[3],
            )
            for r in rows
        ]

    async def list_views(self, catalog: Catalog, schema: str) -> list[CatalogTableInfo]:
        rows = await self._rows(
            catalog,
            "SELECT v.view_name, v.view_uuid "
            "FROM {schema}.ducklake_view v "
            "JOIN {schema}.ducklake_schema sc ON sc.schema_id = v.schema_id "
            "WHERE v.end_snapshot IS NULL AND sc.end_snapshot IS NULL "
            "AND sc.schema_name = :schema ORDER BY v.view_name",
            {"schema": schema},
            operation="list_views",
        )
        return [_view_info(catalog, schema, name=r[0], view_uuid=r[1]) for r in rows]

    async def get_view(self, catalog: Catalog, schema: str, name: str) -> CatalogTableInfo:
        rows = await self._rows(
            catalog,
            f"SELECT v.view_uuid, v.sql, {_comment_sql('v.view_id')}, "
            f"{_created_sql('view', 'v')}, {_time_sql('v.begin_snapshot')} "
            "FROM {schema}.ducklake_view v "
            "JOIN {schema}.ducklake_schema sc ON sc.schema_id = v.schema_id "
            "WHERE v.end_snapshot IS NULL AND sc.end_snapshot IS NULL "
            "AND sc.schema_name = :schema AND v.view_name = :name",
            {"schema": schema, "name": name},
            operation="get_view",
        )
        if not rows:
            raise CatalogBackendNotFound(f"View {schema}.{name} does not exist")
        view_uuid, sql, comment, created, altered = rows[0]
        return _view_info(
            catalog,
            schema,
            name=name,
            view_uuid=view_uuid,
            sql=sql,
            comment=comment,
            created=created,
            altered=altered,
        )

    async def get_table(self, catalog: Catalog, schema: str, name: str) -> CatalogTableInfo:
        rows = await self._rows(
            catalog,
            "SELECT t.table_id, t.table_uuid, st.record_count, st.file_size_bytes, "
            f"{_comment_sql('t.table_id')}, {_created_sql('table', 't')} "
            "FROM {schema}.ducklake_table t "
            "JOIN {schema}.ducklake_schema sc ON sc.schema_id = t.schema_id "
            "LEFT JOIN {schema}.ducklake_table_stats st ON st.table_id = t.table_id "
            "WHERE t.end_snapshot IS NULL AND sc.end_snapshot IS NULL "
            "AND sc.schema_name = :schema AND t.table_name = :name",
            {"schema": schema, "name": name},
            operation="get_table",
        )
        if not rows:
            raise CatalogBackendNotFound(f"Table {schema}.{name} does not exist")
        table_id, table_uuid, record_count, size_bytes, comment, created = rows[0]

        column_rows = await self._rows(
            catalog,
            "SELECT col.column_name, col.column_type, col.nulls_allowed, col.column_order, "
            "ct.value FROM {schema}.ducklake_column col "
            + _COLUMN_COMMENT_JOIN
            + "WHERE col.table_id = :table_id AND col.end_snapshot IS NULL "
            "AND col.parent_column IS NULL ORDER BY col.column_order",
            {"table_id": table_id},
            operation="get_table_columns",
        )
        columns = [
            CatalogColumnInfo(
                name=c[0],
                type_text=str(c[1]),
                type_name=_DUCKLAKE_TYPE_DISPLAY.get(str(c[1]).lower(), str(c[1]).upper()),
                position=int(c[3] or idx),
                nullable=bool(c[2]),
                description=c[4],
            )
            for idx, c in enumerate(column_rows)
        ]
        return _table_info(
            catalog,
            schema,
            name=name,
            table_uuid=table_uuid,
            record_count=record_count,
            size_bytes=size_bytes,
            columns=columns,
            comment=comment,
            created=created,
        )

    async def list_snapshots(self, catalog: Catalog, schema: str, name: str) -> list[SnapshotInfo]:
        """The catalog snapshots in which this table changed.

        DuckLake snapshots are catalog-wide, so this unions ``ducklake_table``,
        ``ducklake_data_file``, ``ducklake_delete_file`` and, for changes that
        leave no such row, ``ducklake_snapshot_changes``: inlined writes
        (``inlined_<verb>:<table_id>``) and schema changes
        (``altered_table:<table_id>``). An ``ALTER`` or a ``COMMENT`` touches no
        file and no table row, so its token is the only trace of some of them.
        Tokens are matched one at a time, since ``LIKE '%:1%'`` would also match
        table 13.

        ``is_current`` marks the catalog's current snapshot, and only when it
        touched this table; a table last changed earlier has no current row.
        """
        rows = await self._rows(
            catalog,
            "WITH tbl AS ("
            "  SELECT t.table_id, t.begin_snapshot, t.end_snapshot "
            "  FROM {schema}.ducklake_table t "
            "  JOIN {schema}.ducklake_schema sc ON sc.schema_id = t.schema_id "
            "  WHERE sc.schema_name = :schema AND t.table_name = :name"
            "), touched AS ("
            "  SELECT begin_snapshot AS sid FROM tbl "
            "  UNION SELECT end_snapshot FROM tbl "
            "  UNION SELECT f.begin_snapshot FROM {schema}.ducklake_data_file f "
            "    JOIN tbl ON tbl.table_id = f.table_id "
            "  UNION SELECT f.end_snapshot FROM {schema}.ducklake_data_file f "
            "    JOIN tbl ON tbl.table_id = f.table_id "
            "  UNION SELECT d.begin_snapshot FROM {schema}.ducklake_delete_file d "
            "    JOIN tbl ON tbl.table_id = d.table_id "
            "  UNION SELECT d.end_snapshot FROM {schema}.ducklake_delete_file d "
            "    JOIN tbl ON tbl.table_id = d.table_id"
            "  UNION SELECT c.snapshot_id FROM {schema}.ducklake_snapshot_changes c, tbl "
            "    WHERE EXISTS ("
            "      SELECT 1 FROM unnest(string_to_array(c.changes_made, ',')) AS tok "
            "      WHERE (tok LIKE 'inlined@_%' ESCAPE '@' "
            "          OR tok LIKE 'altered@_table:%' ESCAPE '@') "
            "        AND split_part(tok, ':', 2) = tbl.table_id::text)"
            ") "
            "SELECT s.snapshot_id, s.snapshot_time, s.schema_version, "
            "  (SELECT max(snapshot_id) FROM {schema}.ducklake_snapshot) AS current_snapshot "
            "FROM {schema}.ducklake_snapshot s "
            "JOIN touched ON touched.sid = s.snapshot_id "
            "ORDER BY s.snapshot_id DESC",
            {"schema": schema, "name": name},
            operation="list_snapshots",
        )
        if not rows:
            return []
        return [
            SnapshotInfo(
                snapshot_id=int(r[0]),
                timestamp_ms=_epoch_ms(r[1]),
                schema_id=int(r[2]) if r[2] is not None else None,
                is_current=r[0] == r[3],
                granularity="catalog",
            )
            for r in rows
        ]

    async def table_versions(
        self, catalog: Catalog, tables: list[tuple[str, str]]
    ) -> dict[tuple[str, str], TableVersion]:
        """The newest catalog snapshot in which each table changed.

        DuckLake snapshots are catalog-wide and their ids only grow, so the last
        snapshot that touched a table identifies what a reader of it sees. A
        change is any `ducklake_snapshot_changes` token naming the table's id
        (`inserted_into_table:3`, `altered_table:3`, `inline_flush:3`, …), its
        creation, or a column added, renamed or dropped. Unlike `list_snapshots`
        this matches every verb, not only the inlined ones: an `ALTER` changes no
        file and no table row, and leaves nothing but its token and the column
        rows behind.
        """
        if not tables:
            return {}
        rows = await self._rows(
            catalog,
            "WITH refs AS ("
            "  SELECT * FROM unnest(CAST(:schemas AS text[]), CAST(:names AS text[])) "
            "  AS r(schema_name, table_name)"
            "), tbl AS ("
            "  SELECT r.schema_name, r.table_name, t.table_id, t.begin_snapshot "
            "  FROM refs r "
            "  JOIN {schema}.ducklake_schema sc "
            "    ON sc.schema_name = r.schema_name AND sc.end_snapshot IS NULL "
            "  JOIN {schema}.ducklake_table t "
            "    ON t.schema_id = sc.schema_id AND t.table_name = r.table_name "
            "    AND t.end_snapshot IS NULL"
            ") "
            "SELECT tbl.schema_name, tbl.table_name, tbl.table_id, GREATEST("
            "  tbl.begin_snapshot,"
            "  COALESCE((SELECT max(c.snapshot_id) "
            "    FROM {schema}.ducklake_snapshot_changes c "
            "    WHERE EXISTS (SELECT 1 FROM unnest(string_to_array(c.changes_made, ',')) "
            "      AS tok WHERE split_part(tok, ':', 2) = tbl.table_id::text)), 0),"
            "  COALESCE((SELECT max(GREATEST(col.begin_snapshot, "
            "    COALESCE(col.end_snapshot, 0))) "
            "    FROM {schema}.ducklake_column col WHERE col.table_id = tbl.table_id), 0)"
            ") FROM tbl",
            {"schemas": [t[0] for t in tables], "names": [t[1] for t in tables]},
            operation="table_versions",
        )
        versions: dict[tuple[str, str], TableVersion] = {}
        for schema, name, table_id, last_change in rows:
            identity = f"{table_id}:{last_change}"
            versions[(schema, name)] = TableVersion(content_id=identity, version_token=identity)
        return versions

    async def data_equivalent(
        self, catalog: Catalog, schema: str, name: str, old: TableVersion, new: TableVersion
    ) -> bool:
        """Every commit that touched the table since ``old`` only rewrote files.

        Fails closed: a different table id, a column change, or a commit that
        touched the table without leaving a recognised token all count as a
        change.
        """
        old_table, old_snapshot = (int(p) for p in old.content_id.split(":"))
        new_table, new_snapshot = (int(p) for p in new.content_id.split(":"))
        if old_table != new_table or new_snapshot <= old_snapshot:
            return False
        rows = await self._rows(
            catalog,
            "SELECT c.snapshot_id, split_part(tok, ':', 1) "
            "FROM {schema}.ducklake_snapshot_changes c, "
            "  unnest(string_to_array(c.changes_made, ',')) AS tok "
            "WHERE c.snapshot_id > :old AND c.snapshot_id <= :new "
            "AND split_part(tok, ':', 2) = :table_id "
            "UNION ALL "
            "SELECT col.begin_snapshot, 'column' FROM {schema}.ducklake_column col "
            "WHERE col.table_id = :table_id_int "
            "AND (col.begin_snapshot > :old AND col.begin_snapshot <= :new "
            "  OR col.end_snapshot > :old AND col.end_snapshot <= :new)",
            {
                "old": old_snapshot,
                "new": new_snapshot,
                "table_id": str(new_table),
                "table_id_int": new_table,
            },
            operation="data_equivalent",
        )
        if not rows:
            return False
        # The newest change must be accounted for, or something we do not see a
        # token for moved the version.
        if max(int(r[0]) for r in rows) != new_snapshot:
            return False
        return all(verb in _DATA_EQUIVALENT_VERBS for _, verb in rows)

    async def routines_version(self, catalog: Catalog) -> str | None:
        """The newest snapshot that created, replaced or dropped a macro.

        A DuckLake catalog stores macros, and one named like a built-in (a macro
        `upper`) wins over it for every query run with the catalog current. A
        catalog from before macro support has no `ducklake_macro` table, which
        reads as no macros.
        """
        rows = await self._rows(
            catalog,
            "SELECT coalesce(max(GREATEST(begin_snapshot, coalesce(end_snapshot, 0))), 0) "
            "FROM {schema}.ducklake_macro",
            {},
            operation="routines_version",
        )
        return f"macros:{rows[0][0] if rows else 0}"

    async def describe_catalog(self, catalog: Catalog) -> CatalogDescription:
        """Five reads, whatever the catalog's size: its schemas, its tables, all
        their columns, a nested column's children among them, its views with their
        SQL and its macros; a sixth for the macros' parameters when it has any."""
        schemas = await self.list_schemas(catalog)
        table_rows = await self._rows(
            catalog,
            "SELECT sc.schema_name, t.table_id, t.table_name, t.table_uuid, "
            "st.record_count, st.file_size_bytes, "
            f"{_comment_sql('t.table_id')}, {_created_sql('table', 't')} "
            "FROM {schema}.ducklake_table t "
            "JOIN {schema}.ducklake_schema sc ON sc.schema_id = t.schema_id "
            "LEFT JOIN {schema}.ducklake_table_stats st ON st.table_id = t.table_id "
            "WHERE t.end_snapshot IS NULL AND sc.end_snapshot IS NULL "
            "ORDER BY sc.schema_name, t.table_name",
            {},
            operation="describe_catalog",
        )
        column_rows = await self._rows(
            catalog,
            "SELECT col.table_id, col.column_id, col.parent_column, col.column_name, "
            "col.column_type, col.nulls_allowed, ct.value "
            "FROM {schema}.ducklake_column col "
            + _COLUMN_COMMENT_JOIN
            + "WHERE col.end_snapshot IS NULL ORDER BY col.table_id, col.column_order",
            {},
            operation="describe_catalog_columns",
        )
        columns = _columns_by_table(column_rows)
        view_rows = await self._rows(
            catalog,
            "SELECT sc.schema_name, v.view_name, v.view_uuid, v.sql, "
            f"{_comment_sql('v.view_id')}, {_created_sql('view', 'v')}, "
            f"{_time_sql('v.begin_snapshot')} "
            "FROM {schema}.ducklake_view v "
            "JOIN {schema}.ducklake_schema sc ON sc.schema_id = v.schema_id "
            "WHERE v.end_snapshot IS NULL AND sc.end_snapshot IS NULL "
            "ORDER BY sc.schema_name, v.view_name",
            {},
            operation="describe_catalog_views",
        )
        return CatalogDescription(
            views=[
                _view_info(
                    catalog,
                    schema_name,
                    name=name,
                    view_uuid=view_uuid,
                    sql=sql,
                    comment=comment,
                    created=created,
                    altered=altered,
                )
                for schema_name, name, view_uuid, sql, comment, created, altered in view_rows
            ],
            routines=await self._routines(catalog),
            schemas=schemas,
            tables=[
                _table_info(
                    catalog,
                    schema_name,
                    name=name,
                    table_uuid=table_uuid,
                    record_count=record_count,
                    size_bytes=size_bytes,
                    columns=columns.get(table_id, []),
                    comment=comment,
                    created=created,
                )
                for (
                    schema_name,
                    table_id,
                    name,
                    table_uuid,
                    record_count,
                    size_bytes,
                    comment,
                    created,
                ) in table_rows
            ],
        )

    async def _routines(self, catalog: Catalog) -> list[CatalogRoutineInfo]:
        """Each live macro overload. A catalog from before macro support has no
        macro tables, which reads as none."""
        overloads = await self._rows(
            catalog,
            "SELECT sc.schema_name, m.macro_id, m.macro_name, i.impl_id, i.type, i.sql "
            "FROM {schema}.ducklake_macro m "
            "JOIN {schema}.ducklake_schema sc ON sc.schema_id = m.schema_id "
            "JOIN {schema}.ducklake_macro_impl i ON i.macro_id = m.macro_id "
            "WHERE m.end_snapshot IS NULL AND sc.end_snapshot IS NULL "
            "ORDER BY sc.schema_name, m.macro_name, i.impl_id",
            {},
            operation="describe_catalog_macros",
        )
        if not overloads:
            return []
        parameters: dict[tuple[int, int], list[str]] = {}
        for macro_id, impl_id, name, type_ in await self._rows(
            catalog,
            "SELECT macro_id, impl_id, parameter_name, parameter_type "
            "FROM {schema}.ducklake_macro_parameters ORDER BY macro_id, impl_id, column_id",
            {},
            operation="describe_catalog_macro_parameters",
        ):
            # An untyped parameter's type is stored as "unknown".
            typed = "" if type_ == "unknown" else f" {ducklake_type(type_)}"
            parameters.setdefault((macro_id, impl_id), []).append(f"{name}{typed}")
        return [
            CatalogRoutineInfo(
                schema_name=schema_name,
                name=name,
                overload=impl_id,
                routine_type="table_macro" if kind == "table" else "macro",
                parameters=parameters.get((macro_id, impl_id), []),
                definition=definition,
            )
            for schema_name, macro_id, name, impl_id, kind, definition in overloads
        ]

    # --- Metadata writes (dispatched to an agent) ---------------------------
    # origin="metadata" keeps these out of the user's query history.

    async def _run_ddl(self, catalog: Catalog, sql: str, ctx: WriteContext, *, what: str) -> None:
        from api.services import query as query_service

        agent = await query_service.pick_agent_for(ctx.db, ctx.workspace, principal_id=ctx.user.id)
        if agent is None:
            raise await query_service.no_agent_error(
                ctx.db,
                ctx.workspace,
                principal_id=ctx.user.id,
                fallback=(
                    f"No compute is running to {what}. A DuckLake catalog's DDL runs on "
                    "an agent, because only the DuckLake extension can commit it."
                ),
            )
        try:
            query = await query_service.run_sync_query(
                ctx.db,
                workspace=ctx.workspace,
                agent=agent,
                user_id=ctx.user.id,
                sql=sql,
                origin="metadata",
                active_catalog=catalog.slug,
                timeout_s=60.0,
            )
        except SQLNotAllowed as exc:
            raise CatalogBackendBadRequest(f"Could not {what}: {exc}") from exc
        if query.status != "done":
            detail = query.error or f"statement {query.status}"
            if "already exists" in detail.lower():
                raise CatalogBackendConflict(detail)
            if "does not exist" in detail.lower() or "not found" in detail.lower():
                raise CatalogBackendNotFound(detail)
            raise CatalogBackendUnavailable(f"Could not {what}: {detail}")

    async def create_schema(
        self, catalog: Catalog, name: str, ctx: WriteContext
    ) -> CatalogSchemaInfo:
        await self._run_ddl(
            catalog,
            f"CREATE SCHEMA {_quote(catalog.slug)}.{_quote(name)}",
            ctx,
            what=f"create schema {name!r}",
        )
        return CatalogSchemaInfo(name=name, catalog_name=catalog.slug)

    async def delete_schema(
        self, catalog: Catalog, name: str, ctx: WriteContext, *, cascade: bool = False
    ) -> None:
        """Drop the schema; ``cascade`` saves one agent round-trip per table."""
        suffix = " CASCADE" if cascade else ""
        await self._run_ddl(
            catalog,
            f"DROP SCHEMA {_quote(catalog.slug)}.{_quote(name)}{suffix}",
            ctx,
            what=f"drop schema {name!r}",
        )

    async def create_table(
        self,
        catalog: Catalog,
        schema: str,
        name: str,
        columns: list[ColumnSpec],
        ctx: WriteContext,
    ) -> CatalogTableInfo:
        defs = ", ".join(
            f"{_quote(c.name)} {_TYPE_TO_DUCKDB[c.type]}" + ("" if c.nullable else " NOT NULL")
            for c in columns
        )
        await self._run_ddl(
            catalog,
            f"CREATE TABLE {_quote(catalog.slug)}.{_quote(schema)}.{_quote(name)} ({defs})",
            ctx,
            what=f"create table {schema}.{name}",
        )
        # Read back for the catalog-assigned table_uuid.
        return await self.get_table(catalog, schema, name)

    async def delete_view(
        self, catalog: Catalog, schema: str, name: str, ctx: WriteContext
    ) -> None:
        await self._run_ddl(
            catalog,
            f"DROP VIEW {_quote(catalog.slug)}.{_quote(schema)}.{_quote(name)}",
            ctx,
            what=f"drop view {schema}.{name}",
        )

    async def delete_table(
        self, catalog: Catalog, schema: str, name: str, ctx: WriteContext
    ) -> None:
        """Drop the table. Its Parquet stays for time travel until snapshots
        expire and ``ducklake_cleanup_old_files`` runs.
        """
        await self._run_ddl(
            catalog,
            f"DROP TABLE {_quote(catalog.slug)}.{_quote(schema)}.{_quote(name)}",
            ctx,
            what=f"drop table {schema}.{name}",
        )


def _comment_sql(object_id: str) -> str:
    """The `COMMENT ON` of the table or view with that id, or null."""
    return (
        "(SELECT c.value FROM {schema}.ducklake_tag c WHERE c.object_id = "
        f"{object_id} AND c.key = 'comment' AND c.end_snapshot IS NULL)"
    )


def _comment_properties(comment: str | None) -> dict[str, str]:
    """A comment as an Iceberg table carries it too, in its `comment` property."""
    return {} if comment is None else {"comment": comment}


def _time_sql(snapshot_id: str) -> str:
    """When the snapshot with that id was committed."""
    return (
        "(SELECT n.snapshot_time FROM {schema}.ducklake_snapshot n "
        f"WHERE n.snapshot_id = {snapshot_id})"
    )


def _created_sql(kind: str, alias: str) -> str:
    """When a table or view was made. Each rename starts a new row under the same
    id, so it is the first of them."""
    first = (
        f"(SELECT min(f.begin_snapshot) FROM {{schema}}.ducklake_{kind} f "
        f"WHERE f.{kind}_id = {alias}.{kind}_id)"
    )
    return _time_sql(first)


# A column's `COMMENT ON`, beside its `ducklake_column` row aliased `col`.
_COLUMN_COMMENT_JOIN = (
    "LEFT JOIN {schema}.ducklake_column_tag ct ON ct.table_id = col.table_id "
    "AND ct.column_id = col.column_id AND ct.key = 'comment' AND ct.end_snapshot IS NULL "
)


def _columns_by_table(rows: list[Any]) -> dict[Any, list[CatalogColumnInfo]]:
    """Each table's top-level columns, from ``ducklake_column`` rows in column
    order, with a nested column's type built from its children's."""
    children: dict[Any, list[Any]] = {}
    top: dict[Any, list[Any]] = {}
    for row in rows:
        table_id, parent = row[0], row[2]
        if parent is None:
            top.setdefault(table_id, []).append(row)
        else:
            children.setdefault(parent, []).append(row)

    def duckdb_type(row: Any) -> str:
        nested = [(child[3], duckdb_type(child)) for child in children.get(row[1], [])]
        return ducklake_type(str(row[4]), nested)

    return {
        table_id: [
            CatalogColumnInfo(
                name=row[3],
                type_text=str(row[4]),
                type_name=_DUCKLAKE_TYPE_DISPLAY.get(str(row[4]).lower(), str(row[4]).upper()),
                position=position,
                nullable=bool(row[5]),
                duckdb_type=duckdb_type(row),
                description=row[6],
            )
            for position, row in enumerate(table_rows)
        ]
        for table_id, table_rows in top.items()
    }


def _table_info(
    catalog: Catalog,
    schema: str,
    *,
    name: str,
    table_uuid: Any,
    record_count: Any,
    size_bytes: Any = None,
    columns: list[CatalogColumnInfo] | None = None,
    comment: str | None = None,
    created: datetime | None = None,
) -> CatalogTableInfo:
    return CatalogTableInfo(
        name=name,
        catalog_name=catalog.slug,
        schema_name=schema,
        table_id=str(table_uuid) if table_uuid is not None else None,
        table_type="MANAGED",
        data_source_format="DUCKLAKE",
        storage_location=None,
        size_bytes=int(size_bytes) if size_bytes is not None else None,
        columns=columns or [],
        properties=_comment_properties(comment),
        format_version=None,
        current_snapshot_summary=(
            # Approximate per the spec, like Iceberg's estimate.
            {"total-records": str(int(record_count))} if record_count is not None else None
        ),
        comment=comment,
        created=created,
    )


def _view_info(
    catalog: Catalog,
    schema: str,
    *,
    name: str,
    view_uuid: Any,
    sql: str | None = None,
    comment: str | None = None,
    created: datetime | None = None,
    altered: datetime | None = None,
) -> CatalogTableInfo:
    return CatalogTableInfo(
        name=name,
        catalog_name=catalog.slug,
        schema_name=schema,
        table_id=str(view_uuid) if view_uuid is not None else None,
        table_type="VIEW",
        data_source_format="DUCKLAKE",
        properties=_comment_properties(comment),
        # DuckLake stores a reference to the view's own catalog as a placeholder.
        view_definition=None if sql is None else sql.replace("{DUCKLAKE_CATALOG}", catalog.slug),
        comment=comment,
        created=created,
        last_modified=altered,
    )


# 42P01 undefined_table, 3F000 invalid_schema_name.
_MISSING_RELATION_SQLSTATES = frozenset({"42P01", "3F000"})


def _epoch_ms(value: datetime) -> int:
    """Epoch milliseconds from a snapshot timestamp, assuming UTC when naive."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return int(value.timestamp() * 1000)


def _is_missing_relation(exc: Exception) -> bool:
    """True when the failure is "that table/schema does not exist", by SQLSTATE."""
    for candidate in (getattr(exc, "orig", None), exc):
        sqlstate = getattr(candidate, "sqlstate", None)
        if sqlstate in _MISSING_RELATION_SQLSTATES:
            return True
    return False


def _purge_s3_prefix(block: dict[str, Any], data_path: str) -> None:
    """Delete every object under an s3:// prefix, in batches of 1000."""
    import boto3
    from botocore.config import Config

    parsed = urlparse(data_path)
    bucket, prefix = parsed.netloc, parsed.path.lstrip("/")
    endpoint = str(block.get("endpoint") or "")
    if endpoint and "://" not in endpoint:
        endpoint = f"{'https' if block.get('use_ssl') else 'http'}://{endpoint}"
    client = boto3.client(
        "s3",
        endpoint_url=endpoint or None,
        region_name=str(block.get("region") or "") or None,
        aws_access_key_id=str(block.get("key_id") or "") or None,
        aws_secret_access_key=str(block.get("secret") or "") or None,
        aws_session_token=str(block.get("session_token") or "") or None,
        config=Config(
            s3={"addressing_style": "path" if block.get("url_style") == "path" else "auto"}
        ),
    )
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        keys = [{"Key": obj["Key"]} for obj in page.get("Contents", [])]
        if keys:
            client.delete_objects(Bucket=bucket, Delete={"Objects": keys})


def _purge_azure_prefix(block: dict[str, Any], data_path: str) -> None:
    """Delete every blob under an abfss:// prefix."""
    from azure.storage.blob import BlobServiceClient

    parsed = urlparse(data_path)
    container = parsed.username or parsed.netloc.split("@")[0]
    prefix = parsed.path.lstrip("/")
    service = BlobServiceClient.from_connection_string(str(block["connection_string"]))
    client = service.get_container_client(container)
    for blob in client.list_blobs(name_starts_with=prefix):
        client.delete_blob(blob.name)
