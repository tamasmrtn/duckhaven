"""Scoped catalog/schema/table access grants (issue #129).

A :class:`~api.models.catalog_grant.CatalogGrant` narrows a principal's access
below the catalog when the catalog's attachment is in ``access_mode="scoped"``
(:class:`~api.models.catalog.WorkspaceCatalog`). ``"open"`` attachments — the
default — fall back to the plain workspace role, so this module is a no-op for
teams that never opt in.

The tier vocabulary extends the workspace roles with a discovery-only level:
``metadata < reader < writer`` (``owner`` is a workspace role only, never
grantable here). Resolution is a hierarchy walk — a grant at a coarser node
(catalog, or a schema) covers every finer node beneath it, including tables
created *after* the grant ("future grants for free" — the conventional
inheriting model). Grants are additive: the effective tier at a node is the
highest covering grant, then **capped** at the principal's workspace role so a
grant can only narrow access, never promote a ``reader`` past ``writer``.

Object-reference extraction (:func:`extract_table_refs`) uses ``sqlglot`` as a
pure-Python parser — it never opens a DuckDB connection or executes SQL, so the
control plane's "never run user SQL" invariant (I1) is preserved.
"""

from __future__ import annotations

import functools
import inspect
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, and_, bindparam, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlglot import exp

from api.models.catalog import Catalog, WorkspaceCatalog
from api.models.catalog_grant import CatalogGrant
from api.models.workspace import WorkspaceMember
from api.services.audit.events import record_grant_denied
from api.services.delegation import principals_for
from api.services.sql_denylist import function_name, nested_writes
from api.services.sql_parse import parse_duckdb
from api.services.statement_policy import StatementNotAllowed, check_file_reads
from duckhaven_shared.system_catalog import SYSTEM_CATALOG_ALIAS

# Grantable tiers, low → high. `owner` is intentionally absent (workspace role).
TIER_SCALE: dict[str, int] = {"metadata": 0, "reader": 1, "writer": 2}
_TIER_BY_RANK: dict[int, str] = {v: k for k, v in TIER_SCALE.items()}

# A workspace role's ceiling on the tier scale. `owner` adds only membership
# management over `writer`, which is meaningless per-object, so it caps at
# `writer`. Unknown roles fall back to the least privilege.
ROLE_CAP: dict[str, str] = {"reader": "reader", "writer": "writer", "owner": "writer"}

# Built-in discovery surfaces that are never grant-checked: the read-only system
# catalog and the metadata namespaces. This is what lets a `metadata`-tier
# principal query `information_schema` while being denied table rows — but only
# in a workspace with no scoped attachment. Once any catalog the workspace
# attaches is `scoped`, the metadata namespaces are rejected instead
# (`metadata_enumeration_reason`) for every session in that workspace, because the
# engine computes them across every attachment at once and cannot narrow them to
# the principal's grants.
SYSTEM_CATALOGS: frozenset[str] = frozenset({"duckhaven", "system", "temp"})
METADATA_SCHEMAS: frozenset[str] = frozenset({"info_schema", "information_schema"})


class GrantDenied(ValueError):
    """Raised when a scoped grant check rejects a query before dispatch.

    A ``ValueError`` subclass so the scheduler's existing ``except ValueError``
    records the run as failed; ``routers/queries.py`` catches it explicitly to
    return HTTP 403.
    """


