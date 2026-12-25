"""The queries on a statement's path are built once and take their values as
parameters: each call must answer for its own arguments."""

import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import event

from api.models.catalog import Catalog, WorkspaceCatalog
from api.models.storage_backend import StorageBackend
from api.models.workspace import Workspace, WorkspaceMember
from api.services import grants, rbac, workspace

pytestmark = pytest.mark.asyncio


async def _workspace_with_catalog(db, user_id, name: str, *, access_mode: str) -> tuple:
    ws = Workspace(slug=name, name=name)
    backend = StorageBackend(name=name, kind="s3", root_uri=f"s3://{name}", created_by=user_id)
    db.add_all([ws, backend])
    await db.flush()
    catalog = Catalog(
        name=name, slug=name, polaris_name=name, storage_backend_id=backend.id, created_by=user_id
    )
    db.add(catalog)
    await db.flush()
    db.add_all(
        [
            WorkspaceCatalog(
                workspace_id=ws.id,
                catalog_id=catalog.id,
                attached_by=user_id,
                access_mode=access_mode,
            ),
            WorkspaceMember(workspace_id=ws.id, user_id=user_id, role="writer"),
        ]
    )
    await db.commit()
    return ws, catalog


async def test_each_call_answers_for_its_own_workspace(db_session):
    user_id = uuid.uuid4()
    one, first = await _workspace_with_catalog(db_session, user_id, "one", access_mode="open")
    two, second = await _workspace_with_catalog(db_session, user_id, "two", access_mode="scoped")

    for ws, catalog in ((one, first), (two, second)):
        assert (await workspace.get_workspace(db_session, ws.slug)).id == ws.id
        assert (await workspace.get_workspace(db_session, str(ws.id))).id == ws.id
        member = await workspace.assert_workspace_member(db_session, ws.id, user_id)
        assert member.workspace_id == ws.id
        attached = await workspace.resolve_workspace_catalogs(db_session, ws.id)
        assert [c.id for c in attached] == [catalog.id]

    assert await grants.scoped_catalog_ids(db_session, one.id, [first]) == set()
    assert await grants.scoped_catalog_ids(db_session, two.id, [first, second]) == {second.id}
    assert await rbac._role_permissions(db_session, "nobody") == set()


async def test_resolve_catalog_reads_the_catalog_and_its_backend_in_one_statement(
    db_session, db_engine
):
    user_id = uuid.uuid4()
    one, first = await _workspace_with_catalog(db_session, user_id, "one", access_mode="open")
    _, second = await _workspace_with_catalog(db_session, user_id, "two", access_mode="open")
    db_session.expunge_all()
    statements: list[str] = []
    event.listen(
        db_engine.sync_engine,
        "before_cursor_execute",
        lambda conn, cursor, statement, *_: statements.append(statement),
    )

    found = await workspace.resolve_catalog(db_session, one.id, first.slug)

    assert (found.id, found.storage_backend.name, found.ducklake_credential) == (
        first.id,
        "one",
        None,
    )
    assert len(statements) == 1
    with pytest.raises(HTTPException) as missing:
        await workspace.resolve_catalog(db_session, one.id, second.slug)
    assert missing.value.status_code == 404
