"""Unit tests for `api.services.polaris.PolarisClient`.

Uses respx to mock the underlying httpx transport. Every authenticated
call first exchanges an OAuth2 token, so each test mocks the token
endpoint. Covers the happy path for the methods production code calls,
plus the status-code dispatch (404 → NotFound, 409 → Conflict, other 4xx
→ BadRequest, 5xx → ServerError).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest
import respx

from api.services.polaris import (
    PolarisBadRequestError,
    PolarisClient,
    PolarisConflictError,
    PolarisNotFoundError,
    PolarisServerError,
)

BASE = "http://polaris.test"
CAT = f"{BASE}/api/catalog/v1"
MGMT = f"{BASE}/api/management/v1"


@pytest.fixture
async def polaris() -> PolarisClient:
    return PolarisClient(
        base_url=BASE,
        realm="POLARIS",
        client_id="root",
        client_secret="s3cr3t",
        timeout_s=1.0,
    )


def _mock_token() -> None:
    respx.post(f"{CAT}/oauth/tokens").mock(
        return_value=httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
    )


@respx.mock
async def test_token_is_cached_and_sent(polaris: PolarisClient) -> None:
    token_route = respx.post(f"{CAT}/oauth/tokens").mock(
        return_value=httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
    )
    cat_route = respx.get(f"{MGMT}/catalogs/ws_alpha").mock(
        return_value=httpx.Response(200, json={"name": "ws_alpha"})
    )
    await polaris.get_catalog("ws_alpha")
    await polaris.get_catalog("ws_alpha")
    # Token fetched once, reused for both calls; Bearer header attached.
    assert token_route.call_count == 1
    assert cat_route.calls.last.request.headers["Authorization"] == "Bearer tok"


@respx.mock
async def test_create_catalog_sends_storage_config(polaris: PolarisClient) -> None:
    _mock_token()
    route = respx.post(f"{MGMT}/catalogs").mock(return_value=httpx.Response(201))
    cat = await polaris.create_catalog(
        "ws_alpha",
        storage_type="S3",
        base_location="s3://warehouse/ws_alpha",
        extra_storage={"endpoint": "http://objectstore:9000", "pathStyleAccess": True},
    )
    assert cat.name == "ws_alpha"
    sent = route.calls.last.request.content
    assert b'"storageType":"S3"' in sent.replace(b" ", b"")
    assert b"s3://warehouse/ws_alpha" in sent
    assert b"http://objectstore:9000" in sent
    # Catalogs are created DuckHaven-owned with drop-with-purge enabled.
    assert b"polaris.config.drop-with-purge.enabled" in sent


_GRANTS = f"{MGMT}/catalogs/ws_alpha/catalog-roles/duckhaven_rw/grants"
_ROLE_BIND = f"{MGMT}/principal-roles/duckhaven/catalog-roles/ws_alpha"
_PRINCIPAL_BIND = f"{MGMT}/principals/root/principal-roles"
_ALL_PRIVILEGES = ("CATALOG_MANAGE_CONTENT", "CATALOG_MANAGE_METADATA", "CATALOG_MANAGE_ACCESS")

# Polaris returns this (wrapped) Postgres error body, with HTTP 500, when a
# grant_records row already exists — on versions before 1.7.0.
_DUP_KEY_BODY = (
    "Failed to write to grant records due to Failed due to 'ERROR: duplicate key "
    "value violates unique constraint \"grant_records_pkey\" ...' (sql-state '23505')"
)


def _error(status: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message, "code": status}})


def _concurrently_modified() -> httpx.Response:
    return _error(
        500,
        "Entity 'duckhaven_rw' id '1' concurrently modified; "
        "expected entity_version=1, grant_records_version=7",
    )


def _roles(*names: str) -> httpx.Response:
    return httpx.Response(200, json={"roles": [{"name": n} for n in names]})


def _mock_access(
    *,
    catalog_role: bool = True,
    privileges: tuple[str, ...] = _ALL_PRIVILEGES,
    principal_role: bool = True,
    bound: bool = True,
    assigned: bool = True,
) -> dict[str, respx.Route]:
    """Mock ensure_catalog_access's three reads with the given Polaris state and
    every write as 2xx. Returns the write routes, by name."""
    grants = {"grants": [{"type": "catalog", "privilege": p} for p in privileges]}
    respx.get(_GRANTS).mock(
        return_value=httpx.Response(200, json=grants)
        if catalog_role
        else _error(404, "CatalogRole does not exist: duckhaven_rw")
    )
    respx.get(_ROLE_BIND).mock(
        return_value=_roles(*(["duckhaven_rw"] if bound else []))
        if principal_role
        else _error(404, "TopLevelEntity of type PRINCIPAL_ROLE does not exist: duckhaven")
    )
    respx.get(_PRINCIPAL_BIND).mock(
        return_value=_roles("service_admin", *(["duckhaven"] if assigned else []))
    )
    return {
        "create_role": respx.post(f"{MGMT}/catalogs/ws_alpha/catalog-roles").mock(
            return_value=httpx.Response(201)
        ),
        "create_principal_role": respx.post(f"{MGMT}/principal-roles").mock(
            return_value=httpx.Response(201)
        ),
        "grant": respx.put(_GRANTS).mock(return_value=httpx.Response(201)),
        "bind": respx.put(_ROLE_BIND).mock(return_value=httpx.Response(201)),
        "assign": respx.put(_PRINCIPAL_BIND).mock(return_value=httpx.Response(201)),
    }


@pytest.fixture
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("api.services.polaris.random.uniform", lambda _a, _b: 0)


@respx.mock
async def test_ensure_catalog_access_grants_full_ownership(polaris: PolarisClient) -> None:
    """On a catalog with no access wired, ensure_catalog_access creates both roles,
    grants the full catalog-management privilege set and binds the RW role to the
    service principal."""
    _mock_token()
    writes = _mock_access(
        catalog_role=False, privileges=(), principal_role=False, bound=False, assigned=False
    )

    await polaris.ensure_catalog_access("ws_alpha")

    granted = {
        json.loads(call.request.content)["grant"]["privilege"] for call in writes["grant"].calls
    }
    assert granted == set(_ALL_PRIVILEGES)
    for name in ("create_role", "create_principal_role", "bind", "assign"):
        assert writes[name].call_count == 1, name


@respx.mock
async def test_ensure_catalog_access_writes_nothing_when_access_is_in_place(
    polaris: PolarisClient,
) -> None:
    """The browse path's steady state: every grant already exists, so nothing is
    written — a repeated grant would bump Polaris's grant-records version and fail
    concurrent browses on its optimistic check."""
    _mock_token()
    writes = _mock_access()

    await polaris.ensure_catalog_access("ws_alpha")

    assert {name: route.call_count for name, route in writes.items()} == dict.fromkeys(writes, 0)


@respx.mock
async def test_ensure_catalog_access_writes_only_what_is_missing(polaris: PolarisClient) -> None:
    _mock_token()
    writes = _mock_access(privileges=_ALL_PRIVILEGES[:2], assigned=False)

    await polaris.ensure_catalog_access("ws_alpha")

    assert [json.loads(c.request.content)["grant"]["privilege"] for c in writes["grant"].calls] == [
        "CATALOG_MANAGE_ACCESS"
    ]
    assert writes["assign"].call_count == 1
    for name in ("create_role", "create_principal_role", "bind"):
        assert writes[name].call_count == 0, name


@pytest.mark.usefixtures("_no_backoff")
@respx.mock
async def test_ensure_catalog_access_retries_a_concurrent_modification(
    polaris: PolarisClient,
) -> None:
    """A grant that loses Polaris's optimistic version check to a concurrent grant
    is repeated: a grant is an upsert, so the retry is safe."""
    _mock_token()
    writes = _mock_access(privileges=_ALL_PRIVILEGES[1:])
    writes["grant"].side_effect = [_concurrently_modified(), httpx.Response(201)]

    await polaris.ensure_catalog_access("ws_alpha")

    assert writes["grant"].call_count == 2


@pytest.mark.usefixtures("_no_backoff")
@respx.mock
async def test_ensure_catalog_access_gives_up_on_persistent_concurrent_modification(
    polaris: PolarisClient,
) -> None:
    _mock_token()
    writes = _mock_access(privileges=_ALL_PRIVILEGES[1:])
    writes["grant"].mock(return_value=_concurrently_modified())

    with pytest.raises(PolarisServerError, match="concurrently modified"):
        await polaris.ensure_catalog_access("ws_alpha")
    assert writes["grant"].call_count == 3


@pytest.mark.parametrize("write", ["grant", "bind", "assign"])
@respx.mock
async def test_ensure_catalog_access_tolerates_duplicate_key(
    polaris: PolarisClient, write: str
) -> None:
    """Every PUT (privilege grant and role binding alike) routes through the
    duplicate-key-tolerant _put: older Polaris answers a grant that already exists
    with a 500 carrying a Postgres duplicate-key body, which must be a no-op."""
    _mock_token()
    writes = _mock_access(privileges=(), bound=False, assigned=False)
    writes[write].mock(return_value=_error(500, _DUP_KEY_BODY))
    # Must not raise.
    await polaris.ensure_catalog_access("ws_alpha")


@respx.mock
async def test_ensure_catalog_access_reraises_real_server_error(polaris: PolarisClient) -> None:
    """A 500 that is neither a duplicate key nor a lost version check is a real failure."""
    _mock_token()
    writes = _mock_access(privileges=())
    writes["grant"].mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(PolarisServerError):
        await polaris.ensure_catalog_access("ws_alpha")
    assert writes["grant"].call_count == 1


@respx.mock
async def test_catalog_exists_true_false(polaris: PolarisClient) -> None:
    _mock_token()
    respx.get(f"{MGMT}/catalogs/yes").mock(return_value=httpx.Response(200, json={"name": "yes"}))
    respx.get(f"{MGMT}/catalogs/no").mock(return_value=httpx.Response(404, json={}))
    assert await polaris.catalog_exists("yes") is True
    assert await polaris.catalog_exists("no") is False


@respx.mock
async def test_create_schema_and_list(polaris: PolarisClient) -> None:
    _mock_token()
    respx.post(f"{CAT}/ws_alpha/namespaces").mock(return_value=httpx.Response(200))
    sc = await polaris.create_schema("ws_alpha", "main")
    assert sc.name == "main"

    respx.get(f"{CAT}/ws_alpha/namespaces").mock(
        return_value=httpx.Response(200, json={"namespaces": [["main"], ["staging"]]})
    )
    names = [s.name for s in await polaris.list_schemas("ws_alpha")]
    assert names == ["main", "staging"]


@respx.mock
async def test_list_tables_returns_identifiers(polaris: PolarisClient) -> None:
    _mock_token()
    respx.get(f"{CAT}/ws_alpha/namespaces/main/tables").mock(
        return_value=httpx.Response(
            200,
            json={"identifiers": [{"namespace": ["main"], "name": "events"}]},
        )
    )
    tables = await polaris.list_tables("ws_alpha", "main")
    assert [t.name for t in tables] == ["events"]
    assert tables[0].data_source_format == "ICEBERG"
    assert tables[0].columns == []


@respx.mock
async def test_get_table_maps_columns(polaris: PolarisClient) -> None:
    _mock_token()
    respx.get(f"{CAT}/ws_alpha/namespaces/main/tables/events").mock(
        return_value=httpx.Response(
            200,
            json={
                "metadata-location": "file:///w/ws_alpha/main/events/metadata/v1.json",
                "metadata": {
                    "table-uuid": "abc-123",
                    "current-schema-id": 0,
                    "schemas": [
                        {
                            "schema-id": 0,
                            "fields": [
                                {"id": 1, "name": "id", "required": True, "type": "long"},
                                {"id": 2, "name": "label", "required": False, "type": "string"},
                            ],
                        }
                    ],
                    "properties": {"k": "v"},
                    "last-updated-ms": 1793534400000,
                },
            },
        )
    )
    t = await polaris.get_table("ws_alpha", "main", "events")
    assert t.table_id == "abc-123"
    assert t.storage_location.endswith("v1.json")
    assert [(c.name, c.type_name, c.duckdb_type, c.nullable) for c in t.columns] == [
        ("id", "LONG", "BIGINT", False),
        ("label", "STRING", "VARCHAR", True),
    ]
    assert t.last_modified == datetime(2026, 11, 1, 12, tzinfo=UTC)


@respx.mock
async def test_get_table_reads_current_snapshot_summary(polaris: PolarisClient) -> None:
    """`current_snapshot_summary` comes from the same LoadTableResult payload
    `get_table` already fetches — no extra request."""
    _mock_token()
    respx.get(f"{CAT}/ws_alpha/namespaces/main/tables/events").mock(
        return_value=httpx.Response(
            200,
            json={
                "metadata": {
                    "table-uuid": "abc-123",
                    "current-snapshot-id": 22,
                    "snapshots": [
                        {
                            "snapshot-id": 11,
                            "timestamp-ms": 1000,
                            "summary": {"operation": "append", "total-records": "5"},
                        },
                        {
                            "snapshot-id": 22,
                            "parent-snapshot-id": 11,
                            "timestamp-ms": 2000,
                            "summary": {"operation": "overwrite", "total-records": "8"},
                        },
                    ],
                },
            },
        )
    )
    t = await polaris.get_table("ws_alpha", "main", "events")
    assert t.current_snapshot_summary == {"operation": "overwrite", "total-records": "8"}


@respx.mock
async def test_get_table_has_no_snapshot_summary_when_no_snapshots(polaris: PolarisClient) -> None:
    _mock_token()
    respx.get(f"{CAT}/ws_alpha/namespaces/main/tables/fresh").mock(
        return_value=httpx.Response(200, json={"metadata": {"table-uuid": "x"}})
    )
    t = await polaris.get_table("ws_alpha", "main", "fresh")
    assert t.current_snapshot_summary is None
    assert t.last_modified is None


@respx.mock
async def test_list_snapshots_orders_newest_first_and_flags_current(
    polaris: PolarisClient,
) -> None:
    _mock_token()
    respx.get(f"{CAT}/ws_alpha/namespaces/main/tables/events").mock(
        return_value=httpx.Response(
            200,
            json={
                "metadata": {
                    "current-snapshot-id": 22,
                    "snapshots": [
                        {
                            "snapshot-id": 11,
                            "timestamp-ms": 1000,
                            "schema-id": 0,
                            "summary": {"operation": "append", "added-records": "5"},
                        },
                        {
                            "snapshot-id": 22,
                            "parent-snapshot-id": 11,
                            "timestamp-ms": 2000,
                            "schema-id": 0,
                            "summary": {"operation": "overwrite", "added-records": "3"},
                        },
                    ],
                },
            },
        )
    )
    snaps = await polaris.list_snapshots("ws_alpha", "main", "events")
    # Newest first.
    assert [s.snapshot_id for s in snaps] == [22, 11]
    assert snaps[0].is_current is True
    assert snaps[0].parent_snapshot_id == 11
    assert snaps[0].operation == "overwrite"
    assert snaps[1].is_current is False


@respx.mock
async def test_list_snapshots_empty_when_no_snapshot_log(polaris: PolarisClient) -> None:
    _mock_token()
    respx.get(f"{CAT}/ws_alpha/namespaces/main/tables/fresh").mock(
        return_value=httpx.Response(200, json={"metadata": {"table-uuid": "x"}})
    )
    assert await polaris.list_snapshots("ws_alpha", "main", "fresh") == []


@respx.mock
async def test_create_table_posts_schema(polaris: PolarisClient) -> None:
    _mock_token()
    route = respx.post(f"{CAT}/ws_alpha/namespaces/main/tables").mock(
        return_value=httpx.Response(
            200,
            json={
                "metadata": {
                    "table-uuid": "t-1",
                    "current-schema-id": 0,
                    "schemas": [
                        {"schema-id": 0, "fields": [{"id": 1, "name": "id", "type": "int"}]}
                    ],
                }
            },
        )
    )
    t = await polaris.create_table(
        catalog="ws_alpha",
        schema="main",
        name="events",
        columns=[{"id": 1, "name": "id", "required": False, "type": "int"}],
    )
    assert t.table_id == "t-1"
    assert [c.name for c in t.columns] == ["id"]
    assert b'"type":"struct"' in route.calls.last.request.content.replace(b" ", b"")


@respx.mock
async def test_delete_table_defaults_to_no_purge(polaris: PolarisClient) -> None:
    _mock_token()
    route = respx.delete(f"{CAT}/ws_alpha/namespaces/main/tables/events").mock(
        return_value=httpx.Response(204)
    )
    await polaris.delete_table("ws_alpha", "main", "events")
    assert route.called
    assert "purgeRequested" not in str(route.calls.last.request.url)


@respx.mock
async def test_delete_table_with_purge(polaris: PolarisClient) -> None:
    _mock_token()
    route = respx.delete(f"{CAT}/ws_alpha/namespaces/main/tables/events").mock(
        return_value=httpx.Response(204)
    )
    await polaris.delete_table("ws_alpha", "main", "events", purge=True)
    assert route.called
    assert "purgeRequested=true" in str(route.calls.last.request.url)


@respx.mock
async def test_a_view_answers_with_the_duckdb_sql_of_its_current_version(
    polaris: PolarisClient,
) -> None:
    _mock_token()
    old = {"version-id": 1, "representations": [{"type": "sql", "dialect": "duckdb", "sql": "old"}]}
    current = {
        "version-id": 2,
        "representations": [
            {"type": "sql", "dialect": "spark", "sql": "spark sql"},
            {"type": "sql", "dialect": "duckdb", "sql": "SELECT a FROM s.t"},
        ],
    }
    respx.get(f"{CAT}/ws_alpha/namespaces/main/views/daily").mock(
        return_value=httpx.Response(
            200,
            json={
                "metadata": {
                    "view-uuid": "u-1",
                    "current-version-id": 2,
                    "versions": [old, current],
                    "properties": {"comment": "Per day."},
                }
            },
        )
    )

    view = await polaris.get_view("ws_alpha", "main", "daily")

    assert (view.table_type, view.table_id) == ("VIEW", "u-1")
    assert view.view_definition == "SELECT a FROM s.t"
    assert view.properties == {"comment": "Per day."}


@respx.mock
async def test_views_are_listed_and_deleted(polaris: PolarisClient) -> None:
    _mock_token()
    views = f"{CAT}/ws_alpha/namespaces/main/views"
    listing = {"identifiers": [{"namespace": ["main"], "name": "daily"}]}
    respx.get(views).mock(return_value=httpx.Response(200, json=listing))
    drop = respx.delete(f"{views}/daily").mock(return_value=httpx.Response(204))

    assert await polaris.list_views("ws_alpha", "main") == ["daily"]
    await polaris.delete_view("ws_alpha", "main", "daily")
    assert drop.called


@respx.mock
async def test_reauths_and_retries_once_on_401(polaris: PolarisClient) -> None:
    """A cached token can outlive its wall-clock exp across a host suspend/resume
    (monotonic time pauses), so Polaris starts returning 401 while our refresh
    timer still considers the token fresh. The client must drop the token,
    re-mint, and replay the request once with the fresh token."""
    token_route = respx.post(f"{CAT}/oauth/tokens").mock(
        side_effect=[
            httpx.Response(200, json={"access_token": "stale", "expires_in": 3600}),
            httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600}),
        ]
    )

    def resource(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") == "Bearer stale":
            return httpx.Response(401, json={})
        return httpx.Response(200, json={"namespaces": [["analytics"]]})

    ns_route = respx.get(f"{CAT}/new/namespaces").mock(side_effect=resource)

    names = [s.name for s in await polaris.list_schemas("new")]

    assert names == ["analytics"]
    # Initial mint + one reactive re-auth; the resource is hit twice (401 then
    # the successful retry with the fresh token).
    assert token_route.call_count == 2
    assert ns_route.call_count == 2
    assert ns_route.calls.last.request.headers["Authorization"] == "Bearer fresh"


@respx.mock
async def test_persistent_401_retries_once_then_raises(polaris: PolarisClient) -> None:
    """If a freshly minted token is *also* rejected, the client retries exactly
    once (no infinite loop) and surfaces the 401 as a BadRequest error."""
    token_route = respx.post(f"{CAT}/oauth/tokens").mock(
        side_effect=[
            httpx.Response(200, json={"access_token": "t1", "expires_in": 3600}),
            httpx.Response(200, json={"access_token": "t2", "expires_in": 3600}),
        ]
    )
    ns_route = respx.get(f"{CAT}/new/namespaces").mock(return_value=httpx.Response(401, json={}))

    with pytest.raises(PolarisBadRequestError):
        await polaris.list_schemas("new")

    # Exactly one re-auth and one replay — the retry does not recurse.
    assert token_route.call_count == 2
    assert ns_route.call_count == 2


@respx.mock
async def test_status_dispatch(polaris: PolarisClient) -> None:
    _mock_token()
    respx.get(f"{MGMT}/catalogs/c404").mock(return_value=httpx.Response(404, json={}))
    respx.get(f"{MGMT}/catalogs/c409").mock(
        return_value=httpx.Response(409, json={"error": {"message": "exists"}})
    )
    respx.get(f"{MGMT}/catalogs/c400").mock(
        return_value=httpx.Response(400, json={"error": {"message": "bad"}})
    )
    respx.get(f"{MGMT}/catalogs/c500").mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(PolarisNotFoundError):
        await polaris.get_catalog("c404")
    with pytest.raises(PolarisConflictError):
        await polaris.get_catalog("c409")
    with pytest.raises(PolarisBadRequestError):
        await polaris.get_catalog("c400")
    with pytest.raises(PolarisServerError):
        await polaris.get_catalog("c500")


@respx.mock
async def test_get_table_reads_what_each_column_is_documented_as(polaris: PolarisClient) -> None:
    _mock_token()
    respx.get(f"{CAT}/ws_alpha/namespaces/main/tables/events").mock(
        return_value=httpx.Response(
            200,
            json={
                "metadata": {
                    "current-schema-id": 0,
                    "schemas": [
                        {
                            "schema-id": 0,
                            "fields": [
                                {
                                    "id": 1,
                                    "name": "mrr",
                                    "required": True,
                                    "type": "long",
                                    "doc": "Monthly recurring revenue, in cents.",
                                },
                                {"id": 2, "name": "label", "type": "string"},
                                {"id": 3, "name": "note", "type": "string", "doc": ""},
                            ],
                        }
                    ],
                },
            },
        )
    )

    t = await polaris.get_table("ws_alpha", "main", "events")

    # No doc, and an empty one, are both "nobody said": None, not an empty string.
    assert [(c.name, c.description) for c in t.columns] == [
        ("mrr", "Monthly recurring revenue, in cents."),
        ("label", None),
        ("note", None),
    ]


@respx.mock
async def test_create_principal_replaces_one_that_exists(polaris: PolarisClient) -> None:
    """Polaris shows a secret only when it makes the principal, so one whose secret is
    lost has to go first."""
    _mock_token()
    calls: list[tuple[str, str]] = []

    def answer(status: int, body: dict | None = None):
        def respond(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path.removeprefix("/api/management/v1")))
            return httpx.Response(status, json=body or {})

        return respond

    respx.delete(f"{MGMT}/principals/ws").mock(side_effect=answer(204))
    respx.delete(f"{MGMT}/principal-roles/ws").mock(side_effect=answer(404, {"error": {}}))
    made = {"credentials": {"clientId": "id", "clientSecret": "secret"}}
    respx.post(f"{MGMT}/principals").mock(side_effect=answer(201, made))
    respx.post(f"{MGMT}/principal-roles").mock(side_effect=answer(201))
    respx.put(f"{MGMT}/principals/ws/principal-roles").mock(side_effect=answer(201))

    assert await polaris.create_principal("ws") == ("id", "secret")
    assert calls == [
        ("DELETE", "/principals/ws"),
        ("DELETE", "/principal-roles/ws"),
        ("POST", "/principals"),
        ("POST", "/principal-roles"),
        ("PUT", "/principals/ws/principal-roles"),
    ]


@respx.mock
async def test_agents_may_change_content_and_nothing_else(polaris: PolarisClient) -> None:
    _mock_token()
    grants = f"{MGMT}/catalogs/ws_alpha/catalog-roles/duckhaven_agent/grants"
    bound = f"{MGMT}/principal-roles/ws/catalog-roles/ws_alpha"
    respx.get(grants).mock(return_value=_error(404, "CatalogRole does not exist"))
    respx.get(bound).mock(return_value=_roles())
    respx.post(f"{MGMT}/catalogs/ws_alpha/catalog-roles").mock(return_value=httpx.Response(201))
    grant = respx.put(grants).mock(return_value=httpx.Response(201))
    bind = respx.put(bound).mock(return_value=httpx.Response(201))

    await polaris.grant_agent_access("ws", "ws_alpha")

    assert [json.loads(c.request.content)["grant"]["privilege"] for c in grant.calls] == [
        "CATALOG_MANAGE_CONTENT"
    ]
    assert bind.call_count == 1


@respx.mock
async def test_dropping_catalog_access_removes_both_roles(polaris: PolarisClient) -> None:
    """Polaris refuses to drop a catalog that still holds either."""
    _mock_token()
    roles = f"{MGMT}/catalogs/ws_alpha/catalog-roles"
    own = respx.delete(f"{roles}/duckhaven_rw").mock(return_value=httpx.Response(204))
    agents = respx.delete(f"{roles}/duckhaven_agent").mock(return_value=_error(404, "gone"))
    await polaris.delete_catalog_access("ws_alpha")
    assert own.called and agents.called