def _records_denial[**P](
    check: Callable[P, Awaitable[None]],
) -> Callable[P, Awaitable[None]]:
    """Record a refusal by ``check`` in the audit log, then let it propagate.

    Here rather than where each caller turns it into a 403, so a refusal is
    recorded the same way on every path: a request, a scheduled run, a dashboard
    refresh, a result read back.
    """
    signature = inspect.signature(check)

    @functools.wraps(check)
    async def checked(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            await check(*args, **kwargs)
        except GrantDenied as exc:
            given = signature.bind(*args, **kwargs).arguments
            await record_grant_denied(
                given["db"],
                workspace_id=given["workspace_id"],
                principal_id=given["principal_id"],
                reason=str(exc),
                sql=given.get("sql"),
            )
            raise

    return checked


@dataclass(frozen=True)
class TableRef:
    """A table referenced by a statement, as parsed (names may be unqualified)."""

    catalog: str | None
    schema: str | None
    table: str
    is_target: bool  # True = the write target (needs `writer`), else a source
    # True when the statement only reads the relation's *shape*, never its rows —
    # i.e. it sits under a `DESCRIBE`. Such a ref needs only `metadata`, matching
    # what the REST browse endpoint (`routers/schemas.py::get_table`) requires to
    # return the very same column list.
    is_metadata_only: bool = False


def tier_rank(tier: str | None) -> int:
    """Rank of a tier on the scale; -1 for None (no access)."""
    return TIER_SCALE[tier] if tier is not None else -1


def _covers(grant: CatalogGrant, schema: str | None, table: str | None) -> bool:
    """True if ``grant`` is an ancestor-or-equal of the ``(schema, table)`` node."""
    if grant.schema_name is None:  # catalog-level (table_name NULL by CHECK)
        return True
    if grant.table_name is None:  # schema-level: covers the schema and its tables
        return grant.schema_name == schema
    return grant.schema_name == schema and grant.table_name == table  # exact table


def access_tier(
    grants: list[CatalogGrant], member_role: str | None, schema: str | None, table: str | None
) -> str | None:
    """Effective tier a principal has *at* a node, or None for no access.

    ``grants`` are the principal's grants on one catalog; ``member_role`` their
    workspace role. Highest covering grant, capped at the role. Used to
    authorize acting on a specific object (leaf read/write, dispatch).
    """
    if member_role is None:
        return None
    best: int | None = None
    for g in grants:
        if _covers(g, schema, table):
            r = TIER_SCALE[g.tier]
            best = r if best is None else max(best, r)
    if best is None:
        return None
    cap = TIER_SCALE[ROLE_CAP.get(member_role, "reader")]
    return _TIER_BY_RANK[min(best, cap)]


def schema_visible(grants: list[CatalogGrant], schema: str) -> bool:
    """True if a principal may discover ``schema`` (for list filtering).

    Visible when a grant covers the schema (catalog- or schema-level) *or* is
    nested within it (a table-level grant in that schema) — so a principal can
    navigate to the objects they were granted without the whole schema list
    leaking.
    """
    return any(g.schema_name is None or g.schema_name == schema for g in grants)


# --- DB-aware wrappers used by the enforcement points -----------------------


async def attachment_access_mode(
    db: AsyncSession, workspace_id: uuid.UUID, catalog_id: uuid.UUID
) -> str:
    """The ``access_mode`` of a workspace's catalog attachment (``open`` default)."""
    mode = (
        await db.execute(
            select(WorkspaceCatalog.access_mode).where(
                WorkspaceCatalog.workspace_id == workspace_id,
                WorkspaceCatalog.catalog_id == catalog_id,
            )
        )
    ).scalar_one_or_none()
    return mode or "open"


async def _member_role(db: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID) -> str | None:
    return (
        await db.execute(
            select(WorkspaceMember.role).where(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.user_id == user_id,
            )
        )
    ).scalar_one_or_none()


async def load_grants(
    db: AsyncSession, user_id: uuid.UUID, catalog_id: uuid.UUID
) -> list[CatalogGrant]:
    return list(
        (
            await db.execute(
                select(CatalogGrant).where(
                    CatalogGrant.user_id == user_id,
                    CatalogGrant.catalog_id == catalog_id,
                )
            )
        )
        .scalars()
        .all()
    )


async def node_tier(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    catalog: Catalog,
    user_id: uuid.UUID,
    schema: str | None,
    table: str | None,
) -> str | None:
    """Effective tier for a principal at a node in a *scoped* catalog.

    Only meaningful when the attachment is scoped (callers gate on
    :func:`attachment_access_mode`); loads the principal's grants + role. A
    principal acting for someone (``services.delegation``) gets the lower of the
    two tiers, and no access when either has none.
    """
    tiers = []
    for principal in principals_for(db, user_id):
        grants = await load_grants(db, principal, catalog.id)
        role = await _member_role(db, workspace_id, principal)
        tiers.append(access_tier(grants, role, schema, table))
    return min(tiers, key=tier_rank)


async def visible_schemas(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    catalog: Catalog,
    user_id: uuid.UUID,
    names: list[str],
) -> set[str]:
    """Subset of ``names`` the principal may discover in a scoped catalog.

    Acting for someone, only what both may discover (``services.delegation``).
    """
    visible = set(names)
    for principal in principals_for(db, user_id):
        grants = await load_grants(db, principal, catalog.id)
        visible = {n for n in visible if schema_visible(grants, n)}
    return visible


async def visible_tables(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    catalog: Catalog,
    user_id: uuid.UUID,
    schema: str,
    names: list[str],
) -> set[str]:
    """Subset of tables in ``schema`` the principal may discover (metadata+).

    Acting for someone, only what both may discover (``services.delegation``).
    """
    visible = set(names)
    for principal in principals_for(db, user_id):
        grants = await load_grants(db, principal, catalog.id)
        role = await _member_role(db, workspace_id, principal)
        visible = {n for n in visible if access_tier(grants, role, schema, n) is not None}
    return visible


def discoverable(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    workspace_id: Any,
    catalog_id: Any,
    schema: Any,
    table: Any,
) -> ColumnElement[bool]:
    """A filter for rows about tables, given the columns naming each one: the tables a
    member of the workspace may discover (metadata+).

    :func:`visible_tables` for rows that span catalogs and workspaces, or that are
    paged, where filtering after the page is cut would leave short pages. A catalog the
    workspace no longer attaches is not discoverable. Callers check membership.
    """
    attached = (
        select(WorkspaceCatalog.catalog_id)
        .where(
            WorkspaceCatalog.workspace_id == workspace_id,
            WorkspaceCatalog.catalog_id == catalog_id,
        )
        .correlate_except(WorkspaceCatalog)
    )
    granted = [
        select(CatalogGrant.id)
        .where(
            CatalogGrant.user_id == principal,
            CatalogGrant.catalog_id == catalog_id,
            or_(CatalogGrant.schema_name.is_(None), CatalogGrant.schema_name == schema),
            or_(CatalogGrant.table_name.is_(None), CatalogGrant.table_name == table),
        )
        .correlate_except(CatalogGrant)
        .exists()
        for principal in principals_for(db, user_id)
    ]
    return or_(
        attached.where(WorkspaceCatalog.access_mode != "scoped").exists(),
        and_(attached.exists(), *granted),
    )


async def is_scoped(db: AsyncSession, workspace_id: uuid.UUID, catalog: Catalog) -> bool:
    return await attachment_access_mode(db, workspace_id, catalog.id) == "scoped"


_SCOPED_CATALOGS = select(WorkspaceCatalog.catalog_id).where(
    WorkspaceCatalog.workspace_id == bindparam("workspace_id"),
    WorkspaceCatalog.catalog_id.in_(bindparam("catalog_ids", expanding=True)),
    WorkspaceCatalog.access_mode == "scoped",
)


async def scoped_catalog_ids(
    db: AsyncSession, workspace_id: uuid.UUID, catalogs: list[Catalog]
) -> set[uuid.UUID]:
    """Which of ``catalogs`` the workspace attaches in scoped mode: :func:`is_scoped`
    for all of them in one query, for the checks every statement runs."""
    if not catalogs:
        return set()
    rows = await db.execute(
        _SCOPED_CATALOGS,
        {"workspace_id": workspace_id, "catalog_ids": [c.id for c in catalogs]},
    )
    return set(rows.scalars())


async def enforce_leaf(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    catalog: Catalog,
    user_id: uuid.UUID,
    *,
    schema: str | None,
    table: str | None,
    need: str,
) -> None:
    """Require tier ``need`` at a node when the catalog is scoped, else 404.

    404 (not 403) at the leaf so a denied object is indistinguishable from one
    that does not exist — the workspace boundary already 403'd via membership.
    No-op for ``open`` attachments (today's behavior unchanged).
    """
    if not await is_scoped(db, workspace_id, catalog):
        return
    tier = await node_tier(db, workspace_id, catalog, user_id, schema, table)
    if tier_rank(tier) < TIER_SCALE[need]:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)


