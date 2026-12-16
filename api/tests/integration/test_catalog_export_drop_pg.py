"""Dropping the catalogs and workspaces that catalog exports point at (#619).

The unit tests run on SQLite, which does not enforce foreign keys, so the 500 the
export's plain ``target_catalog_id`` and ``workspace_id`` keys caused never showed
there. Needs only ``DATABASE_URL``, not Polaris: the backend teardown is stubbed.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest
import pytest_asyncio
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from api.deps import get_db, get_polaris_client
from api.main import api_app
from api.models.catalog import Catalog
from api.models.catalog_export import CatalogExport
from api.models.storage_backend import StorageBackend
from api.models.user import User
from api.models.workspace import Workspace, WorkspaceMember

from .conftest import ADMIN_EMAIL, ADMIN_PASSWORD

pytestmark = pytest.mark.integration


@pytest.fixture
def deprovisioned(monkeypatch) -> list[str]:
    """Slugs whose backend teardown ran, with the teardown itself a no-op."""
    seen: list[str] = []

    async def deprovision(catalog: Catalog) -> None:
        seen.append(catalog.slug)

    monkeypatch.setattr(
        "api.services.catalog.backend_for",
        lambda catalog, polaris=None: SimpleNamespace(deprovision=deprovision),
    )
    return seen


@pytest_asyncio.fixture
async def client(db_session, admin_user: User) -> AsyncIterator[AsyncClient]:
    sessionmaker = async_sessionmaker(db_session.bind, expire_on_commit=False)

    async def override_get_db() -> AsyncIterator:
        async with sessionmaker() as session:
            yield session

    api_app.dependency_overrides[get_db] = override_get_db
    api_app.dependency_overrides[get_polaris_client] = lambda: None
    async with AsyncClient(transport=ASGITransport(app=api_app), base_url="http://test") as c:
        resp = await c.post("/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
        assert resp.status_code == 200, resp.text
        yield c
    api_app.dependency_overrides.clear()


class Exported:
    """A DuckLake source and the Iceberg catalog one export made from it."""

    def __init__(self, source: Catalog, target: Catalog):
        # Ids only: the objects are expired once the requests commit.
        self.source = SimpleNamespace(id=source.id)
        self.target = SimpleNamespace(id=target.id)


@pytest_asyncio.fixture
async def exported(db_session, admin_user: User) -> Exported:
    """The target is detached, as the issue's reproduction has it."""
    backend = StorageBackend(
        kind="object_store", name="store", root_uri="/tmp/test", created_by=admin_user.id
    )
    db_session.add(backend)
    await db_session.flush()
    source = Catalog(
        slug="raw",
        name="raw",
        kind="ducklake",
        metadata_schema="ducklake_raw",
        storage_backend_id=backend.id,
        created_by=admin_user.id,
    )
    target = Catalog(
        slug="raw_iceberg",
        name="raw_iceberg",
        polaris_name="raw_iceberg",
        storage_backend_id=backend.id,
        created_by=admin_user.id,
    )
    ws = Workspace(slug="ops", name="Ops")
    db_session.add_all([source, target, ws])
    await db_session.flush()
    db_session.add(WorkspaceMember(workspace_id=ws.id, user_id=admin_user.id, role="owner"))
    export = CatalogExport(
        source_catalog_id=source.id,
        target_catalog_id=target.id,
        target_name="raw_iceberg",
        target_storage_backend_id=backend.id,
        workspace_id=ws.id,
        status="completed",
        created_by=admin_user.id,
    )
    db_session.add(export)
    await db_session.commit()
    return Exported(source, target)


async def _export_rows(db_session) -> list[tuple]:
    """``(target_catalog_id, target_name)`` of every export, read fresh."""
    result = await db_session.execute(
        sa.select(CatalogExport.target_catalog_id, CatalogExport.target_name)
    )
    return [tuple(r) for r in result]


async def test_dropping_an_exports_target_keeps_the_export(
    client, db_session, exported, deprovisioned
):
    resp = await client.delete(f"/catalogs/{exported.target.id}")

    assert resp.status_code == 204
    assert deprovisioned == ["raw_iceberg"]
    assert await db_session.scalar(sa.select(sa.func.count()).select_from(Catalog)) == 1
    assert await _export_rows(db_session) == [(None, "raw_iceberg")]
    listed = await client.get(f"/catalogs/{exported.source.id}/exports")
    assert listed.status_code == 200
    [item] = listed.json()["items"]
    assert (item["target_catalog_id"], item["target_name"]) == (None, "raw_iceberg")


@pytest.mark.parametrize("state", ["pending", "copying"])
async def test_a_running_exports_target_is_not_dropped(
    client, db_session, exported, deprovisioned, state
):
    await db_session.execute(sa.update(CatalogExport).values(status=state))
    await db_session.commit()

    resp = await client.delete(f"/catalogs/{exported.target.id}")

    assert resp.status_code == 409
    assert "still running" in resp.json()["message"]
    assert deprovisioned == []
    assert await _export_rows(db_session) == [(exported.target.id, "raw_iceberg")]


async def test_a_failed_exports_target_can_be_dropped(client, db_session, exported, deprovisioned):
    """The engine's own advice after a failed copy is to drop the partial target."""
    await db_session.execute(sa.update(CatalogExport).values(status="failed"))
    await db_session.commit()

    assert (await client.delete(f"/catalogs/{exported.target.id}")).status_code == 204


async def test_dropping_the_source_removes_its_exports(client, db_session, exported, deprovisioned):
    resp = await client.delete(f"/catalogs/{exported.source.id}")

    assert resp.status_code == 204
    assert await _export_rows(db_session) == []


async def test_deleting_the_workspace_that_ran_an_export(client, db_session, exported):
    resp = await client.delete("/workspaces/ops")

    assert resp.status_code == 204
    assert await _export_rows(db_session) == []
    assert await db_session.scalar(sa.select(sa.func.count()).select_from(Catalog)) == 2
