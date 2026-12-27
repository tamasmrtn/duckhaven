"""The catalog-metadata seam: one narrow interface over two catalog kinds.

Metadata only. Credential vending, maintenance verbs and storage migration
stay elsewhere because the kinds differ there in substance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:  # pragma: no cover - typing only
    from sqlalchemy.ext.asyncio import AsyncSession

    from api.models.catalog import Catalog
    from api.models.user import User
    from api.models.workspace import Workspace
    from api.services.polaris import PolarisClient


# --- Errors ------------------------------------------------------------------
# Mirrors PolarisError's shape so both kinds produce identical HTTP responses.


class CatalogBackendError(Exception):
    """A catalog-metadata operation failed."""


class CatalogBackendNotFound(CatalogBackendError):
    """The schema, table or catalog does not exist."""


class CatalogBackendBadRequest(CatalogBackendError):
    """The request was malformed or the metastore rejected it as invalid."""


class CatalogBackendConflict(CatalogBackendError):
    """The object already exists, or a concurrent write lost a race."""


class CatalogBackendUnavailable(CatalogBackendError):
    """The metastore could not be reached, or no agent was available to ask."""


# --- Backend-neutral metadata shapes ----------------------------------------
# Structurally identical to the Polaris response models.


class _Info(BaseModel):
    model_config = ConfigDict(extra="allow")


class CatalogColumnInfo(_Info):
    name: str
    # The catalog's own spelling ("long", "int64"), displayed as-is.
    type_text: str
    type_name: str
    position: int
    nullable: bool = True
    # How a query sees the type, as DuckDB's DESCRIBE names it
    # (`services.catalog_types`). None where the backend does not say.
    duckdb_type: str | None = None
    # What the table's author said the column holds, where the catalog keeps it
    # (an Iceberg field's ``doc``). None where nobody wrote one or it is not kept.
    description: str | None = None


class CatalogSchemaInfo(_Info):
    name: str
    catalog_name: str


class CatalogTableInfo(_Info):
    name: str
    catalog_name: str
    schema_name: str
    table_id: str | None = None
    table_type: Literal["MANAGED", "EXTERNAL", "VIEW"] = "MANAGED"
    data_source_format: str = "ICEBERG"
    storage_location: str | None = None
    # Live data bytes when known without a scan: DuckLake only.
    size_bytes: int | None = None
    columns: list[CatalogColumnInfo] = Field(default_factory=list)
    properties: dict[str, str] | None = None
    comment: str | None = None
    format_version: int | None = None
    current_snapshot_summary: dict[str, str] | None = None
    # When the table last changed, by any engine, where the catalog records it:
    # Iceberg, and DuckLake's views.
    last_modified: datetime | None = None
    # When it was made, where the catalog records it: DuckLake, and Iceberg's views.
    created: datetime | None = None
    # A view's SQL as the catalog stores it. Filled by `get_view` and
    # `describe_catalog`, not by the listings.
    view_definition: str | None = None


class SnapshotInfo(_Info):
    """One snapshot of a table.

    ``granularity="catalog"`` marks a DuckLake catalog-wide commit that touched
    this table.
    """

    snapshot_id: int
    parent_snapshot_id: int | None = None
    timestamp_ms: int
    operation: str | None = None
    summary: dict[str, str] = Field(default_factory=dict)
    schema_id: int | None = None
    is_current: bool = False
    granularity: Literal["table", "catalog"] = "table"


@dataclass(frozen=True)
class CatalogRoutineInfo:
    """One overload of a macro stored in a catalog."""

    schema_name: str
    name: str
    overload: int
    # "macro" or "table_macro", as DuckDB's duckdb_functions() names them.
    routine_type: str
    # In order, each with its DuckDB type where the macro declares one.
    parameters: list[str]
    definition: str


@dataclass(frozen=True)
class CatalogDescription:
    """Every live schema of a catalog, every live table with its columns, every
    view without them, and every macro: DuckLake only, since an Iceberg catalog
    stores none."""

    schemas: list[CatalogSchemaInfo]
    tables: list[CatalogTableInfo]
    routines: list[CatalogRoutineInfo] = field(default_factory=list)
    views: list[CatalogTableInfo] = field(default_factory=list)


@dataclass(frozen=True)
class TableVersion:
    """What a cached query result depends on in one table, in two strengths.

    ``content_id`` changes whenever the rows or the columns a reader sees may have
    changed. A cached result stays valid while it is equal, and a change is
    checked with ``CatalogBackend.data_equivalent`` before the result is dropped,
    because compaction-style commits change it without changing any data.

    ``version_token`` changes on *every* commit to the table and never takes an
    old value again. It is what the result cache compares before and after a run
    to prove nothing committed while the query was reading.
    """

    content_id: str
    version_token: str


@dataclass(frozen=True)
class CatalogCapabilities:
    """What a catalog kind can do, surfaced so the UI never switches on `kind`."""

    supports_storage_migration: bool = True
    # Whether engines other than DuckDB can read these tables.
    external_engine_readable: bool = True
    # Whether DuckHaven can run maintenance itself. DuckDB's `iceberg` extension
    # implements no maintenance verbs; `ducklake` does.
    supports_maintenance_apply: bool = False
    # Whether data can be copied out into an Iceberg catalog.
    supports_iceberg_export: bool = False
    # Whether schemas and tables can be created with no agent connected.
    supports_agentless_ddl: bool = True
    # Not surfaced for either kind yet; declared so GET /catalog-kinds shows the gap.
    supports_partitioning: bool = False
    supports_sort_order: bool = False
    supports_encryption: bool = False
    supported_storage_kinds: tuple[str, ...] = ("object_store", "s3", "adls_gen2")


@dataclass
class WriteContext:
    """What a DuckLake write needs to dispatch SQL to an agent. Polaris ignores it."""

    workspace: Workspace
    user: User
    db: AsyncSession


class CatalogBackend(Protocol):
    """Catalog-metadata operations, per catalog kind."""

    kind: str

    def capabilities(self) -> CatalogCapabilities: ...

    async def ensure(self, catalog: Catalog) -> None:
        """Make sure the catalog exists and is reachable (self-heal on browse)."""
        ...

    async def provision(self, catalog: Catalog) -> None: ...

    async def deprovision(self, catalog: Catalog) -> None: ...

    async def list_schemas(self, catalog: Catalog) -> list[CatalogSchemaInfo]: ...

    async def create_schema(
        self, catalog: Catalog, name: str, ctx: WriteContext
    ) -> CatalogSchemaInfo: ...

    async def delete_schema(
        self, catalog: Catalog, name: str, ctx: WriteContext, *, cascade: bool = False
    ) -> None:
        """Drop the schema, and with ``cascade`` the tables inside it."""
        ...

    async def list_tables(self, catalog: Catalog, schema: str) -> list[CatalogTableInfo]: ...

    async def get_table(self, catalog: Catalog, schema: str, name: str) -> CatalogTableInfo: ...

    async def list_views(self, catalog: Catalog, schema: str) -> list[CatalogTableInfo]:
        """The schema's views, which ``list_tables`` leaves out. Each has
        ``table_type`` ``VIEW`` and no columns: a view's columns are what DuckDB
        makes of its SQL now, which only an engine can say."""
        ...

    async def get_view(self, catalog: Catalog, schema: str, name: str) -> CatalogTableInfo:
        """One view with its ``view_definition``."""
        ...

    async def create_table(
        self,
        catalog: Catalog,
        schema: str,
        name: str,
        columns: list[Any],
        ctx: WriteContext,
    ) -> CatalogTableInfo: ...

    async def delete_view(
        self, catalog: Catalog, schema: str, name: str, ctx: WriteContext
    ) -> None:
        """Drop a view. What it reads is not touched."""
        ...

    async def delete_table(
        self, catalog: Catalog, schema: str, name: str, ctx: WriteContext
    ) -> None: ...

    async def list_snapshots(
        self, catalog: Catalog, schema: str, name: str
    ) -> list[SnapshotInfo]: ...

    async def table_versions(
        self, catalog: Catalog, tables: list[tuple[str, str]]
    ) -> dict[tuple[str, str], TableVersion]:
        """The current version of each ``(schema, table)``.

        A name that is not a table — missing, or a view — is absent from the
        result rather than raising, so the caller decides what absence means.
        """
        ...

    async def data_equivalent(
        self, catalog: Catalog, schema: str, name: str, old: TableVersion, new: TableVersion
    ) -> bool:
        """True when every commit between ``old`` and ``new`` left the data a
        reader sees unchanged (compaction, a flush of inlined rows). False when in
        doubt."""
        ...

    async def routines_version(self, catalog: Catalog) -> str | None:
        """A token that changes whenever a function stored in the catalog is
        created, replaced or dropped, or ``None`` for a kind that stores none.

        Needed because such a function can shadow a built-in of the same name for
        every query that runs with this catalog current."""
        ...

    async def describe_catalog(self, catalog: Catalog) -> CatalogDescription:
        """Every schema and table of the catalog, each table with its columns and
        their ``duckdb_type``. A table dropped while it is read is left out."""
        ...


def backend_for(catalog: Catalog, *, polaris: PolarisClient | None = None) -> CatalogBackend:
    """The backend serving ``catalog``, chosen by its kind (imported lazily)."""
    from api.models.catalog import KIND_DUCKLAKE, KIND_ICEBERG_POLARIS

    if catalog.kind == KIND_ICEBERG_POLARIS:
        from api.services.catalog_backends.polaris import PolarisCatalogBackend

        if polaris is None:
            raise CatalogBackendUnavailable(
                "A Polaris client is required to serve an iceberg_polaris catalog"
            )
        return PolarisCatalogBackend(polaris)

    if catalog.kind == KIND_DUCKLAKE:
        from api.services.catalog_backends.ducklake import DuckLakeCatalogBackend

        return DuckLakeCatalogBackend()

    raise CatalogBackendUnavailable(f"Unsupported catalog kind: {catalog.kind!r}")


def capabilities_for(kind: str) -> CatalogCapabilities:
    """Capabilities by kind, for the create flow before a catalog row exists."""
    from api.models.catalog import KIND_DUCKLAKE, KIND_ICEBERG_POLARIS

    if kind == KIND_ICEBERG_POLARIS:
        from api.services.catalog_backends.polaris import POLARIS_CAPABILITIES

        return POLARIS_CAPABILITIES
    if kind == KIND_DUCKLAKE:
        from api.services.catalog_backends.ducklake import DUCKLAKE_CAPABILITIES

        return DUCKLAKE_CAPABILITIES
    raise CatalogBackendUnavailable(f"Unsupported catalog kind: {kind!r}")
