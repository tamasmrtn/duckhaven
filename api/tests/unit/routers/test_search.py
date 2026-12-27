"""Unit tests for the command-palette search endpoint."""

from __future__ import annotations

import pytest
from conftest import seed_owned_workspace
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_object_session

from api.models.catalog import Catalog, WorkspaceCatalog
from api.models.catalog_grant import CatalogGrant
from api.models.dashboard import Dashboard
from api.models.semantic import SemanticDataset, SemanticModel
from api.models.storage_backend import StorageBackend
from api.models.user import User
from api.models.workspace import Workspace, WorkspaceMember
from api.services.auth import hash_password
from api.services.polaris import PolarisNotFoundError

_COLS = [{"name": "id", "type": "INTEGER", "nullable": True}]


@pytest.fixture
async def owner(db_session) -> User:
    u = User(email="owner@test.local", password_hash=hash_password("pw"), name="Owner", role="user")
    db_session.add(u)
    await db_session.commit()
    await db_session.refresh(u)
    return u


@pytest.fixture
async def auth_client(client: AsyncClient, owner: User) -> AsyncClient:
    await client.post("/auth/login", json={"email": "owner@test.local", "password": "pw"})
    return client


async def _login(client: AsyncClient, email: str) -> None:
    await client.post("/auth/login", json={"email": email, "password": "pw"})


async def _make_workspace(
    auth_client: AsyncClient, backend: StorageBackend, slug: str = "alpha"
) -> str:
    # Seeded, since the test's owner may not create one through the API; the
    # backend fixture's session is still open.
    db = async_object_session(backend)
    await seed_owned_workspace(db, user_id=backend.created_by, slug=slug, name=slug.title())
    cat = await auth_client.post(
        f"/workspaces/{slug}/catalogs",
        json={"name": slug.replace("-", "_")},
    )
    assert cat.status_code == 201, cat.text
    return slug


@pytest.fixture
async def backend(db_session, owner: User) -> StorageBackend:
    sb = StorageBackend(kind="object_store", name="primary", root_uri="", created_by=owner.id)
    db_session.add(sb)
    await db_session.commit()
    await db_session.refresh(sb)
    return sb