_REMOVED = (
    CatalogGrant.id,
    CatalogGrant.user_id,
    CatalogGrant.schema_name,
    CatalogGrant.table_name,
    CatalogGrant.tier,
)


async def delete_table_grants(
    db: AsyncSession, catalog_id: uuid.UUID, schema: str, table: str
) -> list[Any]:
    """Remove grants for a dropped table (mirrors ``_delete_table_meta``).

    Returns the removed grants, for the audit log."""
    result = await db.execute(
        delete(CatalogGrant)
        .where(
            CatalogGrant.catalog_id == catalog_id,
            CatalogGrant.schema_name == schema,
            CatalogGrant.table_name == table,
        )
        .returning(*_REMOVED)
    )
    return list(result.all())


async def delete_schema_grants(db: AsyncSession, catalog_id: uuid.UUID, schema: str) -> list[Any]:
    """Remove a dropped schema's grants — the schema-level grant and every
    table-level grant beneath it (catalog-level grants are untouched).

    Returns the removed grants, for the audit log."""
    result = await db.execute(
        delete(CatalogGrant)
        .where(
            CatalogGrant.catalog_id == catalog_id,
            CatalogGrant.schema_name == schema,
        )
        .returning(*_REMOVED)
    )
    return list(result.all())


# --- SQL object-reference extraction ----------------------------------------

_WRITE_NODES = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Drop, exp.Alter)


def target_tables(stmt: exp.Expression) -> list[exp.Table]:
    """The table(s) a statement writes, inside it included; empty for a pure read.

    Public because the lineage extractor (`services/lineage/extract.py`) needs
    the same target/source split this module already computes for grant checks.
    """
    targets = _own_targets(stmt)
    for write in nested_writes(stmt):
        targets += _own_targets(write)
    return targets


def _own_targets(stmt: exp.Expression) -> list[exp.Table]:
    if isinstance(stmt, exp.TruncateTable):
        # TRUNCATE keeps its target(s) in `expressions` (`this` is None) and
        # destroys every row in them — a write, exactly like the DELETE that
        # DuckDB's grammar turns it into.
        return [t for e in stmt.expressions for t in e.find_all(exp.Table)]
    if not isinstance(stmt, _WRITE_NODES):
        return []
    # sqlglot >=30.18 moved DROP's target(s) off `this` onto a `tables` list
    # (to support multi-table `DROP TABLE t1, t2`); older versions kept a
    # single target on `this`. Check both so this works across the bump.
    tables = stmt.args.get("tables")
    if tables:
        return list(tables)
    this = stmt.this
    if isinstance(this, exp.Table):
        return [this]
    found = this.find(exp.Table) if this is not None else None
    return [found] if found is not None else []


def reads_cte(table: exp.Table) -> bool:
    """Whether a table a statement reads is one of its CTEs, not a catalog's table.

    A CTE is visible in the query it belongs to and to the CTEs after it. Only the
    second half of a recursive CTE's ``UNION`` reads the CTE itself: in its own body,
    the name is otherwise the table's. A name written with a schema never is a CTE's.
    """
    if table.catalog or table.db:
        return False
    path: list[exp.Expression] = [table]
    node = table.parent
    while node is not None:
        with_ = node.args.get("with_")
        if with_ is not None:
            visible = with_.expressions
            if path[-1] is with_:
                i = next(i for i, cte in enumerate(visible) if cte is path[-2])
                visible = visible[: i + 1] if _in_recursive_half(path, with_) else visible[:i]
            if any(cte.alias_or_name == table.name for cte in visible):
                return True
        path.append(node)
        node = node.parent
    return False


def _in_recursive_half(path: list[exp.Expression], with_: exp.With) -> bool:
    """Whether ``path``, which leads up to ``with_``, passes through the second half of
    the union its CTE is."""
    if not with_.args.get("recursive"):
        return False
    body = path[-2].this
    return isinstance(body, exp.Union) and any(step is body.expression for step in path)


