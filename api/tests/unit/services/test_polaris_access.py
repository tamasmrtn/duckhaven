"""The login a workspace's agents use in Polaris: made once, limited to its catalogs."""

import asyncio
import uuid

import httpx
import pytest
import sqlalchemy as sa

from api.config import settings
from api.models.catalog import Catalog, WorkspaceCatalog
from api.models.catalog_migration import CatalogMigration
from api.models.storage_backend import StorageBackend
from api.models.user import Credential, User
from api.models.workspace import Workspace
from api.services import catalog as catalog_service
from api.services import polaris_access
from api.services.polaris import PolarisCatalog, PolarisError
from api.services.runtimes import AgentNotDispatchable
from api.services.workspace import delete_workspace


@pytest.fixture
async def admin_user(db_session):
    user = User(email="a@example.com", password_hash="x", name="A", role="admin")
    db_session.add(user)
    await db_session.commit()
    return user


@pytest.fixture
async def backend(db_session, admin_user):
    backend = StorageBackend(kind="object_store", name="s", root_uri="/s", created_by=admin_user.id)
    db_session.add(backend)
    await db_session.commit()
    return backend


@pytest.fixture
def make(db_session, admin_user, backend, fake_polaris):
    """``make(slug, *catalogs)``: a workspace with those Iceberg catalogs attached."""

    async def catalog(name: str) -> Catalog:
        fake_polaris.catalogs[name] = PolarisCatalog(name=name)
        row = Catalog(
            slug=name,
            name=name,
            polaris_name=name,
            storage_backend_id=backend.id,
            created_by=admin_user.id,
        )
        db_session.add(row)
        await db_session.flush()
        return row

    async def workspace(slug: str, *names: str) -> tuple[Workspace, list[Catalog]]:
        ws = Workspace(slug=slug, name=slug)
        db_session.add(ws)
        await db_session.flush()
        catalogs = [await catalog(n) for n in names]
        for c in catalogs:
            db_session.add(
                WorkspaceCatalog(workspace_id=ws.id, catalog_id=c.id, attached_by=admin_user.id)
            )
        await db_session.commit()
        return ws, catalogs

    workspace.catalog = catalog
    return workspace


async def test_a_workspace_gets_a_login_for_its_own_catalogs(db_session, make, fake_polaris):
    ours, catalogs = await make("ours", "sales", "ops")
    theirs, others = await make("theirs", "payroll")

    block = await polaris_access.build_polaris_block(db_session, ours.id, catalogs)
    other = await polaris_access.build_polaris_block(db_session, theirs.id, others)

    name = polaris_access.principal_name(ours.id)
    assert (block["client_id"], block["client_secret"]) == fake_polaris.principals[name]
    assert block["client_id"] != other["client_id"]
    assert {c for p, c in fake_polaris.agent_access if p == name} == {"sales", "ops"}


async def test_the_api_login_is_never_in_the_block(db_session, make):
    ws, catalogs = await make("ours", "sales")
    block = await polaris_access.build_polaris_block(db_session, ws.id, catalogs)
    assert settings.polaris_client_id not in block.values()
    assert settings.polaris_client_secret not in block.values()


async def test_later_dispatches_ask_neither_polaris_nor_the_database(
    db_session, db_engine, make, fake_polaris
):
    ws, catalogs = await make("ours", "sales")
    first = await polaris_access.build_polaris_block(db_session, ws.id, catalogs)
    fake_polaris.principal_calls.clear()
    statements: list[str] = []
    sa.event.listen(
        db_engine.sync_engine, "before_cursor_execute", lambda *a: statements.append(a[2])
    )

    assert await polaris_access.build_polaris_block(db_session, ws.id, catalogs) == first

    assert fake_polaris.principal_calls == [] and statements == []


async def test_a_restarted_api_uses_the_stored_login(db_session, make, fake_polaris):
    ws, catalogs = await make("ours", "sales")
    first = await polaris_access.build_polaris_block(db_session, ws.id, catalogs)
    polaris_access.use_client(fake_polaris)
    assert await polaris_access.build_polaris_block(db_session, ws.id, catalogs) == first


async def test_a_workspace_without_iceberg_catalogs_gets_no_login(db_session, make, fake_polaris):
    ws, _ = await make("lake")
    block = await polaris_access.build_polaris_block(db_session, ws.id, [])
    assert block == {"endpoint": settings.agent_polaris_base_url}
    assert fake_polaris.principals == {}


async def test_the_block_names_the_address_agents_reach(db_session, make, monkeypatch):
    """The control plane's own address is usually in-cluster, and a remote agent
    cannot use it; ELASTIC_AGENT_POLARIS_BASE_URL is the one it can."""
    monkeypatch.setattr(settings, "elastic_agent_polaris_base_url", "https://polaris.example.com")
    ws, catalogs = await make("ours", "sales")
    block = await polaris_access.build_polaris_block(db_session, ws.id, catalogs)
    assert block["endpoint"] == "https://polaris.example.com"


