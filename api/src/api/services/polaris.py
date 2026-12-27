"""Async Apache Polaris (Iceberg REST catalog) client.

Built directly on `httpx`. Polaris exposes two APIs we use:

- the Iceberg REST catalog at ``/api/catalog/v1`` (namespaces + tables),
  prefixed per-catalog (the catalog name is the REST ``prefix``), and
- the Polaris management API at ``/api/management/v1`` (catalogs).

Auth is OAuth2 client-credentials against ``/api/catalog/v1/oauth/tokens``;
the access token is cached and refreshed shortly before expiry.

Errors are raised as `PolarisError` subclasses; success returns a typed
pydantic model. Callers compose idempotency via `PolarisConflictError`.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any, Literal, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field

from api.metrics import record_polaris_request
from api.services.catalog_types import iceberg_type

logger = logging.getLogger(__name__)

# Scope requested for the service-principal token; PRINCIPAL_ROLE:ALL is the
# Polaris convention for "all roles assigned to this principal".
_TOKEN_SCOPE = "PRINCIPAL_ROLE:ALL"
# Refresh the cached token once its remaining lifetime drops below this.
_TOKEN_REFRESH_MARGIN_S = 60.0
# Tables whose last LoadTable ETag is remembered for `load_table_version`. Only a
# bound on memory: forgetting one costs a full response instead of a 304.
_VERSION_ETAG_ENTRIES = 4096
# Tries for one grant write that keeps losing Polaris's optimistic version check
# to concurrent grants on the same role.
_GRANT_ATTEMPTS = 3


# --- Exceptions ---


class PolarisError(Exception):
    """Base for all Polaris client errors."""


class PolarisBadRequestError(PolarisError):
    pass


class PolarisNotFoundError(PolarisError):
    pass


class PolarisConflictError(PolarisError):
    pass


class PolarisServerError(PolarisError):
    pass


# --- Response models ---


class _PolarisModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class PolarisColumn(_PolarisModel):
    name: str
    # Iceberg type string, e.g. "int", "long", "decimal(10,2)".
    type_text: str
    # Upper-cased base type for display parity with the old UC shape.
    type_name: str
    position: int
    nullable: bool = True
    # DuckDB's name for it (`services.catalog_types`), nested types included.
    duckdb_type: str | None = None
    # The field's ``doc`` in the Iceberg schema: what whoever made the table said
    # the column holds. Absent where nobody wrote one.
    description: str | None = None


class PolarisCatalog(_PolarisModel):
    name: str
    # Populated by get_catalog; create_catalog returns the name only. entity_version
    # is Polaris's optimistic-concurrency token — an update carrying a stale one is
    # refused with 409.
    entity_version: int | None = None
    properties: dict[str, Any] = {}
    storage_config: dict[str, Any] = {}


class PolarisSchema(_PolarisModel):
    name: str
    catalog_name: str


class PolarisTable(_PolarisModel):
    name: str
    catalog_name: str
    schema_name: str
    table_id: str | None = None
    table_type: Literal["MANAGED", "EXTERNAL"] = "MANAGED"
    data_source_format: str = "ICEBERG"
    storage_location: str | None = None
    columns: list[PolarisColumn] = Field(default_factory=list)
    properties: dict[str, str] | None = None
    comment: str | None = None
    # Iceberg table-format version, from the REST LoadTableResult metadata.
    format_version: int | None = None
    # The current snapshot's raw summary dict (e.g. "total-records"), read
    # from the same LoadTableResult payload already fetched for this table —
    # no extra request. None for a table with no snapshots yet.
    current_snapshot_summary: dict[str, str] | None = None
    # When the table's metadata last changed, by any engine: Iceberg's
    # `last-updated-ms`.
    last_modified: datetime | None = None


class PolarisView(_PolarisModel):
    name: str
    catalog_name: str
    schema_name: str
    table_id: str | None = None
    table_type: Literal["VIEW"] = "VIEW"
    properties: dict[str, str] | None = None
    view_definition: str | None = None
    comment: str | None = None
    # The first and the current version's `timestamp-ms`.
    created: datetime | None = None
    last_modified: datetime | None = None


class PolarisTableVersion(_PolarisModel):
    """The parts of a table's metadata that say which data a reader sees.

    Read with ``snapshots=refs`` and an ETag, so checking an unchanged table costs
    a 304 and no metadata payload."""

    table_uuid: str | None = None
    snapshot_id: int | None = None
    schema_id: int | None = None
    metadata_location: str | None = None


class PolarisSnapshot(_PolarisModel):
    """One Iceberg snapshot, read live from the LoadTableResult metadata.

    Ids stay as ints here (64-bit Iceberg snapshot ids); the API layer
    stringifies them for JS safety. `summary` is the raw Iceberg snapshot
    summary (operation + per-commit metrics)."""

    snapshot_id: int
    parent_snapshot_id: int | None = None
    timestamp_ms: int
    operation: str | None = None
    summary: dict[str, str] = Field(default_factory=dict)
    schema_id: int | None = None
    is_current: bool = False


def _from_epoch_ms(value: object) -> datetime | None:
    return datetime.fromtimestamp(value / 1000, tz=UTC) if isinstance(value, int) else None


# Iceberg primitive type string -> upper-cased display base.
def _iceberg_type_name(type_text: str) -> str:
    base = type_text.split("(", 1)[0]
    return base.upper()


def _columns_from_iceberg_schema(schema: dict[str, Any]) -> list[PolarisColumn]:
    """Map an Iceberg table schema's fields to display columns."""
    cols: list[PolarisColumn] = []
    for position, field in enumerate(schema.get("fields") or []):
        raw_type = type_text = field.get("type")
        # Only flat/primitive types are produced by DuckHaven's create-table
        # dialog; nested types (struct/list/map) arrive as dicts — stringify.
        if not isinstance(type_text, str):
            type_text = str(type_text)
        cols.append(
            PolarisColumn(
                name=field["name"],
                type_text=type_text,
                type_name=_iceberg_type_name(type_text),
                position=position,
                nullable=not field.get("required", False),
                duckdb_type=iceberg_type(raw_type),
                description=field.get("doc") or None,
            )
        )
    return cols