def extract_table_refs(sql: str) -> list[TableRef]:
    """Statically parse the ``catalog.schema.table`` refs a query touches.

    Parses every statement in DuckDB dialect, drops names that are in-query CTE
    aliases, and tags each ref as the write target vs. a read source. Raises
    :class:`GrantDenied` on a parse failure (fail-closed): an unparseable query
    is never allowed through a scoped catalog.
    """
    return [ref for stmt in _parse_statements(sql) for ref in statement_refs(stmt)]


def _parse_statements(sql: str) -> list[exp.Expression]:
    try:
        statements = parse_duckdb(sql)
    except Exception as exc:  # sqlglot.errors.ParseError et al
        raise GrantDenied(f"Could not parse SQL for grant check: {exc}") from exc
    return [stmt for stmt in statements if stmt is not None]


def statement_refs(stmt: exp.Expression) -> list[TableRef]:
    """The table refs one parsed statement touches.

    A ``USE`` has none: its target is where later names resolve, not a table it
    reads, and :func:`assert_query_access` follows it as a change of context.
    """
    if isinstance(stmt, exp.Use):
        return []
    refs: list[TableRef] = []
    targets = target_tables(stmt)
    # Tables under a DESCRIBE, by identity. Collected from anywhere in the
    # tree rather than only the top level, so `SELECT … FROM (DESCRIBE t)` —
    # the form dlt and dbt emit — is recognized as well as a bare `DESCRIBE t`.
    # Deliberately not SUMMARIZE: that one scans the rows. Nor a described
    # PIVOT: a pivot without an `IN` list reads the pivoted column's values to
    # name its output columns, so describing it returns data, not just shape.
    described = {
        id(t)
        for d in stmt.find_all(exp.Describe)
        if d.find(exp.Pivot) is None
        for t in d.find_all(exp.Table)
    }
    for t in stmt.find_all(exp.Table):
        cat = t.catalog or None
        schema = t.db or None
        # Table *functions* (duckdb_functions(), read_parquet(...), range(...))
        # parse as a Table with an empty name — they are not catalog objects,
        # so there is nothing to grant-check.
        if not t.name:
            continue
        # A comment changes what it names. Not in `target_tables`: it is no write to
        # the table's data, which is what lineage follows.
        is_target = isinstance(stmt, exp.Comment) or any(t is x for x in targets)
        if not is_target and reads_cte(t):
            continue
        refs.append(
            TableRef(
                catalog=cat,
                schema=schema,
                table=t.name,
                is_target=is_target,
                is_metadata_only=id(t) in described,
            )
        )
    # `COMMENT ON COLUMN` names its table only as the column's qualifier.
    if isinstance(stmt, exp.Comment) and isinstance(column := stmt.this, exp.Column):
        if column.table:
            refs.append(
                TableRef(column.catalog or None, column.db or None, column.table, is_target=True)
            )
    return refs


# DuckDB's Postgres-compatible catalog, a third door onto the same listing:
# `pg_tables`, `pg_class` and `pg_attribute` span every attached catalog (verified
# live on DuckDB 1.5). `pg_catalog` is on DuckDB's search path, so these names
# also resolve unqualified, landing in the active catalog, which the grant check
# skips when it is open. These are the views DuckDB 1.5 defines in `pg_catalog`.
_PG_CATALOG_SCHEMA = "pg_catalog"
PG_CATALOG_VIEWS = frozenset(
    {
        "pg_am",
        "pg_attrdef",
        "pg_attribute",
        "pg_class",
        "pg_collation",
        "pg_constraint",
        "pg_database",
        "pg_depend",
        "pg_description",
        "pg_enum",
        "pg_index",
        "pg_indexes",
        "pg_namespace",
        "pg_prepared_statements",
        "pg_proc",
        "pg_sequence",
        "pg_sequences",
        "pg_settings",
        "pg_tables",
        "pg_tablespace",
        "pg_type",
        "pg_views",
    }
)

# Views DuckDB defines in `system.main` that list the same objects. They resolve
# bare (`FROM duckdb_tables`, no parentheses), as `main.sqlite_master`, or as
# `system.main.…`, and each spans every attached catalog (verified live on
# DuckDB 1.5). The `duckdb_*` ones share their names with the meta functions.
SYSTEM_MAIN_LISTING_VIEWS = frozenset(
    {
        "duckdb_columns",
        "duckdb_constraints",
        "duckdb_databases",
        "duckdb_indexes",
        "duckdb_schemas",
        "duckdb_tables",
        "duckdb_views",
        "pragma_database_list",
        "sqlite_master",
        "sqlite_schema",
        "sqlite_temp_master",
        "sqlite_temp_schema",
    }
)


def _reads_system_listing(table: exp.Table) -> bool:
    """Whether ``table`` resolves to one of DuckDB's built-in listing views.

    Any table in a ``pg_catalog`` schema does; otherwise only a name that is
    unqualified, or qualified with ``main`` or a system catalog, can reach them.
    A bare name is refused even where a CTE of the same name would shadow it:
    sqlglot does not resolve CTE scopes, and a CTE that reads the view it is
    named after (``WITH pg_tables AS (SELECT * FROM pg_tables)``) still lists
    every catalog. The guard fails closed rather than guess which one is meant.
    """
    schema = table.db.lower()
    if schema == _PG_CATALOG_SCHEMA:
        return True
    if table.catalog and table.catalog.lower() not in SYSTEM_CATALOGS:
        return False
    name = table.name.lower()
    if not schema:
        return name in PG_CATALOG_VIEWS or name in SYSTEM_MAIN_LISTING_VIEWS
    return schema == "main" and name in SYSTEM_MAIN_LISTING_VIEWS