async def test_a_migrated_catalog_is_granted_where_it_is_now(db_session, make, fake_polaris):
    ws, [sales] = await make("ours", "sales")
    await polaris_access.build_polaris_block(db_session, ws.id, [sales])
    fake_polaris.catalogs["sales__m1"] = PolarisCatalog(name="sales__m1")
    sales.polaris_name = "sales__m1"
    await db_session.commit()

    await polaris_access.build_polaris_block(db_session, ws.id, [sales])

    assert (polaris_access.principal_name(ws.id), "sales__m1") in fake_polaris.agent_access


async def test_attaching_grants_and_detaching_revokes(
    db_session, make, fake_polaris, admin_user, backend
):
    ws, [sales] = await make("ours", "sales")
    await polaris_access.build_polaris_block(db_session, ws.id, [sales])
    name = polaris_access.principal_name(ws.id)
    ops = await make.catalog("ops")

    await catalog_service.attach_catalog(
        db_session, workspace=ws, catalog=ops, attached_by=admin_user.id
    )
    assert (name, "ops") in fake_polaris.agent_access

    # The copy a migration keeps for its retention window is shut off with it.
    fake_polaris.agent_access.add((name, "ops_before"))
    db_session.add(
        CatalogMigration(
            catalog_id=ops.id,
            source_storage_backend_id=backend.id,
            target_storage_backend_id=backend.id,
            source_polaris_name="ops_before",
            status="completed",
            created_by=admin_user.id,
        )
    )
    await db_session.flush()
    await catalog_service.detach_catalog(db_session, workspace=ws, catalog=ops)
    assert fake_polaris.agent_access == {(name, "sales")}


async def test_a_detach_polaris_did_not_apply_fails(db_session, make, fake_polaris):
    ws, [sales] = await make("ours", "sales")
    await polaris_access.build_polaris_block(db_session, ws.id, [sales])
    fake_polaris.raise_on_principals = PolarisError("down")
    with pytest.raises(PolarisError):
        await catalog_service.detach_catalog(db_session, workspace=ws, catalog=sales)


async def test_deleting_a_workspace_removes_its_login(db_session, make, fake_polaris):
    ws, catalogs = await make("ours", "sales")
    await polaris_access.build_polaris_block(db_session, ws.id, catalogs)
    await delete_workspace(db_session, ws)
    assert fake_polaris.principals == {} and fake_polaris.agent_access == set()
    assert (await db_session.scalars(sa.select(Credential))).all() == []


@pytest.mark.parametrize("error", [PolarisError("down"), httpx.ConnectError("refused")])
async def test_no_login_and_no_polaris_refuses_the_work(db_session, make, fake_polaris, error):
    ws, catalogs = await make("ours", "sales")
    fake_polaris.raise_on_principals = error
    with pytest.raises(AgentNotDispatchable) as refused:
        await polaris_access.build_polaris_block(db_session, ws.id, catalogs)
    assert (refused.value.code, refused.value.status) == ("polaris_unavailable", 503)


async def test_a_stored_login_is_sent_while_polaris_is_down(db_session, make, fake_polaris):
    ws, catalogs = await make("ours", "sales")
    first = await polaris_access.build_polaris_block(db_session, ws.id, catalogs)
    polaris_access.use_client(fake_polaris)
    fake_polaris.raise_on_principals = PolarisError("down")
    assert await polaris_access.build_polaris_block(db_session, ws.id, catalogs) == first


async def test_a_login_polaris_lost_is_replaced(db_session, make, fake_polaris, monkeypatch):
    ws, catalogs = await make("ours", "sales")
    first = await polaris_access.build_polaris_block(db_session, ws.id, catalogs)
    fake_polaris.principals.clear()
    fake_polaris.agent_access.clear()
    monkeypatch.setattr(polaris_access, "_RECHECK_S", -1.0)

    # The dispatch that notices is not held up by the check.
    assert await polaris_access.build_polaris_block(db_session, ws.id, catalogs) == first
    await asyncio.gather(*polaris_access._rechecks)

    second = await polaris_access.build_polaris_block(db_session, ws.id, catalogs)
    assert second["client_id"] != first["client_id"]
    assert fake_polaris.agent_access == {(polaris_access.principal_name(ws.id), "sales")}
    assert await db_session.scalar(sa.select(sa.func.count()).select_from(Credential)) == 1


async def test_a_catalog_polaris_lacks_does_not_hold_up_the_others(db_session, make, fake_polaris):
    ws, catalogs = await make("ours", "sales", "gone")
    del fake_polaris.catalogs["gone"]
    block = await polaris_access.build_polaris_block(db_session, ws.id, catalogs)
    assert block["client_id"]
    assert fake_polaris.agent_access == {(polaris_access.principal_name(ws.id), "sales")}


def test_principal_names_are_per_workspace():
    assert polaris_access.principal_name(uuid.uuid4()) != polaris_access.principal_name(
        uuid.uuid4()
    )
