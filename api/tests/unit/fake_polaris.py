"""In-memory `PolarisClient` stand-in for unit tests.

Mirrors the public surface of `api.services.polaris.PolarisClient` just
enough for routers to exercise their happy + error paths without a real
Polaris server. Each instance is isolated, so tests can pre-seed
catalogs / namespaces / tables or toggle failure flags.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from api.services.polaris import (
    PolarisCatalog,
    PolarisConflictError,
    PolarisError,
    PolarisNotFoundError,
    PolarisSchema,
    PolarisSnapshot,
    PolarisTable,
    PolarisTableVersion,
    PolarisView,
    _columns_from_iceberg_schema,
)


class FakePolaris:
    def __init__(self) -> None:
        self.catalogs: dict[str, PolarisCatalog] = {}
        self.schemas: dict[tuple[str, str], PolarisSchema] = {}
        self.tables: dict[tuple[str, str, str], PolarisTable] = {}
        self.views: set[tuple[str, str, str]] = set()
        # SQL per view; a seeded view without an entry selects a constant.
        self.view_sql: dict[tuple[str, str, str], str] = {}
        # Snapshot history per table, seeded by tests (newest-first like prod).
        self.snapshots: dict[tuple[str, str, str], list[PolarisSnapshot]] = {}
        # What `load_table_version` reports per table; a seeded table without an
        # entry reports a fixed version, so tests only seed what they vary.
        self.versions: dict[tuple[str, str, str], PolarisTableVersion] = {}
        self.version_loads: int = 0
        # Test knobs:
        self.fail_create_catalog: bool = False
        self.fail_create_schema: bool = False
        self.fail_create_table: bool = False
        # When set, list_tables raises it — used to exercise the router-level
        # PolarisError exception handler.
        self.raise_on_list_tables: PolarisError | None = None
        # Catalog name -> error, so a single catalog's list_schemas can be made
        # to fail (e.g. a stale/missing namespace) without affecting others.
        self.raise_on_list_schemas: dict[str, PolarisError] = {}
        self.created_table_bodies: list[dict[str, Any]] = []
        self.created_catalog_args: list[dict[str, Any]] = []
        self.granted_catalogs: list[str] = []
        self.storage_updates: list[tuple[str, dict[str, Any]]] = []
        # Workspace logins: name -> (client id, secret), and who reaches what.
        self.principals: dict[str, tuple[str, str]] = {}
        self.agent_access: set[tuple[str, str]] = set()
        # When set, every principal call raises it, as an unreachable Polaris does.
        self.raise_on_principals: Exception | None = None
        self.principal_calls: list[str] = []

    # --- Catalogs ---

    async def create_catalog(
        self,
        name: str,
        *,
        storage_type: str,
        base_location: str,
        allowed_locations: list[str] | None = None,
        extra_storage: dict[str, Any] | None = None,
    ) -> PolarisCatalog:
        self.created_catalog_args.append(
            {
                "name": name,
                "storage_type": storage_type,
                "base_location": base_location,
                "allowed_locations": allowed_locations,
                "extra_storage": extra_storage,
            }
        )
        if self.fail_create_catalog:
            raise PolarisError("simulated create_catalog failure")
        if name in self.catalogs:
            raise PolarisConflictError(f"catalog {name} already exists")
        cat = PolarisCatalog(
            name=name,
            entity_version=1,
            properties={"default-base-location": base_location},
            storage_config={
                "storageType": storage_type,
                "allowedLocations": allowed_locations or [base_location],
                **(extra_storage or {}),
            },
        )
        self.catalogs[name] = cat
        return cat

    async def get_catalog(self, name: str) -> PolarisCatalog:
        if name not in self.catalogs:
            raise PolarisNotFoundError(name)
        return self.catalogs[name]

    async def update_catalog_storage(self, catalog: PolarisCatalog, storage_config: dict) -> None:
        # Mirrors Polaris's optimistic concurrency: a stale version is refused.
        current = self.catalogs.get(catalog.name)
        if current is None:
            raise PolarisNotFoundError(catalog.name)
        if catalog.entity_version != current.entity_version:
            raise PolarisConflictError(f"stale entity version for {catalog.name}")
        self.storage_updates.append((catalog.name, storage_config))
        self.catalogs[catalog.name] = current.model_copy(
            update={
                "storage_config": storage_config,
                "entity_version": (current.entity_version or 0) + 1,
            }
        )

    async def catalog_exists(self, name: str) -> bool:
        return name in self.catalogs

    async def delete_catalog(self, name: str) -> None:
        if name not in self.catalogs:
            raise PolarisNotFoundError(name)
        # Real Polaris refuses to delete a catalog that still holds namespaces;
        # the caller must purge schemas/tables first.
        if any(c == name for (c, _) in self.schemas):
            raise PolarisError(f"catalog {name} is not empty")
        self.catalogs.pop(name, None)
        for key in [k for k in self.tables if k[0] == name]:
            self.tables.pop(key, None)

    async def ensure_catalog_access(self, catalog: str) -> None:
        # Grants are a real-Polaris concern; nothing to model in-memory.
        self.granted_catalogs.append(catalog)

    async def delete_catalog_access(self, catalog: str) -> None:
        # Mirrors the real client: roles are a Polaris concern. No-op here.
        return None

    # --- Workspace principals ---

    def _principal_call(self, name: str) -> None:
        self.principal_calls.append(name)
        if self.raise_on_principals is not None:
            raise self.raise_on_principals

    async def create_principal(self, name: str) -> tuple[str, str]:
        self._principal_call("create")
        await self.delete_principal(name)
        self.principals[name] = (uuid4().hex[:16], uuid4().hex)
        return self.principals[name]

    async def principal_client_id(self, name: str) -> str | None:
        self._principal_call("get")
        return self.principals[name][0] if name in self.principals else None

    async def delete_principal(self, name: str) -> None:
        self._principal_call("delete")
        self.principals.pop(name, None)
        self.agent_access = {(p, c) for p, c in self.agent_access if p != name}

    async def grant_agent_access(self, principal: str, catalog: str) -> None:
        self._principal_call("grant")
        if catalog not in self.catalogs:
            raise PolarisNotFoundError(catalog)
        self.agent_access.add((principal, catalog))

    async def revoke_agent_access(self, principal: str, catalog: str) -> None:
        self._principal_call("revoke")
        self.agent_access.discard((principal, catalog))

    # --- Namespaces ---

    async def create_schema(self, catalog: str, name: str) -> PolarisSchema:
        if self.fail_create_schema:
            raise PolarisError("simulated create_schema failure")
        if (catalog, name) in self.schemas:
            raise PolarisConflictError(f"schema {catalog}.{name} already exists")
        sc = PolarisSchema(name=name, catalog_name=catalog)
        self.schemas[(catalog, name)] = sc
        return sc

    async def delete_schema(self, catalog: str, name: str) -> None:
        if (catalog, name) not in self.schemas:
            raise PolarisNotFoundError(f"schema {catalog}.{name}")
        # Real Polaris refuses to delete a namespace that still holds anything.
        if any(key[:2] == (catalog, name) for key in (*self.tables, *self.views)):
            raise PolarisConflictError(f"Namespace {name} is not empty")
        self.schemas.pop((catalog, name), None)

    async def list_schemas(self, catalog: str) -> list[PolarisSchema]:
        if catalog in self.raise_on_list_schemas:
            raise self.raise_on_list_schemas[catalog]
        return [s for (c, _), s in self.schemas.items() if c == catalog]

    # --- Tables ---

    async def list_tables(self, catalog: str, schema: str) -> list[PolarisTable]:
        if self.raise_on_list_tables is not None:
            raise self.raise_on_list_tables
        # Iceberg REST list returns identifiers only (no columns).
        return [
            PolarisTable(name=t.name, catalog_name=catalog, schema_name=schema)
            for (c, s, _), t in self.tables.items()
            if c == catalog and s == schema
        ]

    async def get_table(self, catalog: str, schema: str, name: str) -> PolarisTable:
        key = (catalog, schema, name)
        if key not in self.tables:
            raise PolarisNotFoundError(f"{catalog}.{schema}.{name}")
        return self.tables[key]

    async def list_snapshots(self, catalog: str, schema: str, name: str) -> list[PolarisSnapshot]:
        key = (catalog, schema, name)
        if key not in self.tables:
            raise PolarisNotFoundError(f"{catalog}.{schema}.{name}")
        return self.snapshots.get(key, [])

    async def load_table_version(self, catalog: str, schema: str, name: str) -> PolarisTableVersion:
        self.version_loads += 1
        key = (catalog, schema, name)
        if key not in self.tables:
            raise PolarisNotFoundError(f"{catalog}.{schema}.{name}")
        return self.versions.get(
            key,
            PolarisTableVersion(
                table_uuid=f"uuid-{name}",
                snapshot_id=1,
                schema_id=0,
                metadata_location=f"s3://w/{name}/metadata/00001.metadata.json",
            ),
        )

    async def create_table(
        self,
        *,
        catalog: str,
        schema: str,
        name: str,
        columns: list[dict[str, Any]],
        comment: str | None = None,
    ) -> PolarisTable:
        if self.fail_create_table:
            raise PolarisError("simulated create_table failure")
        key = (catalog, schema, name)
        if key in self.tables:
            raise PolarisConflictError(f"table {catalog}.{schema}.{name} already exists")
        self.created_table_bodies.append(
            {"catalog": catalog, "schema": schema, "name": name, "columns": columns}
        )
        table = PolarisTable(
            name=name,
            catalog_name=catalog,
            schema_name=schema,
            table_id=str(uuid4()),
            storage_location=f"file:///w/{catalog}/{schema}/{name}/metadata/v1.json",
            columns=_columns_from_iceberg_schema({"fields": columns}),
            properties={},
        )
        self.tables[key] = table
        return table

    async def register_table(
        self, catalog: str, schema: str, name: str, metadata_location: str
    ) -> PolarisTable:
        key = (catalog, schema, name)
        if key in self.tables:
            raise PolarisConflictError(f"table {catalog}.{schema}.{name} already exists")
        table = PolarisTable(
            name=name,
            catalog_name=catalog,
            schema_name=schema,
            table_id=str(uuid4()),
            storage_location=metadata_location,
            properties={},
        )
        self.tables[key] = table
        return table

    async def load_table_with_credentials(
        self, catalog: str, schema: str, name: str
    ) -> dict[str, Any]:
        key = (catalog, schema, name)
        if key not in self.tables:
            raise PolarisNotFoundError(f"{catalog}.{schema}.{name}")
        location = f"s3://fake/{catalog}/{schema}/{name}"
        return {
            "metadata": {"location": location},
            "metadata-location": f"{location}/metadata/v1.metadata.json",
            "config": {"s3.access-key-id": "k", "s3.secret-access-key": "s"},
        }

    async def delete_table(
        self, catalog: str, schema: str, name: str, *, purge: bool = False
    ) -> None:
        key = (catalog, schema, name)
        if key not in self.tables:
            raise PolarisNotFoundError(f"{catalog}.{schema}.{name}")
        self.tables.pop(key, None)

    async def list_views(self, catalog: str, schema: str) -> list[str]:
        return [v for c, s, v in self.views if (c, s) == (catalog, schema)]

    async def get_view(self, catalog: str, schema: str, name: str) -> PolarisView:
        key = (catalog, schema, name)
        if key not in self.views:
            raise PolarisNotFoundError(f"{catalog}.{schema}.{name}")
        return PolarisView(
            name=name,
            catalog_name=catalog,
            schema_name=schema,
            table_id=f"view-{name}",
            view_definition=self.view_sql.get(key, "SELECT 1 AS one"),
        )

    async def delete_view(self, catalog: str, schema: str, name: str) -> None:
        if (catalog, schema, name) not in self.views:
            raise PolarisNotFoundError(f"{catalog}.{schema}.{name}")
        self.views.remove((catalog, schema, name))

    async def aclose(self) -> None:
        return None

    async def ping(self) -> None:
        return None