# DuckDB meta table-functions that enumerate catalog objects. They are a second
# door onto the same listing as `information_schema` (verified live: both span
# every attached catalog), and `extract_table_refs` cannot see them — a table
# function parses as an `exp.Table` with an empty name and is skipped there — so
# they are matched here by function name instead.
_CATALOG_META_FUNCTIONS = frozenset(
    {
        "duckdb_tables",
        "duckdb_columns",
        "duckdb_views",
        "duckdb_schemas",
        "duckdb_databases",
        "duckdb_constraints",
        "duckdb_indexes",
        "duckdb_sequences",
        "duckdb_dependencies",
        # Lists the files the agent has cached, whose paths spell out table names.
        "duckdb_external_file_cache",
        "duckdb_triggers",
        "duckdb_external_resources",
        # Reports the statements other connections are running.
        "duckdb_live_query_metrics",
        # Not `duckdb_functions` / `duckdb_keywords` / `duckdb_types`: those list
        # no catalog objects, and editor autocomplete (`services/sql_metadata.py`)
        # runs them through this same check.
    }
)

# Table functions that name their table only as a string literal. Like `PRAGMA
# table_info` below, the parser sees no `exp.Table`, so there is no object to
# resolve a tier against, and the string could name any table at all.
_STRING_NAMED_FUNCTIONS = frozenset(
    {
        "pragma_table_info",
        "pragma_show",
        "pragma_storage_info",
        "pragma_metadata_info",
        "iceberg_metadata",
        "iceberg_snapshots",
        "iceberg_column_stats",
        "iceberg_partition_stats",
        "iceberg_table_properties",
        "iceberg_schema_properties",
        "iceberg_files",
        "iceberg_history",
        "iceberg_manifests",
        "iceberg_partition_specs",
        "iceberg_partitions",
        "iceberg_refs",
        "iceberg_scan_plan",
        "iceberg_scan_tasks",
        "iceberg_schemas",
        "iceberg_view_metadata",
    }
)

# DuckLake's read-only catalog methods (`cat.snapshots()`). They report on the
# whole catalog, and they also resolve unqualified, or under any schema, against
# the active DuckLake catalog, so the qualifier does not say which catalog they
# read. Matched only where a table function goes, by name.
_DUCKLAKE_READ_METHODS = frozenset(
    {
        "snapshots",
        "table_info",
        "table_changes",
        "table_insertions",
        "table_deletions",
        "current_snapshot",
        "last_committed_snapshot",
        "options",
        "settings",
    }
)

# Row-returning PRAGMAs with no grant-checkable object. `show_tables` and
# `database_list` enumerate; `table_info` does name one table, but only as an
# opaque string literal, so the parser sees no `exp.Table` to resolve a tier
# against — it would read any table's columns unchecked. `DESCRIBE` is the
# equivalent that *is* checkable, which is why it stays allowed. `PRAGMA version`
# touches no catalog object at all and is unaffected.
_UNCHECKABLE_PRAGMAS = frozenset(
    {
        "show_tables",
        "show_tables_expanded",
        "database_list",
        "table_info",
        "show",
        "storage_info",
        "metadata_info",
    }
)

_ENUMERATION_HINT = (
    "Enumerating metadata is not available in a scoped catalog because the engine "
    "cannot filter it by grant. List catalogs, schemas and tables with the "
    "workspace catalog API instead, and use DESCRIBE <catalog>.<schema>.<table> "
    "for column detail."
)


_STRING_NAMED_HINT = (
    "It names its table only as a text string, which a grant cannot be checked "
    "against, so it is not available in a workspace with a scoped catalog. Use "
    "DESCRIBE <catalog>.<schema>.<table> for column detail, and the catalog "
    "browser's History tab for snapshots."
)

_DUCKLAKE_METHOD_HINT = (
    "DuckLake's catalog methods report on a whole catalog, which grants cannot "
    "narrow, so they are not available in a workspace with a scoped catalog. Use "
    "the catalog browser's History tab for snapshots."
)


def _scoped_cause(scoped_slugs: list[str]) -> str:
    named = ", ".join(f"`{slug}`" for slug in scoped_slugs)
    noun = "Catalog" if len(scoped_slugs) == 1 else "Catalogs"
    verb = "is" if len(scoped_slugs) == 1 else "are"
    return f"{noun} {named} {verb} attached in scoped mode"


def _enumeration_hint(scoped_slugs: list[str] | None) -> str:
    """The rejection hint, naming the scoped catalogs that caused it when known.

    The denial is workspace-wide, so a caller whose active catalog is `open` gets
    it too; without the cause named, that reads as an unexplained regression.
    """
    if not scoped_slugs:
        return _ENUMERATION_HINT
    return (
        f"{_ENUMERATION_HINT} {_scoped_cause(scoped_slugs)}, which disables "
        "engine-side enumeration for every catalog in this workspace."
    )


def _with_cause(hint: str, scoped_slugs: list[str] | None) -> str:
    return f"{hint} {_scoped_cause(scoped_slugs)}." if scoped_slugs else hint