async def test_matches_tables_and_schemas_by_substring(
    auth_client: AsyncClient, backend: StorageBackend, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    await auth_client.post(
        f"/workspaces/{slug}/catalogs/{slug}/schemas", json={"name": "marketing"}
    )
    await auth_client.post(
        f"/workspaces/{slug}/catalogs/{slug}/schemas/marketing/tables",
        json={"name": "leads", "columns": _COLS},
    )

    resp = await auth_client.get(f"/workspaces/{slug}/search", params={"q": "lead"})
    assert resp.status_code == 200
    results = resp.json()["items"]
    assert {
        "type": "table",
        "catalog": slug.replace("-", "_"),
        "schema_name": "marketing",
        "name": "leads",
    }.items() <= next(r for r in results if r["type"] == "table").items()

    resp = await auth_client.get(f"/workspaces/{slug}/search", params={"q": "market"})
    schema_hit = next(r for r in resp.json()["items"] if r["type"] == "schema")
    assert schema_hit["name"] == "marketing"


async def test_matches_views_as_tables_of_type_view(
    auth_client: AsyncClient, backend: StorageBackend, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    await auth_client.post(
        f"/workspaces/{slug}/catalogs/{slug}/schemas", json={"name": "marketing"}
    )
    fake_polaris.views.add((slug, "marketing", "lead_summary"))

    resp = await auth_client.get(
        f"/workspaces/{slug}/search", params={"q": "lead", "types": "table"}
    )

    [hit] = resp.json()["items"]
    assert (hit["type"], hit["name"], hit["table_type"]) == ("table", "lead_summary", "VIEW")


async def test_matches_catalogs_by_name(
    auth_client: AsyncClient, backend: StorageBackend, fake_polaris
):
    slug = await _make_workspace(auth_client, backend, slug="orders-ws")
    catalog = slug.replace("-", "_")

    items = (await auth_client.get(f"/workspaces/{slug}/search", params={"q": "orders"})).json()[
        "items"
    ]

    assert {"type": "catalog", "catalog": catalog, "name": catalog}.items() <= items[0].items()


async def test_types_narrows_the_report(
    auth_client: AsyncClient, backend: StorageBackend, fake_polaris
):
    """The catalog tree asks for objects only; saved queries stay out."""
    slug = await _make_workspace(auth_client, backend)
    await auth_client.post(
        f"/workspaces/{slug}/catalogs/{slug}/schemas", json={"name": "leads_raw"}
    )
    await auth_client.post(
        f"/workspaces/{slug}/catalogs/{slug}/schemas/leads_raw/tables",
        json={"name": "leads", "columns": _COLS},
    )
    await auth_client.post(
        f"/workspaces/{slug}/saved-queries", json={"name": "leads report", "sql": "SELECT 1"}
    )

    tree = await auth_client.get(
        f"/workspaces/{slug}/search",
        params=[("q", "lead"), ("types", "schema"), ("types", "table")],
    )
    tables_only = await auth_client.get(
        f"/workspaces/{slug}/search", params={"q": "lead", "types": "table"}
    )

    assert {r["type"] for r in tree.json()["items"]} == {"schema", "table"}
    assert [r["type"] for r in tables_only.json()["items"]] == ["table"]


async def test_the_tree_may_ask_for_up_to_200_results(
    auth_client: AsyncClient, backend: StorageBackend, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    resp = await auth_client.get(f"/workspaces/{slug}/search", params={"q": "a", "limit": 200})
    assert resp.status_code == 200


async def test_matches_saved_queries_by_name(
    auth_client: AsyncClient, backend: StorageBackend, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    resp = await auth_client.post(
        f"/workspaces/{slug}/saved-queries",
        json={"name": "Daily revenue report", "sql": "SELECT 1"},
    )
    assert resp.status_code == 201, resp.text

    results = (await auth_client.get(f"/workspaces/{slug}/search", params={"q": "revenue"})).json()[
        "items"
    ]
    hit = next(r for r in results if r["type"] == "saved_query")
    assert hit["name"] == "Daily revenue report"
    assert hit["sql"] == "SELECT 1"
    assert hit["id"] is not None


async def test_empty_query_is_rejected(
    auth_client: AsyncClient, backend: StorageBackend, fake_polaris
):
    """`q` is required on a search endpoint, so an empty one is a bad request
    rather than a silent empty result."""
    slug = await _make_workspace(auth_client, backend)
    resp = await auth_client.get(f"/workspaces/{slug}/search", params={"q": ""})
    assert resp.status_code == 422


async def test_no_match_returns_empty_list(
    auth_client: AsyncClient, backend: StorageBackend, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    resp = await auth_client.get(f"/workspaces/{slug}/search", params={"q": "nonexistent_xyz"})
    assert resp.status_code == 200
    assert resp.json()["items"] == []


async def test_limit_is_capped(auth_client: AsyncClient, backend: StorageBackend, fake_polaris):
    slug = await _make_workspace(auth_client, backend)
    resp = await auth_client.get(f"/workspaces/{slug}/search", params={"q": "a", "limit": 500})
    assert resp.status_code == 422


async def test_non_member_is_forbidden(
    auth_client: AsyncClient, backend: StorageBackend, db_session, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    stranger = User(
        email="stranger@test.local", password_hash=hash_password("pw"), name="Stranger", role="user"
    )
    db_session.add(stranger)
    await db_session.commit()
    await _login(auth_client, stranger.email)

    resp = await auth_client.get(f"/workspaces/{slug}/search", params={"q": "a"})
    assert resp.status_code == 403


async def test_search_respects_scoped_catalog_grants(
    auth_client: AsyncClient, owner: User, db_session, fake_polaris
):
    """A reader with a grant on only one table must not see a same-substring
    match under a different, ungranted schema — mirrors
    test_schema_grants.py's test_lists_are_filtered_to_granted_nodes, applied
    to search instead of the plain list endpoints."""

    slug = "alpha"
    await seed_owned_workspace(db_session, user_id=owner.id, slug=slug, name="Alpha")
    cat_resp = await auth_client.post(f"/workspaces/{slug}/catalogs", json={"name": "alpha"})
    assert cat_resp.status_code == 201, cat_resp.text

    for schema, table in [("marketing", "leads"), ("finance", "ledger")]:
        await auth_client.post(f"/workspaces/{slug}/catalogs/{slug}/schemas", json={"name": schema})
        r = await auth_client.post(
            f"/workspaces/{slug}/catalogs/{slug}/schemas/{schema}/tables",
            json={"name": table, "columns": _COLS},
        )
        assert r.status_code == 201, r.text

    ws = (await db_session.execute(select(Workspace).where(Workspace.slug == slug))).scalar_one()
    cat = (
        (await db_session.execute(select(Catalog).where(Catalog.workspace_links.any())))
        .scalars()
        .first()
    )

    member = User(
        email="member@test.local", password_hash=hash_password("pw"), name="Member", role="user"
    )
    db_session.add(member)
    await db_session.commit()
    await db_session.refresh(member)
    db_session.add(WorkspaceMember(workspace_id=ws.id, user_id=member.id, role="reader"))
    await db_session.execute(
        update(WorkspaceCatalog)
        .where(WorkspaceCatalog.workspace_id == ws.id, WorkspaceCatalog.catalog_id == cat.id)
        .values(access_mode="scoped")
    )
    db_session.add(
        CatalogGrant(
            user_id=member.id,
            catalog_id=cat.id,
            schema_name="marketing",
            table_name="leads",
            tier="reader",
        )
    )
    await db_session.commit()
    await _login(auth_client, member.email)

    # "e" matches both leads (granted) and ledger (ungranted, different schema).
    results = (await auth_client.get(f"/workspaces/{slug}/search", params={"q": "e"})).json()[
        "items"
    ]
    names = {r["name"] for r in results if r["type"] == "table"}
    assert "leads" in names
    assert "ledger" not in names
    schema_names = {r["name"] for r in results if r["type"] == "schema"}
    assert "finance" not in schema_names


async def test_one_broken_catalog_does_not_abort_the_whole_search(
    auth_client: AsyncClient, backend: StorageBackend, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    await auth_client.post(
        f"/workspaces/{slug}/catalogs/{slug}/schemas", json={"name": "marketing"}
    )
    await auth_client.post(
        f"/workspaces/{slug}/catalogs/{slug}/schemas/marketing/tables",
        json={"name": "leads", "columns": _COLS},
    )
    # A second catalog attached to the same workspace whose Polaris namespace
    # is stale/missing — list_schemas raises for it, but not for "alpha".
    broken = await auth_client.post(
        f"/workspaces/{slug}/catalogs",
        json={"name": "broken_cat"},
    )
    assert broken.status_code == 201, broken.text
    fake_polaris.raise_on_list_schemas["broken_cat"] = PolarisNotFoundError("missing namespace")

    resp = await auth_client.get(f"/workspaces/{slug}/search", params={"q": "lead"})
    assert resp.status_code == 200
    results = resp.json()["items"]
    assert any(r["type"] == "table" and r["name"] == "leads" for r in results)


async def test_underscore_in_query_does_not_wildcard_match_saved_queries(
    auth_client: AsyncClient, backend: StorageBackend, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    await auth_client.post(
        f"/workspaces/{slug}/saved-queries",
        json={"name": "daily_report", "sql": "SELECT 1"},
    )
    await auth_client.post(
        f"/workspaces/{slug}/saved-queries",
        json={"name": "dailyXreport", "sql": "SELECT 2"},
    )

    results = (
        await auth_client.get(f"/workspaces/{slug}/search", params={"q": "daily_report"})
    ).json()["items"]
    names = {r["name"] for r in results if r["type"] == "saved_query"}
    assert names == {"daily_report"}


async def test_search_sees_a_ducklake_catalogs_tables(
    auth_client: AsyncClient, backend: StorageBackend, db_session, fake_polaris, monkeypatch
):
    """The real DuckLake backend runs with only its data access stubbed."""
    slug = await _make_workspace(auth_client, backend)
    await db_session.execute(
        update(Catalog)
        .where(Catalog.slug == slug.replace("-", "_"))
        .values(kind="ducklake", polaris_name=None, metadata_schema="cat_alpha")
    )
    await db_session.commit()

    async def fake_rows(self, catalog, sql, params, **_):  # noqa: ANN001
        if "ducklake_view" in sql:
            return []
        if "ducklake_schema" in sql and "ducklake_table" not in sql:
            return [("sf10",)]
        if "ducklake_table" in sql:
            return [("lineitem", "uuid-1", 60_000_000, 2_000)]
        return []

    monkeypatch.setattr(
        "api.services.catalog_backends.ducklake.DuckLakeCatalogBackend._rows", fake_rows
    )

    resp = await auth_client.get(f"/workspaces/{slug}/search", params={"q": "lineitem"})
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert [(i["type"], i["catalog"], i["name"]) for i in items] == [
        ("table", slug.replace("-", "_"), "lineitem")
    ]


async def test_search_isolates_one_catalogs_metadata_failure(
    auth_client: AsyncClient, backend: StorageBackend, db_session, fake_polaris, monkeypatch
):
    """A catalog whose metastore will not answer costs only its own results."""
    slug = await _make_workspace(auth_client, backend)
    await db_session.execute(
        update(Catalog)
        .where(Catalog.slug == slug.replace("-", "_"))
        .values(kind="ducklake", polaris_name=None, metadata_schema="cat_alpha")
    )
    await db_session.commit()

    async def boom(self, catalog, sql, params, **_):  # noqa: ANN001
        from api.services.catalog_backends import CatalogBackendUnavailable

        raise CatalogBackendUnavailable("catalog database is down")

    monkeypatch.setattr("api.services.catalog_backends.ducklake.DuckLakeCatalogBackend._rows", boom)

    resp = await auth_client.get(f"/workspaces/{slug}/search", params={"q": "lineitem"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"] == []


# --- Dashboards and semantic models ------------------------------------------


async def _workspace(db_session, slug: str) -> Workspace:
    return (await db_session.execute(select(Workspace).where(Workspace.slug == slug))).scalar_one()


async def _add_dashboard(db_session, ws: Workspace, name: str, title: str, status: str) -> None:
    db_session.add(
        Dashboard(workspace_id=ws.id, name=name, title=title, status=status, spec_version=1)
    )
    await db_session.commit()


async def _add_reader(db_session, ws: Workspace) -> User:
    reader = User(
        email="reader@test.local", password_hash=hash_password("pw"), name="Reader", role="user"
    )
    db_session.add(reader)
    await db_session.commit()
    await db_session.refresh(reader)
    db_session.add(WorkspaceMember(workspace_id=ws.id, user_id=reader.id, role="reader"))
    await db_session.commit()
    return reader


async def _search(client: AsyncClient, slug: str, **params) -> list[dict]:
    resp = await client.get(f"/workspaces/{slug}/search", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()["items"]


async def test_finds_a_dashboard_by_title(
    auth_client: AsyncClient, backend: StorageBackend, db_session, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    ws = await _workspace(db_session, slug)
    await _add_dashboard(db_session, ws, "rev-weekly", "Weekly revenue", "published")

    hits = [r for r in await _search(auth_client, slug, q="revenue") if r["type"] == "dashboard"]

    assert [(h["name"], h["title"]) for h in hits] == [("rev-weekly", "Weekly revenue")]


async def test_a_reader_does_not_find_an_unpublished_dashboard(
    auth_client: AsyncClient, backend: StorageBackend, db_session, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    ws = await _workspace(db_session, slug)
    await _add_dashboard(db_session, ws, "rev-live", "Revenue live", "published")
    await _add_dashboard(db_session, ws, "rev-wip", "Revenue draft", "draft")

    owner_hits = {r["name"] for r in await _search(auth_client, slug, q="rev", types="dashboard")}
    reader = await _add_reader(db_session, ws)
    await _login(auth_client, reader.email)
    reader_hits = {r["name"] for r in await _search(auth_client, slug, q="rev", types="dashboard")}

    assert owner_hits == {"rev-live", "rev-wip"}
    assert reader_hits == {"rev-live"}


async def test_finds_a_semantic_model_by_name(
    auth_client: AsyncClient, backend: StorageBackend, db_session, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    ws = await _workspace(db_session, slug)
    db_session.add(SemanticModel(workspace_id=ws.id, slug="sales", name="Sales funnel"))
    await db_session.commit()

    hits = await _search(auth_client, slug, q="funnel", types="semantic_model")

    assert [(h["type"], h["name"], h["title"]) for h in hits] == [
        ("semantic_model", "sales", "Sales funnel")
    ]


async def test_a_model_on_an_ungranted_table_is_not_found(
    auth_client: AsyncClient, backend: StorageBackend, db_session, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    ws = await _workspace(db_session, slug)
    await auth_client.post(f"/workspaces/{slug}/catalogs/{slug}/schemas", json={"name": "fin"})
    r = await auth_client.post(
        f"/workspaces/{slug}/catalogs/{slug}/schemas/fin/tables",
        json={"name": "ledger", "columns": _COLS},
    )
    assert r.status_code == 201, r.text
    cat = (await db_session.execute(select(Catalog).where(Catalog.name == slug))).scalar_one()
    model = SemanticModel(workspace_id=ws.id, slug="ledger-model", name="Ledger")
    db_session.add(model)
    await db_session.flush()
    db_session.add(
        SemanticDataset(
            model_id=model.id,
            name="ledger",
            catalog_id=cat.id,
            schema_name="fin",
            table_name="ledger",
        )
    )
    await db_session.commit()
    open_hits = await _search(auth_client, slug, q="ledger", types="semantic_model")
    await db_session.execute(
        update(WorkspaceCatalog)
        .where(WorkspaceCatalog.workspace_id == ws.id, WorkspaceCatalog.catalog_id == cat.id)
        .values(access_mode="scoped")
    )
    await db_session.commit()
    reader = await _add_reader(db_session, ws)
    await _login(auth_client, reader.email)

    assert [h["name"] for h in open_hits] == ["ledger-model"]
    assert await _search(auth_client, slug, q="ledger", types="semantic_model") == []


async def test_types_narrows_to_dashboards(
    auth_client: AsyncClient, backend: StorageBackend, db_session, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    ws = await _workspace(db_session, slug)
    await _add_dashboard(db_session, ws, "alpha-board", "Alpha board", "published")
    await auth_client.post(
        f"/workspaces/{slug}/saved-queries", json={"name": "alpha query", "sql": "SELECT 1"}
    )

    hits = await _search(auth_client, slug, q="alpha", types="dashboard")

    assert {h["type"] for h in hits} == {"dashboard"}


async def test_many_table_matches_do_not_hide_the_workspace_objects(
    auth_client: AsyncClient, backend: StorageBackend, db_session, fake_polaris
):
    """A broad term matching more tables than the limit still returns the
    saved queries and dashboards it matches: they are listed first."""
    slug = await _make_workspace(auth_client, backend)
    ws = await _workspace(db_session, slug)
    await auth_client.post(f"/workspaces/{slug}/catalogs/{slug}/schemas", json={"name": "s"})
    for i in range(3):
        r = await auth_client.post(
            f"/workspaces/{slug}/catalogs/{slug}/schemas/s/tables",
            json={"name": f"sales_{i}", "columns": _COLS},
        )
        assert r.status_code == 201, r.text
    await auth_client.post(
        f"/workspaces/{slug}/saved-queries", json={"name": "sales by day", "sql": "SELECT 1"}
    )
    await _add_dashboard(db_session, ws, "sales", "Sales", "published")

    resp = await auth_client.get(f"/workspaces/{slug}/search", params={"q": "sales", "limit": 2})
    body = resp.json()

    assert {r["type"] for r in body["items"]} == {"saved_query", "dashboard"}
    assert body["has_more"] is True


async def test_an_underscore_in_a_dashboard_search_is_literal(
    auth_client: AsyncClient, backend: StorageBackend, db_session, fake_polaris
):
    slug = await _make_workspace(auth_client, backend)
    ws = await _workspace(db_session, slug)
    await _add_dashboard(db_session, ws, "daily_kpis", "Daily KPIs", "published")
    await _add_dashboard(db_session, ws, "dailyxkpis", "Other", "published")

    hits = await _search(auth_client, slug, q="daily_", types="dashboard")

    assert [h["name"] for h in hits] == ["daily_kpis"]