# --- Client ---


def _role_names(body: dict[str, Any] | None) -> set[str]:
    return {r["name"] for r in (body or {}).get("roles", [])}


class PolarisClient:
    """Async Polaris (Iceberg REST + management) client.

    Holds a single `httpx.AsyncClient` whose connection pool is reused
    across the api process. Close via `aclose()` on shutdown.
    """

    CATALOG_PATH = "/api/catalog/v1"
    MGMT_PATH = "/api/management/v1"

    def __init__(
        self,
        base_url: str,
        *,
        realm: str,
        client_id: str,
        client_secret: str,
        principal: str | None = None,
        timeout_s: float = 10.0,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._realm = realm
        self._client_id = client_id
        self._client_secret = client_secret
        # The Polaris principal these credentials authenticate as; used as the
        # grantee when wiring catalog data access. Defaults to the client id
        # (true for the bootstrap `root` principal).
        self._principal = principal or client_id
        self._http = http or httpx.AsyncClient(
            base_url=base_url,
            timeout=timeout_s,
            headers={"Polaris-Realm": realm},
        )
        self._token: str | None = None
        self._token_expiry: float = 0.0
        self._token_lock = asyncio.Lock()
        self._version_etags: OrderedDict[tuple[str, str, str], tuple[str, PolarisTableVersion]] = (
            OrderedDict()
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _send(self, operation: str, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Issue a request, re-minting the token and replaying it once on a 401.

        A cached token can outlive its real (wall-clock) lifetime across a host
        suspend/resume: `time.monotonic()` pauses while the machine is suspended,
        so our refresh timer still considers the token fresh, but its JWT `exp`
        has passed and Polaris answers 401. Reactively drop the token, mint a new
        one, and replay the request once. The token mint itself (`get_token`)
        bypasses this so it cannot recurse.
        """
        resp = await self._send_once(operation, method, url, **kwargs)
        auth = (kwargs.get("headers") or {}).get("Authorization")
        if resp.status_code == 401 and operation != "get_token" and auth:
            stale = auth.removeprefix("Bearer ").strip()
            token = await self._access_token(stale_token=stale)
            if f"Bearer {token}" != auth:
                headers = {**kwargs["headers"], "Authorization": f"Bearer {token}"}
                resp = await self._send_once(
                    operation, method, url, **{**kwargs, "headers": headers}
                )
        return resp

    async def _send_once(
        self, operation: str, method: str, url: str, **kwargs: Any
    ) -> httpx.Response:
        """Issue a single HTTP request and record its outcome + latency for metrics.

        ``operation`` is a stable, low-cardinality name (not the URL, which
        carries catalog/table names). ``status`` is the HTTP status code, or
        ``error`` when the request never produced a response (timeout/connection).
        """
        start = time.perf_counter()
        try:
            resp = await self._http.request(method, url, **kwargs)
        except Exception:
            record_polaris_request(operation, "error", time.perf_counter() - start)
            raise
        record_polaris_request(operation, str(resp.status_code), time.perf_counter() - start)
        return resp

    async def ping(self) -> None:
        """Readiness check: confirm Polaris is reachable and our client
        credentials still mint a token. The token is cached, so this is cheap to
        call on every readiness probe."""
        await self._access_token()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # --- Auth ---

    async def _access_token(self, *, stale_token: str | None = None) -> str:
        """Return a valid bearer token, minting one when the cache is empty or
        stale.

        ``stale_token`` is supplied by the 401-retry path — the token Polaris just
        rejected. If the cache already holds a *different* token, a concurrent
        caller re-minted first and we reuse that; otherwise we force a re-mint
        even though the monotonic refresh timer still considers it fresh.
        """
        async with self._token_lock:
            if stale_token is not None and self._token not in (None, stale_token):
                return self._token
            force = stale_token is not None
            if not force and self._token is not None and time.monotonic() < self._token_expiry:
                return self._token
            resp = await self._send_once(
                "get_token",
                "POST",
                f"{self.CATALOG_PATH}/oauth/tokens",
                data={
                    "grant_type": "client_credentials",
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "scope": _TOKEN_SCOPE,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            self._raise_for_status(resp)
            body = resp.json()
            self._token = body["access_token"]
            expires_in = float(body.get("expires_in", 3600))
            self._token_expiry = time.monotonic() + max(0.0, expires_in - _TOKEN_REFRESH_MARGIN_S)
            return self._token

    async def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {await self._access_token()}"}

    @staticmethod
    def _raise_for_status(resp: httpx.Response) -> None:
        if resp.is_success:
            return
        try:
            body = resp.json()
            detail = (body.get("error") or {}).get("message") or body.get("message") or resp.text
        except Exception:  # noqa: BLE001 - any decode error -> use raw body
            detail = resp.text
        if resp.status_code == 404:
            raise PolarisNotFoundError(detail)
        if resp.status_code == 409:
            raise PolarisConflictError(detail)
        if 400 <= resp.status_code < 500:
            raise PolarisBadRequestError(detail)
        raise PolarisServerError(detail)

    # --- Catalogs (management API) ---

    async def create_catalog(
        self,
        name: str,
        *,
        storage_type: str,
        base_location: str,
        allowed_locations: list[str] | None = None,
        extra_storage: dict[str, Any] | None = None,
    ) -> PolarisCatalog:
        """Create an INTERNAL catalog bound to a storage config.

        `storage_type` is the Polaris value (FILE / S3 / GCS / AZURE);
        `base_location` is the catalog's default base location (a file:// or
        cloud URI). `extra_storage` carries backend-specific keys (region,
        roleArn, tenantId, …) merged into `storageConfigInfo`.
        """
        storage_config: dict[str, Any] = {
            "storageType": storage_type,
            "allowedLocations": allowed_locations or [base_location],
            **(extra_storage or {}),
        }
        body = {
            "catalog": {
                "name": name,
                "type": "INTERNAL",
                "readOnly": False,
                "properties": {
                    "default-base-location": base_location,
                    # DuckHaven owns its catalogs: allow DROP ... PURGE so dropping
                    # a table reclaims its data files (default-off feature flag).
                    "polaris.config.drop-with-purge.enabled": "true",
                },
                "storageConfigInfo": storage_config,
            }
        }
        resp = await self._send(
            "create_catalog",
            "POST",
            f"{self.MGMT_PATH}/catalogs",
            json=body,
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)
        return PolarisCatalog(name=name)

    async def get_catalog(self, name: str) -> PolarisCatalog:
        resp = await self._send(
            "get_catalog",
            "GET",
            f"{self.MGMT_PATH}/catalogs/{name}",
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)
        body = resp.json()
        # Management API returns the catalog object directly.
        return PolarisCatalog(
            name=body.get("name", name),
            entity_version=body.get("entityVersion"),
            properties=body.get("properties") or {},
            storage_config=body.get("storageConfigInfo") or {},
        )

    async def update_catalog_storage(
        self, catalog: PolarisCatalog, storage_config: dict[str, Any]
    ) -> None:
        """Replace an existing catalog's ``storageConfigInfo``.

        ``properties`` must be echoed back: Polaris *replaces* rather than merges
        them, so omitting the key silently drops `default-base-location` and the
        drop-with-purge flag. ``currentEntityVersion`` is optimistic concurrency —
        a stale value is refused with 409 rather than clobbering a concurrent edit.
        """
        body = {
            "currentEntityVersion": catalog.entity_version,
            "properties": catalog.properties,
            "storageConfigInfo": storage_config,
        }
        resp = await self._send(
            "update_catalog",
            "PUT",
            f"{self.MGMT_PATH}/catalogs/{catalog.name}",
            json=body,
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)

    async def catalog_exists(self, name: str) -> bool:
        try:
            await self.get_catalog(name)
            return True
        except PolarisNotFoundError:
            return False

    async def delete_catalog(self, name: str) -> None:
        resp = await self._send(
            "delete_catalog",
            "DELETE",
            f"{self.MGMT_PATH}/catalogs/{name}",
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)

    # --- Access / grants ---

    _RW_CATALOG_ROLE = "duckhaven_rw"
    _PRINCIPAL_ROLE = "duckhaven"

    # What a workspace's agents get in each of its catalogs.
    _AGENT_CATALOG_ROLE = "duckhaven_agent"
    _AGENT_PRIVILEGES = ("CATALOG_MANAGE_CONTENT",)

    async def delete_catalog_access(self, catalog: str) -> None:
        """Remove the catalog roles DuckHaven created.

        Polaris refuses to drop a catalog that still holds non-default catalog
        roles, so the roles must go before ``delete_catalog``. Idempotent: a
        missing role (already removed, or a never-granted catalog) is success.
        """
        for role in (self._RW_CATALOG_ROLE, self._AGENT_CATALOG_ROLE):
            await self._mgmt_delete(
                "delete_catalog_access", f"/catalogs/{catalog}/catalog-roles/{role}"
            )

    # Catalog-level privileges granted to the RW role so the service principal
    # fully owns each DuckHaven catalog: manage content (tables/namespaces +
    # data), metadata, and access (grants).
    _CATALOG_PRIVILEGES = (
        "CATALOG_MANAGE_CONTENT",
        "CATALOG_MANAGE_METADATA",
        "CATALOG_MANAGE_ACCESS",
    )

    async def ensure_catalog_access(self, catalog: str) -> None:
        """Grant the service principal full ownership of a catalog, so the API can
        manage it and its tables.

        Wires the full catalog-management privilege set to a catalog role, binds
        it through a principal role to the service principal. Without this,
        Polaris returns 403 on loadTable even though catalog/table creation succeeds.
        """
        op, prole = "ensure_catalog_access", self._PRINCIPAL_ROLE
        _, assigned = await asyncio.gather(
            self._grant_catalog(
                op, catalog, self._RW_CATALOG_ROLE, self._CATALOG_PRIVILEGES, prole
            ),
            self._mgmt_get(op, f"/principals/{self._principal}/principal-roles"),
        )
        if prole not in _role_names(assigned):
            await self._mgmt_put(
                op,
                f"/principals/{self._principal}/principal-roles",
                {"principalRole": {"name": prole}},
            )

    async def create_principal(self, name: str) -> tuple[str, str]:
        """A principal holding a role of its own name, and its client id and secret.

        Polaris shows a secret once, so a principal that already exists is replaced.
        """
        op = "create_principal"
        await self.delete_principal(name)
        resp = await self._send(
            op,
            "POST",
            f"{self.MGMT_PATH}/principals",
            json={"principal": {"name": name}},
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)
        await self._mgmt_create(op, "/principal-roles", {"principalRole": {"name": name}})
        await self._mgmt_put(
            op, f"/principals/{name}/principal-roles", {"principalRole": {"name": name}}
        )
        credentials = resp.json()["credentials"]
        return credentials["clientId"], credentials["clientSecret"]

    async def principal_client_id(self, name: str) -> str | None:
        """The client id a principal signs in with, or None when it does not exist."""
        principal = await self._mgmt_get("get_principal", f"/principals/{name}")
        return principal["clientId"] if principal is not None else None

    async def delete_principal(self, name: str) -> None:
        """Remove a principal and its role. Its tokens stop working at once."""
        await self._mgmt_delete("delete_principal", f"/principals/{name}")
        await self._mgmt_delete("delete_principal", f"/principal-roles/{name}")

    async def grant_agent_access(self, principal: str, catalog: str) -> None:
        """Let a principal read and change a catalog's schemas, tables and views."""
        await self._grant_catalog(
            "grant_agent_access",
            catalog,
            self._AGENT_CATALOG_ROLE,
            self._AGENT_PRIVILEGES,
            principal,
        )

    async def revoke_agent_access(self, principal: str, catalog: str) -> None:
        """Undo ``grant_agent_access``. Polaris applies it to tokens already issued."""
        await self._mgmt_delete(
            "revoke_agent_access",
            f"/principal-roles/{principal}/catalog-roles/{catalog}/{self._AGENT_CATALOG_ROLE}",
        )

    async def _grant_catalog(
        self,
        op: str,
        catalog: str,
        role: str,
        privileges: tuple[str, ...],
        principal_role: str,
    ) -> None:
        """Give ``principal_role`` the ``privileges`` on a catalog, through ``role``.

        Reads the current grants first and writes only what is missing. Polaris
        answers a repeated grant with 201 but still bumps the grant-records
        version of both entities under optimistic concurrency, so re-granting on
        every browse made concurrent browses fail each other.
        """
        grants, bound = await asyncio.gather(
            self._mgmt_get(op, f"/catalogs/{catalog}/catalog-roles/{role}/grants"),
            self._mgmt_get(op, f"/principal-roles/{principal_role}/catalog-roles/{catalog}"),
        )
        if grants is None:
            await self._mgmt_create(
                op, f"/catalogs/{catalog}/catalog-roles", {"catalogRole": {"name": role}}
            )
        held = {
            g["privilege"] for g in (grants or {}).get("grants", []) if g.get("type") == "catalog"
        }
        for privilege in privileges:
            if privilege not in held:
                await self._mgmt_put(
                    op,
                    f"/catalogs/{catalog}/catalog-roles/{role}/grants",
                    {"grant": {"type": "catalog", "privilege": privilege}},
                )
        if bound is None:
            await self._mgmt_create(
                op, "/principal-roles", {"principalRole": {"name": principal_role}}
            )
        if role not in _role_names(bound):
            await self._mgmt_put(
                op,
                f"/principal-roles/{principal_role}/catalog-roles/{catalog}",
                {"catalogRole": {"name": role}},
            )

    async def _mgmt_get(self, op: str, path: str) -> dict[str, Any] | None:
        """The response body, or None when what ``path`` names does not exist."""
        resp = await self._send(
            op, "GET", f"{self.MGMT_PATH}{path}", headers=await self._auth_headers()
        )
        try:
            self._raise_for_status(resp)
        except PolarisNotFoundError:
            return None
        return resp.json()

    async def _mgmt_create(self, op: str, path: str, body: dict[str, Any]) -> None:
        """POST; something that already exists is success."""
        resp = await self._send(
            op, "POST", f"{self.MGMT_PATH}{path}", json=body, headers=await self._auth_headers()
        )
        try:
            self._raise_for_status(resp)
        except PolarisConflictError:
            pass

    async def _mgmt_put(self, op: str, path: str, body: dict[str, Any]) -> None:
        for attempt in range(_GRANT_ATTEMPTS):
            try:
                self._raise_for_status(
                    await self._send(
                        op,
                        "PUT",
                        f"{self.MGMT_PATH}{path}",
                        json=body,
                        headers=await self._auth_headers(),
                    )
                )
                return
            except PolarisServerError as exc:
                # Older Polaris answers a grant that already exists with a 500
                # carrying a Postgres duplicate-key body, not a 409.
                if "duplicate key" in str(exc):
                    return
                # A concurrent grant to the same role lost the optimistic
                # version check. A grant is an upsert, so it is safe to repeat.
                if "concurrently modified" not in str(exc) or attempt + 1 == _GRANT_ATTEMPTS:
                    raise
                await asyncio.sleep(random.uniform(0.05, 0.2))

    async def _mgmt_delete(self, op: str, path: str) -> None:
        """DELETE; something already gone is success."""
        resp = await self._send(
            op, "DELETE", f"{self.MGMT_PATH}{path}", headers=await self._auth_headers()
        )
        try:
            self._raise_for_status(resp)
        except PolarisNotFoundError:
            pass

    # --- Namespaces (Iceberg REST) ---

    async def create_schema(self, catalog: str, name: str) -> PolarisSchema:
        resp = await self._send(
            "create_schema",
            "POST",
            f"{self.CATALOG_PATH}/{catalog}/namespaces",
            json={"namespace": [name], "properties": {}},
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)
        return PolarisSchema(name=name, catalog_name=catalog)

    async def delete_schema(self, catalog: str, name: str) -> None:
        resp = await self._send(
            "delete_schema",
            "DELETE",
            f"{self.CATALOG_PATH}/{catalog}/namespaces/{name}",
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)

    async def list_schemas(self, catalog: str) -> list[PolarisSchema]:
        resp = await self._send(
            "list_schemas",
            "GET",
            f"{self.CATALOG_PATH}/{catalog}/namespaces",
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)
        namespaces = resp.json().get("namespaces") or []
        # Each namespace is a list of levels; DuckHaven uses single-level names.
        return [
            PolarisSchema(name=ns[0], catalog_name=catalog)
            for ns in namespaces
            if isinstance(ns, list) and ns
        ]

    # --- Tables (Iceberg REST) ---

    async def list_tables(self, catalog: str, schema: str) -> list[PolarisTable]:
        """List tables in a namespace. Iceberg REST returns identifiers only
        (no schema), so columns are empty here — use `get_table` for detail."""
        resp = await self._send(
            "list_tables",
            "GET",
            f"{self.CATALOG_PATH}/{catalog}/namespaces/{schema}/tables",
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)
        identifiers = resp.json().get("identifiers") or []
        return [
            PolarisTable(name=ident["name"], catalog_name=catalog, schema_name=schema)
            for ident in identifiers
        ]

    async def get_table(self, catalog: str, schema: str, name: str) -> PolarisTable:
        resp = await self._send(
            "get_table",
            "GET",
            f"{self.CATALOG_PATH}/{catalog}/namespaces/{schema}/tables/{name}",
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)
        return self._table_from_load_result(resp.json(), catalog, schema, name)

    async def load_table_with_credentials(
        self, catalog: str, schema: str, name: str
    ) -> dict[str, Any]:
        """Load a table requesting vended credentials.

        Sends the Iceberg REST access-delegation header so Polaris returns
        short-lived, scoped storage credentials in the result's ``config`` map
        (the same path agents use). Returns the raw LoadTableResult so callers
        can read both ``config`` (creds) and ``metadata.location``."""
        resp = await self._send(
            "load_table_with_credentials",
            "GET",
            f"{self.CATALOG_PATH}/{catalog}/namespaces/{schema}/tables/{name}",
            headers={
                **await self._auth_headers(),
                "X-Iceberg-Access-Delegation": "vended-credentials",
            },
        )
        self._raise_for_status(resp)
        return resp.json()

    async def load_table_version(self, catalog: str, schema: str, name: str) -> PolarisTableVersion:
        """Which snapshot and schema a reader of this table sees right now.

        Asks for referenced snapshots only and sends the ETag of the last answer,
        so an unchanged table is a 304 with no body (Polaris supports conditional
        loads since 1.0). The ETag is the same whichever ``snapshots`` mode is
        asked for, so the remembered answer must only ever come from this method.
        """
        key = (catalog, schema, name)
        remembered = self._version_etags.get(key)
        headers = await self._auth_headers()
        if remembered is not None:
            headers["If-None-Match"] = remembered[0]
        resp = await self._send(
            "load_table_version",
            "GET",
            f"{self.CATALOG_PATH}/{catalog}/namespaces/{schema}/tables/{name}",
            params={"snapshots": "refs"},
            headers=headers,
        )
        if resp.status_code == 304 and remembered is not None:
            self._version_etags.move_to_end(key)
            return remembered[1]
        if not resp.is_success:
            self._version_etags.pop(key, None)
        self._raise_for_status(resp)
        body = resp.json()
        metadata = body.get("metadata") or {}
        version = PolarisTableVersion(
            table_uuid=metadata.get("table-uuid"),
            snapshot_id=metadata.get("current-snapshot-id"),
            schema_id=metadata.get("current-schema-id"),
            metadata_location=body.get("metadata-location"),
        )
        if etag := resp.headers.get("etag"):
            self._version_etags[key] = (etag, version)
            self._version_etags.move_to_end(key)
            while len(self._version_etags) > _VERSION_ETAG_ENTRIES:
                self._version_etags.popitem(last=False)
        return version

    async def list_snapshots(self, catalog: str, schema: str, name: str) -> list[PolarisSnapshot]:
        """Snapshot history for a table, newest first.

        Reuses the same LoadTableResult GET as `get_table` — the snapshot log
        is already part of the table metadata, so this is a metadata read with
        no table scan. Never persisted (read on demand)."""
        resp = await self._send(
            "list_snapshots",
            "GET",
            f"{self.CATALOG_PATH}/{catalog}/namespaces/{schema}/tables/{name}",
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)
        return self._snapshots_from_load_result(resp.json())

    async def create_table(
        self,
        *,
        catalog: str,
        schema: str,
        name: str,
        columns: list[dict[str, Any]],
        comment: str | None = None,
    ) -> PolarisTable:
        """Create an Iceberg table. `columns` are Iceberg schema fields
        (`{id, name, required, type}`); Polaris writes the initial metadata
        and places the table under the catalog's base location."""
        body: dict[str, Any] = {
            "name": name,
            "schema": {"type": "struct", "schema-id": 0, "fields": columns},
        }
        if comment:
            body["properties"] = {"comment": comment}
        resp = await self._send(
            "create_table",
            "POST",
            f"{self.CATALOG_PATH}/{catalog}/namespaces/{schema}/tables",
            json=body,
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)
        return self._table_from_load_result(resp.json(), catalog, schema, name)

    async def register_table(
        self, catalog: str, schema: str, name: str, metadata_location: str
    ) -> PolarisTable:
        """Adopt an existing Iceberg metadata.json as a new table (Iceberg REST
        ``registerTable``). Used by storage migration to point a freshly-copied,
        path-rewritten metadata file into the shadow catalog without rewriting any
        data. The namespace must already exist; the table must not."""
        resp = await self._send(
            "register_table",
            "POST",
            f"{self.CATALOG_PATH}/{catalog}/namespaces/{schema}/register",
            json={"name": name, "metadata-location": metadata_location},
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)
        return self._table_from_load_result(resp.json(), catalog, schema, name)

    async def delete_table(
        self, catalog: str, schema: str, name: str, *, purge: bool = False
    ) -> None:
        # Default is the Iceberg REST behaviour (drop metadata only). DuckHaven's
        # own drop paths pass purge=True against fully-owned catalogs, which
        # enable DROP_WITH_PURGE_ENABLED and grant CATALOG_MANAGE_CONTENT
        # (i.e. TABLE_WRITE_DATA) so purge is authorized and reclaims data files.
        resp = await self._send(
            "delete_table",
            "DELETE",
            f"{self.CATALOG_PATH}/{catalog}/namespaces/{schema}/tables/{name}",
            params={"purgeRequested": "true"} if purge else None,
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)

    # --- Views (Iceberg REST) ---

    async def list_views(self, catalog: str, schema: str) -> list[str]:
        """The names of a namespace's views, which ``list_tables`` does not include."""
        resp = await self._send(
            "list_views",
            "GET",
            f"{self.CATALOG_PATH}/{catalog}/namespaces/{schema}/views",
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)
        return [ident["name"] for ident in resp.json().get("identifiers") or []]

    async def get_view(self, catalog: str, schema: str, name: str) -> PolarisView:
        """A view and the SQL of its current version, preferring DuckDB's dialect.

        The stored column schema is ignored: it is fixed when the view is created
        and goes stale when a table it reads is altered."""
        resp = await self._send(
            "get_view",
            "GET",
            f"{self.CATALOG_PATH}/{catalog}/namespaces/{schema}/views/{name}",
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)
        metadata = resp.json().get("metadata") or {}
        current = next(
            (
                v
                for v in metadata.get("versions") or []
                if v.get("version-id") == metadata.get("current-version-id")
            ),
            {},
        )
        sql = [r for r in current.get("representations") or [] if r.get("type") == "sql"]
        representation = next((r for r in sql if r.get("dialect") == "duckdb"), None)
        representation = representation or (sql[0] if sql else {})
        properties = metadata.get("properties") or {}
        written = [
            v["timestamp-ms"]
            for v in metadata.get("versions") or []
            if isinstance(v.get("timestamp-ms"), int)
        ]
        return PolarisView(
            name=name,
            catalog_name=catalog,
            schema_name=schema,
            table_id=metadata.get("view-uuid"),
            properties=properties,
            view_definition=representation.get("sql"),
            comment=properties.get("comment"),
            created=_from_epoch_ms(min(written)) if written else None,
            last_modified=_from_epoch_ms(current.get("timestamp-ms")),
        )

    async def delete_view(self, catalog: str, schema: str, name: str) -> None:
        resp = await self._send(
            "delete_view",
            "DELETE",
            f"{self.CATALOG_PATH}/{catalog}/namespaces/{schema}/views/{name}",
            headers=await self._auth_headers(),
        )
        self._raise_for_status(resp)

    @staticmethod
    def _table_from_load_result(
        body: dict[str, Any], catalog: str, schema: str, name: str
    ) -> PolarisTable:
        """Map an Iceberg REST LoadTableResult to a PolarisTable."""
        metadata = body.get("metadata") or {}
        # Resolve the current schema from schemas[]/current-schema-id, falling
        # back to a top-level "schema" if present.
        current_id = metadata.get("current-schema-id")
        table_schema: dict[str, Any] = {}
        for s in metadata.get("schemas") or []:
            if s.get("schema-id") == current_id:
                table_schema = s
                break
        if not table_schema:
            table_schema = metadata.get("schema") or (metadata.get("schemas") or [{}])[0]
        # The current snapshot's summary (has "total-records" etc.) — a free
        # row-count estimate with no table scan, straight from this same
        # payload's snapshot log.
        current_snapshot_id = metadata.get("current-snapshot-id")
        current_snapshot_summary: dict[str, str] | None = None
        if current_snapshot_id is not None:
            for snap in metadata.get("snapshots") or []:
                if snap.get("snapshot-id") == current_snapshot_id:
                    current_snapshot_summary = snap.get("summary") or {}
                    break
        return PolarisTable(
            name=name,
            catalog_name=catalog,
            schema_name=schema,
            table_id=metadata.get("table-uuid"),
            storage_location=body.get("metadata-location") or metadata.get("location"),
            columns=_columns_from_iceberg_schema(table_schema),
            properties=metadata.get("properties") or {},
            comment=(metadata.get("properties") or {}).get("comment"),
            format_version=metadata.get("format-version"),
            current_snapshot_summary=current_snapshot_summary,
            last_modified=_from_epoch_ms(metadata.get("last-updated-ms")),
        )

    @staticmethod
    def _snapshots_from_load_result(body: dict[str, Any]) -> list[PolarisSnapshot]:
        """Map an Iceberg REST LoadTableResult's snapshot log to snapshots,
        newest first. A table with no snapshots yields an empty list."""
        metadata = body.get("metadata") or {}
        current_id = metadata.get("current-snapshot-id")
        snapshots = [
            PolarisSnapshot(
                snapshot_id=snap["snapshot-id"],
                parent_snapshot_id=snap.get("parent-snapshot-id"),
                timestamp_ms=snap["timestamp-ms"],
                operation=(snap.get("summary") or {}).get("operation"),
                summary=snap.get("summary") or {},
                schema_id=snap.get("schema-id"),
                is_current=snap["snapshot-id"] == current_id,
            )
            for snap in metadata.get("snapshots") or []
        ]
        snapshots.sort(key=lambda s: s.timestamp_ms, reverse=True)
        return snapshots