def metadata_enumeration_reason(
    sql: str, scoped_slugs: list[str] | None = None, *, system_catalog: str | None = None
) -> str | None:
    """Why ``sql`` reaches catalog metadata in a way grants cannot check.

    ``information_schema`` and its siblings are computed by DuckDB across every
    attached catalog, so a scoped principal sees objects they hold no grant on —
    the browse endpoints filter their listings (``visible_schemas`` /
    ``visible_tables``) but the engine has no way to. Since the rows cannot be
    filtered, the statement is rejected instead, and callers are pointed at the
    REST browse endpoints that *can* filter.

    Consulted whenever **any** catalog attached to the workspace is scoped (see
    :func:`assert_query_access`), not only when the statement names that catalog:
    the listings span every attachment at once, so they would expose the scoped
    catalog's objects from a session whose active catalog is open. Workspaces with
    no scoped attachment — the default — never reach this and keep today's
    behavior. ``DESCRIBE`` is deliberately not covered: it names its object, so it
    is grant-checked per object at ``metadata`` tier like any other ref.

    ``scoped_slugs``, when given, names those catalogs in the returned reason.

    ``system_catalog`` names the attached system catalog, whose tables are not the
    engine's listings: its ``info_schema`` is a table of its own, filtered to what
    the principal can see, and the caller has already checked every name in it.

    Returns a user-facing reason, or ``None`` when nothing enumerates.
    """
    hint = _enumeration_hint(scoped_slugs)
    try:
        statements = parse_duckdb(sql)
    except Exception as exc:  # sqlglot.errors.ParseError et al - fail closed
        raise GrantDenied(f"Could not parse SQL for grant check: {exc}") from exc

    for stmt in statements:
        if stmt is None:
            continue
        for table in stmt.find_all(exp.Table):
            if system_catalog is not None and table.catalog.lower() == system_catalog:
                continue
            # `information_schema` is matched on the schema, so this catches both the bare
            # `information_schema.tables` and dbt-duckdb's
            # `system.information_schema.tables` spelling.
            if (table.db and table.db.lower() in METADATA_SCHEMAS) or _reads_system_listing(table):
                qualified = ".".join(p for p in (table.catalog, table.db, table.name) if p)
                return f"`{qualified}` cannot be queried. {hint}"
        for fn in stmt.find_all(exp.Anonymous):
            name = function_name(fn)
            if name in _CATALOG_META_FUNCTIONS:
                return f"`{fn.name}()` cannot be called. {hint}"
            if name in _STRING_NAMED_FUNCTIONS:
                return (
                    f"`{fn.name}()` cannot be called. "
                    f"{_with_cause(_STRING_NAMED_HINT, scoped_slugs)}"
                )
            if name in _DUCKLAKE_READ_METHODS and isinstance(fn.parent, exp.Table):
                return (
                    f"`{fn.name}()` cannot be called. "
                    f"{_with_cause(_DUCKLAKE_METHOD_HINT, scoped_slugs)}"
                )
        if isinstance(stmt, exp.Show):
            return f"`SHOW` cannot be used. {hint}"
        if isinstance(stmt, exp.Pragma):
            node = stmt.this
            if isinstance(node, exp.Anonymous):
                name = function_name(node) or ""
            elif isinstance(node, exp.Column):
                name = node.name.lower()
            else:
                name = ""
            if name in _UNCHECKABLE_PRAGMAS:
                return f"`PRAGMA {name}` cannot be used. {hint}"
    return None


_FILE_READ_HINT = (
    "Reading files directly is not available in a workspace with a scoped catalog: "
    "a file read goes round the table grants. Query the catalog's tables instead; "
    "a SQL session may still read its own staging prefix."
)


def file_read_reason(
    sql: str, staging_prefixes: list[str], scoped_slugs: list[str] | None = None
) -> str | None:
    """Why ``sql`` reads a file or URL outside ``staging_prefixes``, else ``None``.

    Consulted, like :func:`metadata_enumeration_reason`, whenever any attachment
    is scoped. The agent holds the storage secret of every catalog a statement
    attaches, so a direct read of a scoped table's data file returns its rows
    with no table reference for a grant to check. Only a SQL session has
    prefixes to allow; every other path passes none, so every read is refused.
    """
    try:
        statements = parse_duckdb(sql)
    except Exception as exc:  # sqlglot.errors.ParseError et al - fail closed
        raise GrantDenied(f"Could not parse SQL for grant check: {exc}") from exc
    for stmt in statements:
        if stmt is None:
            continue
        try:
            check_file_reads(stmt, staging_prefixes)
        except StatementNotAllowed:
            return _with_cause(_FILE_READ_HINT, scoped_slugs)
    return None


_UNMODELED_HINT = (
    "cannot be checked against table grants, so it is not available in a workspace with a "
    "scoped catalog."
)


def unmodeled_statement_reason(sql: str, scoped_slugs: list[str] | None = None) -> str | None:
    """Why ``sql`` holds a statement whose tables cannot be seen, else ``None``.

    sqlglot keeps what it cannot model as an ``exp.Command``, which is text: it has no
    table refs, so nothing in it would be checked. Consulted, like
    :func:`metadata_enumeration_reason`, whenever any attachment is scoped.

    ``CALL`` is exempt: the platform's own maintenance statements are calls and pass
    through this check, while both statement gates refuse every ``CALL`` a user sends.
    """
    for stmt in _parse_statements(sql):
        if isinstance(stmt, exp.Command) and (verb := str(stmt.this).upper()) != "CALL":
            return _with_cause(f"This {verb} {_UNMODELED_HINT}", scoped_slugs)
        if isinstance(stmt, exp.Comment) and not statement_refs(stmt):
            return _with_cause(f"This COMMENT {_UNMODELED_HINT}", scoped_slugs)
    return None


