"""The lineage import/purge API: authorization, validation, partial success."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import sqlalchemy as sa
from conftest import seed_owned_workspace
from httpx import AsyncClient

from api.models.lineage import LineageColumnEdge, LineageEdge
from api.models.user import User
from api.models.workspace import Workspace, WorkspaceMember
from api.services.auth import hash_password

_FIXTURES = Path(__file__).resolve().parents[1] / "services" / "lineage" / "fixtures"
MANIFEST = _FIXTURES / "manifest.json"
CATALOG = _FIXTURES / "catalog.json"


@pytest.fixture
async def owner(db_session) -> User:
    u = User(email="owner@l.local", password_hash=hash_password("pw"), name="Owner", role="user")
    db_session.add(u)
    await db_session.commit()
    await db_session.refresh(u)
    return u


@pytest.fixture
async def auth_client(client: AsyncClient, owner: User) -> AsyncClient:
    await client.post("/auth/login", json={"email": "owner@l.local", "password": "pw"})
    return client


@pytest.fixture
async def ws(auth_client, owner, db_session):
    """A workspace attaching two catalogs, `warehouse` and `raw`."""
    slug = (await seed_owned_workspace(db_session, user_id=owner.id, slug="lin", name="Lin")).slug
    for name in ("warehouse", "raw"):
        await auth_client.post(
            f"/workspaces/{slug}/catalogs",
            json={"name": name},
        )
    return slug


def _edge(source_table="src", target_table="dim", source_catalog="raw"):
    return {
        "source": {"catalog": source_catalog, "schema": "analytics", "table": source_table},
        "target": {"catalog": "warehouse", "schema": "analytics", "table": target_table},
        "operation": "model",
    }


async def _stored(db_session) -> list[LineageEdge]:
    rows = await db_session.execute(sa.select(LineageEdge))
    return list(rows.scalars().all())


# --- generic import ---------------------------------------------------------


async def test_import_creates_edges(auth_client, ws, db_session):
    resp = await auth_client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={"provider": "custom", "run_id": "r1", "edges": [_edge()]},
    )
    assert resp.status_code == 200
    assert resp.json()["created"] == 1
    assert [e.provider for e in await _stored(db_session)] == ["custom"]


async def test_import_is_idempotent(auth_client, ws, db_session):
    payload = {"provider": "custom", "run_id": "r1", "edges": [_edge()]}
    await auth_client.post(f"/workspaces/{ws}/lineage/imports", json=payload)
    resp = await auth_client.post(f"/workspaces/{ws}/lineage/imports", json=payload)

    assert resp.json() == {"created": 0, "updated": 1, "removed": 0, "skipped": []}
    assert len(await _stored(db_session)) == 1


async def test_schema_key_is_accepted_as_producers_spell_it(auth_client, ws):
    resp = await auth_client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={
            "provider": "custom",
            "edges": [
                {
                    "source": {"catalog": "raw", "schema_name": "analytics", "table": "a"},
                    "target": {"catalog": "warehouse", "schema": "analytics", "table": "b"},
                }
            ],
        },
    )
    assert resp.status_code == 200
    assert resp.json()["created"] == 1


async def test_execution_provider_is_reserved(auth_client, ws):
    resp = await auth_client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={"provider": "execution", "edges": [_edge()]},
    )
    assert resp.status_code == 422
    assert "reserved" in resp.json()["message"]


async def test_unresolvable_target_is_reported_not_fatal(auth_client, ws, db_session):
    resp = await auth_client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={
            "provider": "custom",
            "edges": [
                _edge(),
                {
                    "source": {"catalog": "raw", "schema": "analytics", "table": "x"},
                    "target": {"catalog": "nope", "schema": "analytics", "table": "y"},
                },
            ],
        },
    )
    body = resp.json()
    assert resp.status_code == 200
    assert body["created"] == 1  # the good edge still landed
    assert body["skipped"] == [{"ref": "nope.analytics.y", "reason": "unknown_catalog"}]


async def test_unknown_source_catalog_becomes_an_external_asset(auth_client, ws, db_session):
    await auth_client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={"provider": "custom", "edges": [_edge(source_catalog="somewhere_else")]},
    )
    (edge,) = await _stored(db_session)
    assert edge.source_catalog_id is None
    assert edge.source_system == "somewhere_else"


async def test_reconcile_requires_a_run_id(auth_client, ws):
    resp = await auth_client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={"provider": "custom", "reconcile": "provider_run", "edges": [_edge()]},
    )
    assert resp.status_code == 422


async def test_unknown_reconcile_mode_is_rejected(auth_client, ws):
    resp = await auth_client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={"provider": "custom", "reconcile": "everything", "edges": [_edge()]},
    )
    assert resp.status_code == 422


async def test_oversize_payload_is_rejected(auth_client, ws):
    resp = await auth_client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={"provider": "custom", "edges": [_edge(f"s{i}") for i in range(5001)]},
    )
    assert resp.status_code == 422


async def test_import_requires_writer(client, ws, db_session, owner):
    reader = User(email="r@l.local", password_hash=hash_password("pw"), name="R", role="user")
    db_session.add(reader)
    await db_session.commit()
    workspace = (
        await db_session.execute(sa.select(Workspace).where(Workspace.slug == ws))
    ).scalar_one()
    db_session.add(WorkspaceMember(workspace_id=workspace.id, user_id=reader.id, role="reader"))
    await db_session.commit()

    await client.post("/auth/login", json={"email": "r@l.local", "password": "pw"})
    resp = await client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={"provider": "custom", "edges": [_edge()]},
    )
    assert resp.status_code == 403


# --- dbt artifact import ----------------------------------------------------


async def test_dbt_manifest_import(auth_client, ws, db_session):
    manifest = json.loads(MANIFEST.read_text())
    resp = await auth_client.post(f"/workspaces/{ws}/lineage/imports/dbt", json=manifest)

    assert resp.status_code == 200
    body = resp.json()
    assert body["created"] > 0
    edges = await _stored(db_session)
    assert {e.provider for e in edges} == {"dbt"}
    # The invocation id became the import batch.
    assert {e.provider_run_id for e in edges} == {"b1a7c0de-0000-4000-8000-000000000001"}
    assert ("stg_orders", "dim_orders_v2") in {(e.source_table, e.target_table) for e in edges}


async def test_dbt_reimport_reconciles_stale_edges(auth_client, ws, db_session):
    manifest = json.loads(MANIFEST.read_text())
    await auth_client.post(f"/workspaces/{ws}/lineage/imports/dbt", json=manifest)

    # The model now reads a different staging table, under a new invocation.
    manifest["metadata"]["invocation_id"] = "b1a7c0de-0000-4000-8000-000000000002"
    manifest["parent_map"]["model.acme.dim_orders"] = ["seed.acme.country_codes"]
    resp = await auth_client.post(f"/workspaces/{ws}/lineage/imports/dbt", json=manifest)

    assert resp.json()["removed"] >= 1
    pairs = {(e.source_table, e.target_table) for e in await _stored(db_session)}
    assert ("stg_orders", "dim_orders_v2") not in pairs
    assert ("country_codes", "dim_orders_v2") in pairs


async def test_dbt_import_never_removes_execution_lineage(auth_client, ws, db_session):
    manifest = json.loads(MANIFEST.read_text())
    await auth_client.post(f"/workspaces/{ws}/lineage/imports/dbt", json=manifest)
    # Something DuckHaven observed itself, into the same target dbt builds.
    await auth_client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={"provider": "observed", "edges": [_edge("other", "dim_orders_v2")]},
    )

    manifest["metadata"]["invocation_id"] = "b1a7c0de-0000-4000-8000-000000000003"
    await auth_client.post(f"/workspaces/{ws}/lineage/imports/dbt", json=manifest)

    providers = {e.provider for e in await _stored(db_session)}
    assert "observed" in providers


async def test_unknown_provider_artifact_is_rejected(auth_client, ws):
    resp = await auth_client.post(f"/workspaces/{ws}/lineage/imports/nope", json={})
    assert resp.status_code == 422
    assert "No lineage adapter" in resp.json()["message"]


# --- purge ------------------------------------------------------------------


async def test_purge_removes_only_the_named_provider(auth_client, ws, db_session):
    await auth_client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={"provider": "a", "edges": [_edge("s1")]},
    )
    await auth_client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={"provider": "b", "edges": [_edge("s2")]},
    )

    resp = await auth_client.request(
        "DELETE", f"/workspaces/{ws}/lineage/imports", params={"provider": "a"}
    )

    assert resp.status_code == 200
    assert resp.json()["removed"] == 1
    assert [e.provider for e in await _stored(db_session)] == ["b"]


async def test_purge_leaves_another_workspaces_catalogs_alone(auth_client, ws, db_session, owner):
    """Two workspaces can run unrelated projects under one producer name."""
    other = await seed_owned_workspace(db_session, user_id=owner.id, slug="oth", name="Oth")
    await auth_client.post("/workspaces/oth/catalogs", json={"name": "elsewhere"})
    theirs = _edge()
    theirs["source"] = {"system": "shop", "schema": "public", "table": "orders"}
    theirs["target"]["catalog"] = "elsewhere"
    for slug, edge in ((ws, _edge()), (other.slug, theirs)):
        resp = await auth_client.post(
            f"/workspaces/{slug}/lineage/imports", json={"provider": "dbt-ci", "edges": [edge]}
        )
        assert resp.json()["created"] == 1, resp.text

    resp = await auth_client.request(
        "DELETE", f"/workspaces/{ws}/lineage/imports", params={"provider": "dbt-ci"}
    )

    assert resp.json()["removed"] == 1
    [left] = await _stored(db_session)
    assert left.source_system == "shop"


async def test_purge_refuses_execution_lineage(auth_client, ws):
    resp = await auth_client.request(
        "DELETE", f"/workspaces/{ws}/lineage/imports", params={"provider": "execution"}
    )
    assert resp.status_code == 422


async def test_artifact_route_rejects_an_unknown_reconcile_mode(auth_client, ws):
    """These endpoints run unattended in CI, where a typo that returns 200 and
    quietly stops pruning stays invisible until the graph is wrong."""
    manifest = json.loads(MANIFEST.read_text())
    resp = await auth_client.post(
        f"/workspaces/{ws}/lineage/imports/dbt",
        params={"reconcile": "provider-run"},  # hyphen, not underscore
        json=manifest,
    )
    assert resp.status_code == 422
    assert "reconcile must be one of" in resp.json()["message"]


async def test_dbt_reimport_prunes_a_model_that_lost_every_dependency(auth_client, ws, db_session):
    manifest = json.loads(MANIFEST.read_text())
    await auth_client.post(f"/workspaces/{ws}/lineage/imports/dbt", json=manifest)
    assert any(e.target_table == "dim_orders_v2" for e in await _stored(db_session))

    # The model now refs nothing at all, so it contributes no edge — the case
    # that used to leave its old edges asserted forever.
    manifest["metadata"]["invocation_id"] = "b1a7c0de-0000-4000-8000-000000000009"
    manifest["parent_map"]["model.acme.dim_orders"] = []
    manifest["nodes"]["model.acme.dim_orders"]["depends_on"]["nodes"] = []
    resp = await auth_client.post(f"/workspaces/{ws}/lineage/imports/dbt", json=manifest)

    assert resp.json()["removed"] >= 1
    assert not any(e.target_table == "dim_orders_v2" for e in await _stored(db_session))


@pytest.mark.parametrize(("reconcile", "status"), [("provider_run", 404), ("none", 200)])
async def test_pruning_a_tables_edges_needs_write_on_it(
    client, auth_client, ws, db_session, reconcile, status
):
    """A manifest that says a table has no parents would remove the edges it has."""
    manifest = json.loads(MANIFEST.read_text())
    await auth_client.post(f"/workspaces/{ws}/lineage/imports/dbt", json=manifest)
    before = len(await _stored(db_session))

    writer = User(email="w@l.local", password_hash=hash_password("pw"), name="W", role="user")
    db_session.add(writer)
    await db_session.commit()
    workspace = (
        await db_session.execute(sa.select(Workspace).where(Workspace.slug == ws))
    ).scalar_one()
    db_session.add(WorkspaceMember(workspace_id=workspace.id, user_id=writer.id, role="writer"))
    await db_session.commit()
    await auth_client.patch(
        f"/workspaces/{ws}/catalogs/warehouse/access-mode", json={"access_mode": "scoped"}
    )

    manifest["metadata"]["invocation_id"] = "b1a7c0de-0000-4000-8000-000000000010"
    manifest["parent_map"] = {name: [] for name in manifest["parent_map"]}
    for node in manifest["nodes"].values():
        node.get("depends_on", {})["nodes"] = []
    await client.post("/auth/login", json={"email": "w@l.local", "password": "pw"})
    resp = await client.post(
        f"/workspaces/{ws}/lineage/imports/dbt", params={"reconcile": reconcile}, json=manifest
    )

    assert resp.status_code == status, resp.text
    assert len(await _stored(db_session)) == before


# --- graph response shape ---------------------------------------------------


async def test_the_graph_reports_completeness_and_per_provider_freshness(auth_client, ws):
    await auth_client.post(
        f"/workspaces/{ws}/lineage/imports",
        json={"provider": "custom", "edges": [_edge()]},
    )
    resp = await auth_client.get(
        f"/workspaces/{ws}/catalogs/warehouse/schemas/analytics/tables/dim/lineage"
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["hidden"] is False
    (edge,) = body["edges"]
    assert edge["stale"] is False
    (provider,) = edge["providers"]
    assert provider["name"] == "custom"
    assert provider["stale"] is False
    assert provider["observation_count"] == 1


# --- column-level detail over the wire ---------------------------------------


async def test_a_producer_can_import_column_pairs_directly(auth_client, ws, db_session):
    """The provider-neutral route: anything that knows its columns can say so.

    Nothing here goes near dbt or any other producer's format — this is the shape
    the canonical model accepts, and it is the same one DuckHaven's own extraction
    fills in.
    """
    payload = {
        "provider": "acme",
        "edges": [
            {
                "source": {"catalog": "raw", "schema": "analytics", "table": "src"},
                "target": {"catalog": "warehouse", "schema": "analytics", "table": "dim"},
                "columns": [
                    {"source_column": "a", "target_column": "x"},
                    {"source_column": "b", "target_column": "x"},
                ],
            }
        ],
    }
    resp = await auth_client.post(f"/workspaces/{ws}/lineage/imports", json=payload)

    assert resp.status_code == 200
    (edge,) = await _stored(db_session)
    assert edge.column_lineage == "derived"
    rows = await db_session.execute(
        sa.select(LineageColumnEdge).where(LineageColumnEdge.edge_id == edge.id)
    )
    assert {(c.source_column, c.target_column) for c in rows.scalars().all()} == {
        ("a", "x"),
        ("b", "x"),
    }


async def test_an_import_without_columns_stays_table_level(auth_client, ws, db_session):
    payload = {
        "provider": "acme",
        "edges": [
            {
                "source": {"catalog": "raw", "schema": "analytics", "table": "src"},
                "target": {"catalog": "warehouse", "schema": "analytics", "table": "dim"},
            }
        ],
    }
    resp = await auth_client.post(f"/workspaces/{ws}/lineage/imports", json=payload)

    assert resp.status_code == 200
    (edge,) = await _stored(db_session)
    assert edge.column_lineage == "unknown"


async def test_a_producer_can_state_that_nothing_flows(auth_client, ws, db_session):
    """ "I checked and no columns flow" is a different claim from "I did not check"."""
    payload = {
        "provider": "acme",
        "edges": [
            {
                "source": {"catalog": "raw", "schema": "analytics", "table": "src"},
                "target": {"catalog": "warehouse", "schema": "analytics", "table": "dim"},
                "columns": [],
                "column_lineage": "derived",
            }
        ],
    }
    resp = await auth_client.post(f"/workspaces/{ws}/lineage/imports", json=payload)

    assert resp.status_code == 200
    (edge,) = await _stored(db_session)
    assert edge.column_lineage == "derived"


async def test_an_unknown_column_lineage_state_is_rejected(auth_client, ws):
    payload = {
        "provider": "acme",
        "edges": [
            {
                "source": {"catalog": "raw", "schema": "analytics", "table": "src"},
                "target": {"catalog": "warehouse", "schema": "analytics", "table": "dim"},
                "column_lineage": "probably",
            }
        ],
    }
    resp = await auth_client.post(f"/workspaces/{ws}/lineage/imports", json=payload)

    assert resp.status_code == 422


async def test_a_manifest_posted_with_a_catalog_gains_column_detail(auth_client, ws, db_session):
    manifest = json.loads(MANIFEST.read_text())
    catalog = json.loads(CATALOG.read_text())

    resp = await auth_client.post(
        f"/workspaces/{ws}/lineage/imports/dbt",
        json={"manifest": manifest, "catalog": catalog},
    )

    assert resp.status_code == 200
    edges = await _stored(db_session)
    stg = next(
        e for e in edges if e.target_table == "stg_orders" and e.source_table.startswith("orders")
    )
    assert stg.column_lineage == "derived"
    rows = await db_session.execute(
        sa.select(LineageColumnEdge).where(LineageColumnEdge.edge_id == stg.id)
    )
    assert ("amount", "total") in {(c.source_column, c.target_column) for c in rows.scalars().all()}


async def test_a_bare_manifest_is_still_accepted(auth_client, ws, db_session):
    """The pre-existing request shape has to keep working exactly as it did."""
    manifest = json.loads(MANIFEST.read_text())
    resp = await auth_client.post(f"/workspaces/{ws}/lineage/imports/dbt", json=manifest)

    assert resp.status_code == 200
    edges = await _stored(db_session)
    assert edges
    assert all(e.column_lineage == "unknown" for e in edges)


async def test_an_over_long_column_name_is_rejected_not_truncated(auth_client, ws):
    """The store holds 255 characters; anything longer is the client's mistake.

    Without the bound this reached Postgres and came back a 500.
    """
    payload = {
        "provider": "acme",
        "edges": [
            {
                "source": {"catalog": "raw", "schema": "analytics", "table": "src"},
                "target": {"catalog": "warehouse", "schema": "analytics", "table": "dim"},
                "columns": [{"source_column": "a" * 256, "target_column": "x"}],
            }
        ],
    }
    resp = await auth_client.post(f"/workspaces/{ws}/lineage/imports", json=payload)

    assert resp.status_code == 422


async def test_an_unbounded_column_list_is_rejected(auth_client, ws):
    """An import must not be able to assert more than extraction allows itself."""
    payload = {
        "provider": "acme",
        "edges": [
            {
                "source": {"catalog": "raw", "schema": "analytics", "table": "src"},
                "target": {"catalog": "warehouse", "schema": "analytics", "table": "dim"},
                "columns": [{"source_column": f"c{i}", "target_column": "x"} for i in range(2001)],
            }
        ],
    }
    resp = await auth_client.post(f"/workspaces/{ws}/lineage/imports", json=payload)

    assert resp.status_code == 422
