"""A workspace's Polaris login against a real Polaris: what it opens, and when it stops.

Polaris decides these, so only a live one can show that a login is limited. Postgres
is real too, for the lock that keeps two dispatches from creating two logins.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker
from testkit.polaris import CATALOG_API, MGMT_API, access_token

from api.models.catalog import Catalog, WorkspaceCatalog
from api.models.storage_backend import StorageBackend
from api.models.user import Credential
from api.models.workspace import Workspace
from api.services import catalog as catalog_service
from api.services import polaris_access
from api.services.workspace import delete_workspace

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def two_workspaces(
    db_session, admin_user, polaris, s3_catalog_storage, unique_name
) -> AsyncIterator[tuple[tuple[Workspace, Catalog], tuple[Workspace, Catalog]]]:
    """Two workspaces with one Iceberg catalog each, which has a schema ``s``."""
    polaris_access.use_client(polaris)
    bucket, extra = s3_catalog_storage
    backend = StorageBackend(kind="object_store", name="s", root_uri="/s", created_by=admin_user.id)
    db_session.add(backend)
    await db_session.flush()
    made = []
    for suffix in ("a", "b"):
        name = f"{unique_name}_{suffix}"
        await polaris.create_catalog(
            name, storage_type="S3", base_location=f"{bucket}/{name}", extra_storage=extra
        )
        await polaris.ensure_catalog_access(name)
        await polaris.create_schema(name, "s")
        workspace = Workspace(slug=name, name=name)
        catalog = Catalog(
            slug=name,
            name=name,
            polaris_name=name,
            storage_backend_id=backend.id,
            created_by=admin_user.id,
        )
        db_session.add_all([workspace, catalog])
        await db_session.flush()
        db_session.add(
            WorkspaceCatalog(
                workspace_id=workspace.id, catalog_id=catalog.id, attached_by=admin_user.id
            )
        )
        made.append((workspace, catalog))
    await db_session.commit()
    names = [(w.id, c.polaris_name) for w, c in made]
    yield tuple(made)
    for workspace_id, name in names:
        await polaris.delete_principal(polaris_access.principal_name(workspace_id))
        for schema in await polaris.list_schemas(name):
            for table in await polaris.list_tables(name, schema.name):
                await polaris.delete_table(name, schema.name, table.name)
            await polaris.delete_schema(name, schema.name)
        # Also shows that a catalog agents had access to can still be dropped.
        await polaris.delete_catalog_access(name)
        await polaris.delete_catalog(name)


@pytest_asyncio.fixture
async def signed_in(db_session, polaris_base_url) -> AsyncIterator:
    """``await signed_in(workspace, catalog)``: an HTTP client with that workspace's login."""
    clients: list[httpx.AsyncClient] = []

    async def sign_in(workspace: Workspace, *catalogs: Catalog) -> httpx.AsyncClient:
        block = await polaris_access.build_polaris_block(db_session, workspace.id, catalogs)
        client = httpx.AsyncClient(base_url=polaris_base_url)
        clients.append(client)
        token = await access_token(client, (block["client_id"], block["client_secret"]))
        client.headers["Authorization"] = f"Bearer {token}"
        return client

    yield sign_in
    for client in clients:
        await client.aclose()


def _table(name: str) -> dict:
    field = {"id": 1, "name": "id", "type": "long", "required": False}
    return {"name": name, "schema": {"type": "struct", "fields": [field]}}


async def test_a_login_opens_its_workspace_s_catalogs_only(two_workspaces, signed_in):
    (ours, sales), (_, payroll) = two_workspaces
    client = await signed_in(ours, sales)
    mine = f"{CATALOG_API}/{sales.polaris_name}/namespaces"
    other = f"{CATALOG_API}/{payroll.polaris_name}/namespaces"

    assert (await client.post(f"{mine}/s/tables", json=_table("t"))).status_code == 200
    assert (await client.get(f"{mine}/s/tables/t")).status_code == 200
    assert (await client.post(mine, json={"namespace": ["extra"]})).status_code == 200

    assert (await client.get(other)).status_code == 403
    assert (await client.get(f"{other}/s/tables")).status_code == 403
    assert (await client.post(f"{other}/s/tables", json=_table("t"))).status_code == 403


async def test_a_login_cannot_change_who_has_access(two_workspaces, signed_in):
    (ours, sales), (_, payroll) = two_workspaces
    client = await signed_in(ours, sales)
    principal = polaris_access.principal_name(ours.id)

    for path in ("principals", "catalogs", f"catalogs/{sales.polaris_name}/catalog-roles"):
        assert (await client.get(f"{MGMT_API}/{path}")).status_code == 403, path
    granted = await client.put(
        f"{MGMT_API}/principal-roles/{principal}/catalog-roles/{payroll.polaris_name}",
        json={"catalogRole": {"name": "duckhaven_agent"}},
    )
    assert granted.status_code in (403, 404)


async def test_a_detach_stops_a_token_already_issued(
    two_workspaces, signed_in, db_session, admin_user
):
    (ours, sales), _ = two_workspaces
    client = await signed_in(ours, sales)
    namespaces = f"{CATALOG_API}/{sales.polaris_name}/namespaces"
    assert (await client.get(namespaces)).status_code == 200

    await catalog_service.detach_catalog(db_session, workspace=ours, catalog=sales)
    await db_session.commit()
    assert (await client.get(namespaces)).status_code == 403

    await catalog_service.attach_catalog(
        db_session, workspace=ours, catalog=sales, attached_by=admin_user.id
    )
    await db_session.commit()
    assert (await client.get(namespaces)).status_code == 200


async def test_deleting_the_workspace_stops_its_token(two_workspaces, signed_in, db_session):
    (ours, sales), _ = two_workspaces
    client = await signed_in(ours, sales)
    await delete_workspace(db_session, ours)
    resp = await client.get(f"{CATALOG_API}/{sales.polaris_name}/namespaces")
    assert resp.status_code in (401, 403)


async def test_replicas_that_dispatch_at_once_share_one_login(two_workspaces, db_session):
    (ours, sales), _ = two_workspaces
    sessionmaker = async_sessionmaker(db_session.bind, expire_on_commit=False)

    async def dispatch() -> tuple[str, str]:
        async with sessionmaker() as db:
            # Past the cache, as another replica's process is.
            access = await polaris_access._ensure(db, ours.id)
            await db.commit()
            return access.client_id, access.client_secret

    logins = await asyncio.gather(*(dispatch() for _ in range(5)))

    assert len(set(logins)) == 1
    assert await db_session.scalar(sa.select(sa.func.count()).select_from(Credential)) == 1