_STORED_KINDS = frozenset({"VIEW", "MACRO", "FUNCTION"})


def stored_name_reason(stmt: exp.Expression, scoped_slugs: list[str] | None = None) -> str | None:
    """Why ``stmt`` may not store the names it uses, else ``None``.

    DuckDB resolves a name in a view where the view is, and one in a macro or a
    temporary view where the query using it runs. Neither need be where the statement
    that creates it runs, so only a name in full is the one checked here.
    """
    if not isinstance(stmt, exp.Create) or (stmt.kind or "").upper() not in _STORED_KINDS:
        return None
    refs = [r for r in statement_refs(stmt) if not r.is_target]
    if all(r.catalog and r.schema for r in refs):
        return None
    return _with_cause(
        "A view or macro must name each table in full, as catalog.schema.table, in a workspace "
        "with a scoped catalog.",
        scoped_slugs,
    )


def is_system_catalog(name: str | None) -> bool:
    """Whether ``name`` is a built-in catalog. Case-insensitive, as DuckDB is."""
    return name is not None and name.lower() in SYSTEM_CATALOGS


def is_metadata_schema(name: str | None) -> bool:
    """Whether ``name`` is a metadata namespace. Case-insensitive, as DuckDB is."""
    return name is not None and name.lower() in METADATA_SCHEMAS


def is_exempt_ref(catalog: str | None, schema: str | None) -> bool:
    """True for the built-in discovery surfaces (system catalog / info schema)."""
    return is_system_catalog(catalog) or is_metadata_schema(schema)


@_records_denial
async def assert_query_access(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    principal_id: uuid.UUID | None,
    sql: str,
    active_catalog: str | None,
    catalogs: list[Catalog],
    *,
    active_schema: str | None = None,
    staging_prefixes: list[str] | None = None,
) -> None:
    """Reject a query before dispatch if the principal lacks tier on any object.

    Every referenced table needs at least ``reader`` (``writer`` for the write
    target, ``metadata`` for a ``DESCRIBE``) on any catalog whose attachment is
    scoped, and statements that enumerate catalog objects the engine cannot filter
    by grant are rejected outright (:func:`metadata_enumeration_reason`) — the
    latter for the whole workspace once *any* attachment is scoped, including
    sessions whose active catalog is open. Runs for
    both interactive and scheduled dispatch — the shared chokepoint. Past the
    ``duckhaven`` system catalog's own check, which costs an open workspace a
    substring test, it is a **no-op** when no attached catalog is scoped, so open
    workspaces never parse the SQL.

    In such a workspace, files and URLs are readable only under
    ``staging_prefixes``, which only a SQL session passes
    (:func:`file_read_reason`).

    Unqualified names resolve in ``active_catalog``.``active_schema`` (the
    workspace default schema when ``active_schema`` is omitted), followed through
    the script: a ``USE``, ``SET schema`` or ``SET search_path`` moves where the
    statements after it resolve. ``active_catalog=None`` means the caller does not
    know where names resolve (a session whose context is unknown); a name that
    would need it is then refused rather than checked against a guess.

    Raises :class:`GrantDenied` (a ``ValueError``) on any shortfall, an
    unresolvable/unattached catalog reference, an unparseable statement, or a
    missing principal — all fail-closed.
    """
    # Import here to avoid module-level cycles with these services.
    from api.services.system_catalog.authorize import assert_may_read, shadowed
    from api.services.workspace import DEFAULT_SCHEMA

    # In every workspace, open ones included. Past it, the system catalog's
    # names are skipped below as already authorized.
    await assert_may_read(db, principal_id, sql, active_catalog, catalogs)

    scoped_ids = await scoped_catalog_ids(db, workspace_id, catalogs)
    if not scoped_ids:
        return

    # Unfilterable engine-side enumeration is rejected outright once any attached
    # catalog is scoped: DuckDB computes those listings across every attachment
    # and cannot narrow them to the principal's grants. Deliberately workspace-
    # wide, not per referenced catalog — the agent multi-ATTACHes every catalog
    # the workspace binds, so these listings expose the scoped catalog's objects
    # even from a session whose active catalog is open. The reason names the
    # scoped catalogs so that denial is explicable from an open one.
    scoped_slugs = sorted(c.slug for c in catalogs if c.id in scoped_ids)
    system_catalog = None if shadowed(catalogs) else SYSTEM_CATALOG_ALIAS
    if (
        reason := metadata_enumeration_reason(sql, scoped_slugs, system_catalog=system_catalog)
    ) is not None:
        raise GrantDenied(reason)
    if (reason := file_read_reason(sql, staging_prefixes or [], scoped_slugs)) is not None:
        raise GrantDenied(reason)
    if (reason := unmodeled_statement_reason(sql, scoped_slugs)) is not None:
        raise GrantDenied(reason)

    by_slug = {c.slug: c for c in catalogs}
    context: tuple[str, str] | None = (
        None if active_catalog is None else (active_catalog, active_schema or DEFAULT_SCHEMA)
    )
    for stmt in _parse_statements(sql):
        if (reason := stored_name_reason(stmt, scoped_slugs)) is not None:
            raise GrantDenied(reason)
        for ref in statement_refs(stmt):
            # A catalog the workspace attaches is checked whatever it is called:
            # one created under a built-in name before those names were
            # reserved must not inherit the built-ins' exemption.
            attached = ref.catalog is not None and ref.catalog.lower() in by_slug
            if is_exempt_ref(ref.catalog, ref.schema) and not attached:
                continue
            if ref.is_target:
                need = "writer"
            elif ref.is_metadata_only:
                need = "metadata"
            else:
                need = "reader"
            for slug, schema in _ref_readings(ref, context, by_slug, DEFAULT_SCHEMA):
                cat = by_slug.get(slug)
                if cat is None:
                    raise GrantDenied(f"Query references unknown catalog '{slug}'")
                if cat.id not in scoped_ids:
                    continue  # open catalog — unrestricted
                if principal_id is None:
                    raise GrantDenied("A scoped catalog requires an authenticated principal")
                tier = await node_tier(db, workspace_id, cat, principal_id, schema, ref.table)
                if tier_rank(tier) < TIER_SCALE[need]:
                    raise GrantDenied(f"Not authorized ({need}) on {cat.slug}.{schema}.{ref.table}")
        context = context_after(stmt, context)


@_records_denial
async def assert_chosen_schema_reachable(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    principal_id: uuid.UUID | None,
    catalog_slug: str,
    schema: str,
    catalogs: list[Catalog],
) -> None:
    """Refuse a chosen schema in a scoped catalog that none of the principal's grants
    reaches, whether or not it exists.

    The agent's ``USE`` of the schema fails when it does not exist, so without this
    a statement naming no table (``SELECT 1``) would tell a narrow grantee which
    schemas exist, which the grant-filtered listings hide. The refusal reads the
    same either way. Reaching it is what :func:`schema_visible` allows: a grant on
    the catalog, the schema, or a table in it. Open catalogs are not checked."""
    catalog = next((c for c in catalogs if c.slug == catalog_slug), None)
    if catalog is None or catalog.id not in await scoped_catalog_ids(db, workspace_id, [catalog]):
        return
    if principal_id is None:
        raise GrantDenied("A scoped catalog requires an authenticated principal")
    for principal in principals_for(db, principal_id):
        if await _member_role(db, workspace_id, principal) is None or not schema_visible(
            await load_grants(db, principal, catalog.id), schema
        ):
            raise GrantDenied(f"Not authorized on schema {catalog.slug}.{schema}")


# Settings that move where unqualified names resolve. The session statement policy
# admits both (`statement_policy._ALLOWED_SET_NAMES`).
_NAME_SETTINGS = frozenset({"schema", "search_path"})

UNKNOWN_CONTEXT_MESSAGE = (
    "The session's current catalog and schema are not known after a USE, SET schema "
    "or SET search_path, so unqualified table names cannot be checked against your "
    "grants. Qualify them as catalog.schema.table, or run USE catalog.schema."
)


def context_after(stmt: exp.Expression, context: tuple[str, str] | None) -> tuple[str, str] | None:
    """Where unqualified names resolve once ``stmt`` has run.

    Only ``USE catalog.schema`` names its destination exactly. A one-part ``USE``
    may be a catalog or a schema, ``SET schema`` depends on the current catalog,
    and ``SET search_path`` widens resolution to several schemas at once — all of
    them leave the context unknown until the engine reports where it went.
    """
    if isinstance(stmt, exp.Use):
        target = stmt.this
        if isinstance(target, exp.Table) and target.db and target.name:
            return (target.db, target.name)
        return None
    if isinstance(stmt, exp.Set) and any(
        setting_name(item) in _NAME_SETTINGS for item in stmt.expressions
    ):
        return None
    return context


def setting_name(item: exp.Expression) -> str:
    """The lower-cased name a ``SET`` item assigns (``SET search_path = …``)."""
    column = item.find(exp.Column)
    return column.name.lower() if column is not None else ""


# The schema DuckDB binds a two-part `catalog.table` to: the catalog's own default,
# not DuckHaven's `analytics`.
_CATALOG_DEFAULT_SCHEMA = "main"


def _ref_readings(
    ref: TableRef,
    context: tuple[str, str] | None,
    by_slug: dict[str, Catalog],
    default_schema: str,
) -> list[tuple[str, str]]:
    """Every ``(catalog, schema)`` a ref can bind to, all of which must be allowed.

    A two-part ``x.t`` is schema ``x`` in the active catalog, unless ``x`` names an
    attached catalog: DuckDB then binds it to ``x.main.t``, and raises an ambiguity
    error only when both exist. Checking just the schema reading let ``scoped.t``
    read a scoped catalog's ``main`` schema from an open active catalog, so both
    readings are checked: the statement can only ever reach one of them.

    Any reading that needs the active catalog fails closed when ``context`` is
    unknown.
    """
    if ref.catalog:
        return [(ref.catalog, ref.schema or default_schema)]
    if context is None:
        raise GrantDenied(UNKNOWN_CONTEXT_MESSAGE)
    active_catalog, active_schema = context
    if ref.schema is None:
        return [(active_catalog, active_schema)]
    readings = [(active_catalog, ref.schema)]
    catalog = next((s for s in by_slug if s.lower() == ref.schema.lower()), None)
    if catalog is not None:
        readings.append((catalog, _CATALOG_DEFAULT_SCHEMA))
    return readings
