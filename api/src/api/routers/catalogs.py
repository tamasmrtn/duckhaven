"""Catalog lifecycle endpoints: list / create / attach / detach / drop.

Catalogs are decoupled, first-class entities bound to workspaces M:N.
Create/attach/detach require workspace `owner`. Attaching an *existing* catalog
also requires its creator or `catalogs:admin`, the same gate as a global drop,
which is refused while any binding remains.
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from api.config import settings
from api.deps import get_current_user, get_db, get_polaris_client, require_permission
from api.models.catalog import (
    KIND_DUCKLAKE,
    KIND_ICEBERG_POLARIS,
    Catalog,
    WorkspaceCatalog,
)
from api.models.catalog_export import CatalogExport
from api.models.catalog_grant import CatalogGrant
from api.models.catalog_migration import CatalogMigration
from api.models.sql_session import SqlSession
from api.models.storage_backend import StorageBackend
from api.models.user import User
from api.schemas.catalog_export import CatalogExportOut, ExportStartRequest
from api.schemas.catalog_mgmt import (
    CatalogAttachRequest,
    CatalogCapabilitiesOut,
    CatalogCreate,
    CatalogKindOut,
    CatalogOut,
)
from api.schemas.catalog_migration import (
    CatalogMigrationEventOut,
    CatalogMigrationOut,
    CatalogMigrationScalarOut,
    CatalogMigrationTableOut,
    MigrationStartRequest,
)
from api.schemas.page import Page
from api.services import catalog as catalog_service
from api.services import query as query_service
from api.services.audit import record
from api.services.audit.events import (
    record_catalog_attached,
    record_catalog_created,
    record_catalog_grant,
    record_catalog_grants_removed,
    record_permission_denied,
)
from api.services.catalog_backends import CatalogBackendError, capabilities_for
from api.services.export import ACTIVE_STATUSES as EXPORT_ACTIVE
from api.services.migration import service as migration_service
from api.services.paging import paginate
from api.services.permissions import Permission
from api.services.polaris import PolarisClient
from api.services.rbac import has_permission
from api.services.sql_sessions.service import close_revoked_sessions
from api.services.workspace import (
    assert_workspace_member,
    default_object_store_backend,
    get_workspace,
    resolve_catalog,
    resolve_workspace_catalogs,
)

logger = logging.getLogger(__name__)

router = APIRouter()


async def _administers(db: AsyncSession, user: User, catalog: Catalog) -> bool:
    """Whether ``user`` may administer ``catalog``: its creator, or `catalogs:admin`."""
    return catalog.created_by == user.id or await has_permission(
        db, user, Permission.CATALOGS_ADMIN
    )


async def _assert_may_choose_backend(db: AsyncSession, user: User, detail: str) -> None:
    """Naming a storage backend takes `storage:manage`, as registering one does.

    A catalog on a backend gets its bucket and credentials. Every member of a
    workspace attaching one of its catalogs can read the backend's id, so the id
    alone must not be enough. Checked before the id is looked up, so a refusal
    does not say whether it exists.
    """
    if not await has_permission(db, user, Permission.STORAGE_MANAGE):
        await record_permission_denied(db, Permission.STORAGE_MANAGE.value)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


async def _catalog_for_admin(db: AsyncSession, user: User, catalog_id: uuid.UUID) -> Catalog:
    """Load a catalog, enforcing the same creator-or-admin gate as drop."""
    catalog = await db.get(Catalog, catalog_id)
    if catalog is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    if not await _administers(db, user, catalog):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)
    return catalog


async def _inherited_access_mode(db: AsyncSession, catalog_id: uuid.UUID) -> str:
    """The access mode a new attachment of an existing catalog starts in.

    ``scoped`` when any workspace attaches the catalog scoped, or when it carries
    grants (which only a scoped attachment reads), so sharing a restricted
    catalog never opens it to the new workspace's members. Otherwise ``open``,
    the default. The workspace owner can change it afterwards.
    """
    scoped = await db.scalar(
        select(func.count())
        .select_from(WorkspaceCatalog)
        .where(WorkspaceCatalog.catalog_id == catalog_id, WorkspaceCatalog.access_mode == "scoped")
    )
    if scoped:
        return "scoped"
    grants = await db.scalar(
        select(func.count()).select_from(CatalogGrant).where(CatalogGrant.catalog_id == catalog_id)
    )
    return "scoped" if grants else "open"


@router.post("/admin/catalogs/ducklake/reconcile-roles")
async def reconcile_ducklake_roles(
    _: User = Depends(require_permission(Permission.CATALOGS_ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, int]:
    """Create any DuckLake login role that does not exist yet.

    Post-upgrade step: the Alembic migration can only write credential rows, not
    roles in the catalog database. Idempotent; also repairs a dropped role and
    re-applies each catalog's stored password, which browsing does not.
    """
    from api.models.user import Credential
    from api.services.catalog_backends.ducklake import DuckLakeCatalogBackend, new_role_password

    catalogs = (
        (
            await db.execute(
                select(Catalog)
                .where(Catalog.kind == KIND_DUCKLAKE)
                .options(selectinload(Catalog.ducklake_credential))
            )
        )
        .scalars()
        .all()
    )
    backend = DuckLakeCatalogBackend()
    reconciled = 0
    for catalog in catalogs:
        if catalog.ducklake_credential is None:
            db.add(
                Credential(kind="ducklake_role", token=new_role_password(), catalog_id=catalog.id)
            )
            await db.flush()
            await db.refresh(catalog, attribute_names=["ducklake_credential"])
        try:
            await backend.ensure(catalog, reset_password=True)
        except CatalogBackendError as exc:
            logger.warning("Could not reconcile DuckLake role for %s: %s", catalog.slug, exc)
            continue
        reconciled += 1
    record(
        db,
        "catalog.ducklake_roles_reconcile",
        details={"catalogs": len(catalogs), "reconciled": reconciled},
    )
    await db.commit()
    return {"catalogs": len(catalogs), "reconciled": reconciled}


@router.post("/catalogs/{catalog_id}/ducklake/rotate-role")
async def rotate_ducklake_role(
    catalog_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """Give this catalog's PostgreSQL role a new password.

    Open SQL sessions keep their authenticated connections and are counted in
    the response, not closed.
    """
    from api.models.sql_session import SqlSession
    from api.models.user import Credential
    from api.services.catalog_backends.ducklake import DuckLakeCatalogBackend, new_role_password

    catalog = await _catalog_for_admin(db, user, catalog_id)
    if catalog.kind != KIND_DUCKLAKE:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Catalog '{catalog.slug}' is not a DuckLake catalog.",
        )

    credential = (
        await db.execute(
            select(Credential).where(
                Credential.catalog_id == catalog.id, Credential.kind == "ducklake_role"
            )
        )
    ).scalar_one_or_none()
    if credential is None:
        credential = Credential(kind="ducklake_role", catalog_id=catalog.id)
        db.add(credential)
    credential.token = new_role_password()
    await db.flush()
    await db.refresh(catalog, attribute_names=["ducklake_credential"])

    await DuckLakeCatalogBackend().ensure(catalog, reset_password=True)
    record(db, "catalog.ducklake_role_rotate", target_id=catalog.id, target_name=catalog.slug)
    await db.commit()

    # A session attaches every catalog in its workspace, not just the active one.
    open_sessions = await db.scalar(
        select(func.count())
        .select_from(SqlSession)
        .join(WorkspaceCatalog, WorkspaceCatalog.workspace_id == SqlSession.workspace_id)
        .where(
            WorkspaceCatalog.catalog_id == catalog.id,
            SqlSession.status.in_(("open", "opening")),
        )
    )
    return {"rotated": True, "open_sessions": int(open_sessions or 0)}


@router.post(
    "/catalogs/{catalog_id}/exports",
    response_model=CatalogExportOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_export(
    catalog_id: uuid.UUID,
    body: ExportStartRequest,
    workspace: str = Query(..., description="Workspace to attach the new catalog to"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CatalogExportOut:
    """Copy this DuckLake catalog's current state (not its history) into a new Iceberg one.

    Requires the catalog's creator or `catalogs:admin`, `owner` on the target
    workspace, and `storage:manage` for the target backend.
    """
    catalog = await _catalog_for_admin(db, user, catalog_id)
    if not capabilities_for(catalog.kind).supports_iceberg_export:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"A {catalog.kind} catalog cannot be exported to Iceberg.",
        )
    ws = await get_workspace(db, workspace)
    await assert_workspace_member(db, ws.id, user.id, min_role="owner")
    await _assert_may_choose_backend(
        db, user, "Exporting to a storage backend needs the storage:manage permission."
    )

    existing = await db.scalar(
        select(CatalogExport.id).where(
            CatalogExport.source_catalog_id == catalog.id,
            CatalogExport.status.in_(EXPORT_ACTIVE),
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An export of this catalog is already running.",
        )
    # The copy runs moments from now on a connected agent, which the export engine
    # never starts: refuse here, while the caller can still start compute and retry.
    if await query_service.pick_agent_for(db, ws, principal_id=user.id) is None:
        raise await query_service.no_agent_error(
            db, ws, principal_id=user.id, fallback="No compute is running to export this catalog."
        )

    export = CatalogExport(
        source_catalog_id=catalog.id,
        target_name=body.target_name,
        target_storage_backend_id=body.target_storage_backend_id,
        workspace_id=ws.id,
        created_by=user.id,
    )
    db.add(export)
    await db.flush()
    record(
        db,
        "catalog.export",
        target_id=catalog.id,
        target_name=catalog.slug,
        workspace=ws,
        details={
            "export_id": str(export.id),
            "target_name": body.target_name,
            "target_storage_backend_id": str(body.target_storage_backend_id),
        },
    )
    await db.commit()
    await db.refresh(export)
    return CatalogExportOut.model_validate(export, from_attributes=True)


@router.get("/catalogs/{catalog_id}/exports", response_model=Page[CatalogExportOut])
async def list_exports(
    catalog_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Page[CatalogExportOut]:
    """Export history for a catalog, newest first."""
    await _catalog_for_admin(db, user, catalog_id)
    rows, next_cursor, has_more = await paginate(
        db,
        select(CatalogExport).where(CatalogExport.source_catalog_id == catalog_id),
        sort=[CatalogExport.created_at.desc(), CatalogExport.id.desc()],
        limit=limit,
        cursor=cursor,
    )
    return Page[CatalogExportOut](
        items=[CatalogExportOut.model_validate(r[0], from_attributes=True) for r in rows],
        cursor=next_cursor,
        has_more=has_more,
    )


@router.post("/catalogs/{catalog_id}/exports/{export_id}/cancel", response_model=CatalogExportOut)
async def cancel_export(
    catalog_id: uuid.UUID,
    export_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CatalogExportOut:
    """Ask a running export to stop. A dispatched copy leaves a partial target behind."""
    await _catalog_for_admin(db, user, catalog_id)
    export = await db.get(CatalogExport, export_id)
    if export is None or export.source_catalog_id != catalog_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    if export.status not in EXPORT_ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=f"Export is already {export.status}."
        )
    export.cancel_requested = True
    await db.commit()
    await db.refresh(export)
    return CatalogExportOut.model_validate(export, from_attributes=True)


def _migration_out(migration, *, include_tables: bool = False) -> CatalogMigrationOut:
    # Validated via the scalar-only schema first: the full schema declares
    # ``tables``, and pydantic's from_attributes mode reads every declared field,
    # which would lazy-load the relationship even when it isn't loaded/requested.
    scalars = CatalogMigrationScalarOut.model_validate(migration)
    out = CatalogMigrationOut(**scalars.model_dump())
    if include_tables:
        out.tables = [CatalogMigrationTableOut.model_validate(t) for t in migration.tables]
    return out


async def _binding_count(db: AsyncSession, catalog_id: uuid.UUID) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(WorkspaceCatalog)
            .where(WorkspaceCatalog.catalog_id == catalog_id)
        )
        or 0
    )


async def _binding_counts(db: AsyncSession, catalog_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    """:func:`_binding_count` for a listing: one grouped query rather than one per
    catalog. A catalog with no attachment has no row to group, so it counts 0."""
    if not catalog_ids:
        return {}
    rows = await db.execute(
        select(WorkspaceCatalog.catalog_id, func.count())
        .where(WorkspaceCatalog.catalog_id.in_(catalog_ids))
        .group_by(WorkspaceCatalog.catalog_id)
    )
    counts = {catalog_id: count for catalog_id, count in rows}
    return {catalog_id: counts.get(catalog_id, 0) for catalog_id in catalog_ids}


def _capabilities_out(kind: str) -> CatalogCapabilitiesOut | None:
    """This kind's capabilities, or None for a kind this build does not know."""
    try:
        caps = capabilities_for(kind)
    except CatalogBackendError:
        return None
    return CatalogCapabilitiesOut(
        supports_storage_migration=caps.supports_storage_migration,
        external_engine_readable=caps.external_engine_readable,
        supports_maintenance_apply=caps.supports_maintenance_apply,
        supports_iceberg_export=caps.supports_iceberg_export,
        supports_agentless_ddl=caps.supports_agentless_ddl,
        supported_storage_kinds=list(caps.supported_storage_kinds),
    )


def _catalog_out(
    catalog: Catalog,
    *,
    is_default: bool = False,
    attached_workspaces: int | None = None,
    access_mode: str = "open",
) -> CatalogOut:
    return CatalogOut(
        id=catalog.id,
        slug=catalog.slug,
        name=catalog.name,
        kind=catalog.kind,
        polaris_name=catalog.polaris_name,
        metadata_schema=catalog.metadata_schema,
        capabilities=_capabilities_out(catalog.kind),
        storage_backend_id=catalog.storage_backend_id,
        storage_backend_kind=catalog.storage_backend.kind,
        storage_backend_name=catalog.storage_backend.name,
        storage_backend_root_uri=catalog.storage_backend.root_uri,
        created_at=catalog.created_at,
        is_default=is_default,
        attached_workspaces=attached_workspaces,
        access_mode=access_mode,
    )


_KIND_LABELS = {
    KIND_ICEBERG_POLARIS: "Apache Iceberg + Polaris",
    KIND_DUCKLAKE: "DuckLake",
}


@router.get("/catalog-kinds", response_model=list[CatalogKindOut])
async def list_catalog_kinds(_: User = Depends(get_current_user)) -> list[CatalogKindOut]:
    """The catalog kinds this deployment knows, with capabilities and availability."""
    out: list[CatalogKindOut] = []
    for kind in (KIND_ICEBERG_POLARIS, KIND_DUCKLAKE):
        available = kind != KIND_DUCKLAKE or settings.ducklake_enabled
        out.append(
            CatalogKindOut(
                kind=kind,
                label=_KIND_LABELS[kind],
                available=available,
                unavailable_reason=(
                    None
                    if available
                    else "Not enabled on this deployment (set DUCKLAKE_ENABLED=true)."
                ),
                capabilities=_capabilities_out(kind),  # type: ignore[arg-type]
            )
        )
    return out


@router.get("/catalogs", response_model=list[CatalogOut])
async def list_all_catalogs(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[CatalogOut]:
    """The catalogs the caller may attach to a workspace: every catalog for
    `catalogs:admin`, otherwise the ones they created. The source for the attach
    picker."""
    admin = await has_permission(db, user, Permission.CATALOGS_ADMIN)
    catalogs = await catalog_service.list_attachable(db, created_by=None if admin else user.id)
    counts = await _binding_counts(db, [c.id for c in catalogs])
    return [_catalog_out(c, attached_workspaces=counts[c.id]) for c in catalogs]


@router.get("/workspaces/{workspace}/catalogs", response_model=list[CatalogOut])
async def list_workspace_catalogs(
    ws: Annotated[str, Path(alias="workspace")],
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[CatalogOut]:
    """The catalogs attached to this workspace, with which one is the default.

    Catalogs are shared M:N, so one may be attached to several workspaces; the
    per-attachment access mode returned here is this workspace's, not the
    catalog's."""
    workspace = await get_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    await assert_workspace_member(db, workspace.id, user.id)
    catalogs = await resolve_workspace_catalogs(db, workspace.id)
    links = list(
        (
            await db.execute(
                select(WorkspaceCatalog).where(
                    WorkspaceCatalog.workspace_id == workspace.id,
                )
            )
        )
        .scalars()
        .all()
    )
    defaults = {link.catalog_id for link in links if link.is_default}
    modes = {link.catalog_id: link.access_mode for link in links}
    counts = await _binding_counts(db, [c.id for c in catalogs])
    return [
        _catalog_out(
            c,
            is_default=c.id in defaults,
            attached_workspaces=counts[c.id],
            access_mode=modes.get(c.id, "open"),
        )
        for c in catalogs
    ]


@router.post(
    "/workspaces/{workspace}/catalogs",
    response_model=CatalogOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_workspace_catalog(
    ws: Annotated[str, Path(alias="workspace")],
    body: CatalogCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    polaris: PolarisClient = Depends(get_polaris_client),
) -> CatalogOut:
    """Create a new catalog and attach it to the workspace."""
    workspace = await get_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    await assert_workspace_member(db, workspace.id, user.id, min_role="owner")

    if body.storage_backend_id is None:
        backend = default_object_store_backend(body.name, user.id)
        db.add(backend)
        await db.flush()
    else:
        await _assert_may_choose_backend(
            db,
            user,
            "Choosing a storage backend needs the storage:manage permission. "
            "Leave storage_backend_id out to use bundled object storage.",
        )
        backend = await db.get(StorageBackend, body.storage_backend_id)
        if backend is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Unknown storage backend"
            )

    catalog = await catalog_service.create_catalog(
        db, polaris, name=body.name, backend=backend, created_by=user.id, kind=body.kind
    )
    link = await catalog_service.attach_catalog(
        db,
        workspace=workspace,
        catalog=catalog,
        attached_by=user.id,
        access_mode=body.access_mode,
    )
    await db.flush()
    record_catalog_created(db, catalog, workspace=workspace, link=link, backend=backend)
    if body.access_mode == "scoped":
        # Seed the creator a catalog-level writer grant. Unlike per-agent access,
        # a scoped catalog has no bypass at all -- `grants.access_tier` returns
        # None without a covering grant no matter the workspace role, and the role
        # only caps. Creating one scoped would otherwise produce a catalog that
        # nobody, including the owner who just made it, can see or use.
        seeded = CatalogGrant(
            user_id=user.id,
            catalog_id=catalog.id,
            schema_name=None,
            table_name=None,
            tier="writer",
            created_by=user.id,
        )
        db.add(seeded)
        await db.flush()
        await record_catalog_grant(
            db,
            "catalog_grant.create",
            grant_id=seeded.id,
            user_id=user.id,
            catalog=catalog,
            schema=None,
            table=None,
            workspace=workspace,
            after="writer",
            reason="creator_of_scoped_catalog",
        )
    await db.commit()
    await db.refresh(catalog, attribute_names=["storage_backend"])
    return _catalog_out(
        catalog,
        is_default=link.is_default,
        attached_workspaces=1,
        access_mode=link.access_mode,
    )


async def _attachment(
    db: AsyncSession, workspace_id: uuid.UUID, catalog_id: uuid.UUID
) -> WorkspaceCatalog | None:
    """This workspace's attachment of one catalog, if it has one."""
    return (
        await db.execute(
            select(WorkspaceCatalog).where(
                WorkspaceCatalog.workspace_id == workspace_id,
                WorkspaceCatalog.catalog_id == catalog_id,
            )
        )
    ).scalar_one_or_none()


@router.put(
    "/workspaces/{workspace}/catalogs/{catalog}",
    response_model=CatalogOut,
    responses={
        200: {"description": "The catalog was already attached; the attachment was updated."},
        201: {"description": "The catalog was attached to the workspace."},
    },
)
async def attach_workspace_catalog(
    ws: Annotated[str, Path(alias="workspace")],
    catalog: str,
    body: CatalogAttachRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CatalogOut:
    """Attach an existing catalog to the workspace, or update the attachment.

    A membership write, so it is a PUT on the membership's own address -- the
    same one DELETE detaches -- rather than an action. Idempotent: 201 the first
    time, 200 when it was already attached. Catalogs are shared M:N, so this
    binds an existing catalog rather than creating one.

    Workspace owner only. A new attachment also needs the catalog's creator or
    `catalogs:admin`: owning a workspace cannot be what lets a catalog into it,
    or every owner would reach every catalog. It starts in the mode the catalog
    is already restricted by (see :func:`_inherited_access_mode`).
    """
    workspace = await get_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    await assert_workspace_member(db, workspace.id, user.id, min_role="owner")
    found = (
        await db.execute(
            select(Catalog)
            .where(Catalog.slug == catalog)
            .options(selectinload(Catalog.storage_backend))
        )
    ).scalar_one_or_none()
    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Catalog not found")
    link = await _attachment(db, workspace.id, found.id)

    if link is None:
        if not await _administers(db, user, found):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Only the creator of catalog '{found.slug}' or an admin with "
                    "catalogs:admin can attach it to a workspace."
                ),
            )
        try:
            link = await catalog_service.attach_catalog(
                db,
                workspace=workspace,
                catalog=found,
                attached_by=user.id,
                make_default=body.make_default,
                access_mode=await _inherited_access_mode(db, found.id),
            )
        except IntegrityError:
            # Two concurrent first attaches: the loser lost the race to the
            # composite primary key, not to a client error. A PUT is idempotent,
            # so it reports what the winner created rather than failing.
            await db.rollback()
            link = await _attachment(db, workspace.id, found.id)
        else:
            response.status_code = status.HTTP_201_CREATED
            response.headers["Location"] = f"/api/workspaces/{ws}/catalogs/{found.slug}"
            record_catalog_attached(db, found, workspace=workspace, link=link)

    if link is not None and body.make_default != link.is_default:
        # A PUT replaces state, so the body decides -- including turning the
        # default off. Clearing it promotes another attachment, because a
        # workspace with catalogs always has a default.
        await catalog_service.set_default_catalog(
            db, workspace_id=workspace.id, link=link, is_default=body.make_default
        )
    await db.commit()
    return _catalog_out(
        found,
        is_default=link.is_default,
        attached_workspaces=await _binding_count(db, found.id),
        access_mode=link.access_mode,
    )


@router.delete("/workspaces/{workspace}/catalogs/{catalog}", status_code=status.HTTP_204_NO_CONTENT)
async def detach_workspace_catalog(
    ws: Annotated[str, Path(alias="workspace")],
    catalog: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Detach a catalog from the workspace (it survives for other workspaces)."""
    workspace = await get_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    await assert_workspace_member(db, workspace.id, user.id, min_role="owner")
    cat = await resolve_catalog(db, workspace.id, catalog)
    link = await _attachment(db, workspace.id, cat.id)
    mode = link.access_mode if link is not None else None
    await catalog_service.detach_catalog(db, workspace=workspace, catalog=cat)
    record(
        db,
        "catalog.detach",
        target_id=cat.id,
        target_name=cat.slug,
        workspace=workspace,
        before={"access_mode": mode},
    )
    await db.commit()
    await close_revoked_sessions(db, SqlSession.workspace_id == workspace.id)


@router.delete("/catalogs/{catalog_id}", status_code=status.HTTP_204_NO_CONTENT)
async def drop_catalog(
    catalog_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    polaris: PolarisClient = Depends(get_polaris_client),
) -> None:
    """Permanently delete a catalog. Allowed for its creator or an admin, and
    only when it is not attached to any workspace."""
    catalog = await db.get(Catalog, catalog_id)
    if catalog is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    if not await has_permission(db, user, Permission.CATALOGS_ADMIN) and (
        catalog.created_by != user.id
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)
    # Read before the drop: the grants go with the catalog's row.
    grants = (
        await db.execute(
            select(
                CatalogGrant.id,
                CatalogGrant.user_id,
                CatalogGrant.schema_name,
                CatalogGrant.table_name,
                CatalogGrant.tier,
            ).where(CatalogGrant.catalog_id == catalog.id)
        )
    ).all()
    slug, kind = catalog.slug, catalog.kind
    await catalog_service.drop_catalog(db, polaris, catalog=catalog)
    record(db, "catalog.drop", target_id=catalog_id, target_name=slug, details={"kind": kind})
    await record_catalog_grants_removed(db, grants, catalog=catalog, reason="catalog_dropped")
    await db.commit()


@router.post(
    "/catalogs/{catalog_id}/migrations",
    response_model=CatalogMigrationOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_catalog_migration(
    catalog_id: uuid.UUID,
    body: MigrationStartRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    polaris: PolarisClient = Depends(get_polaris_client),
) -> CatalogMigrationOut:
    """Begin migrating a catalog's Iceberg data to a new storage backend. The
    catalog goes read-only (writes rejected) until the background runner finishes
    and atomically cuts over. Allowed for the catalog's creator or an admin, with
    `storage:manage` for the target backend."""
    catalog = await _catalog_for_admin(db, user, catalog_id)
    await _assert_may_choose_backend(
        db, user, "Migrating to a storage backend needs the storage:manage permission."
    )
    target = await db.get(StorageBackend, body.target_storage_backend_id)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Target storage backend not found"
        )
    migration = await migration_service.start_migration(
        db, polaris, catalog=catalog, target_backend=target, created_by=user.id
    )
    await db.commit()
    await db.refresh(migration)
    return _migration_out(migration)


@router.get("/catalogs/{catalog_id}/migrations", response_model=Page[CatalogMigrationOut])
async def list_catalog_migrations(
    catalog_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Page[CatalogMigrationOut]:
    """Migration history for a catalog, newest first."""
    await _catalog_for_admin(db, user, catalog_id)
    rows, next_cursor, has_more = await paginate(
        db,
        select(CatalogMigration).where(CatalogMigration.catalog_id == catalog_id),
        sort=[CatalogMigration.created_at.desc(), CatalogMigration.id.desc()],
        limit=limit,
        cursor=cursor,
    )
    return Page[CatalogMigrationOut](
        items=[_migration_out(r[0]) for r in rows],
        cursor=next_cursor,
        has_more=has_more,
    )


@router.get("/catalogs/{catalog_id}/migrations/{migration_id}", response_model=CatalogMigrationOut)
async def get_catalog_migration(
    catalog_id: uuid.UUID,
    migration_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CatalogMigrationOut:
    """Status + progress for one migration, including per-table state."""
    await _catalog_for_admin(db, user, catalog_id)
    migration = await migration_service.get_migration(db, catalog_id, migration_id)
    await db.refresh(migration, attribute_names=["tables"])
    return _migration_out(migration, include_tables=True)


@router.get(
    "/catalogs/{catalog_id}/migrations/{migration_id}/logs",
    response_model=list[CatalogMigrationEventOut],
)
async def get_catalog_migration_logs(
    catalog_id: uuid.UUID,
    migration_id: uuid.UUID,
    after: int = 0,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[CatalogMigrationEventOut]:
    """User-facing log stream; ``after`` is the last seq the client has seen.

    Deliberately not paged in the standard envelope. A tail is not a page: the
    client holds a position and polls forward, so it needs a stable `after` even
    when it is caught up -- and a cursor that goes null on the last page, as the
    collection envelope's does, would lose exactly that.
    """
    await _catalog_for_admin(db, user, catalog_id)
    await migration_service.get_migration(db, catalog_id, migration_id)
    events = await migration_service.list_events(db, migration_id, after=after)
    return [CatalogMigrationEventOut.model_validate(e) for e in events]


@router.post(
    "/catalogs/{catalog_id}/migrations/{migration_id}/cancel",
    response_model=CatalogMigrationOut,
)
async def cancel_catalog_migration(
    catalog_id: uuid.UUID,
    migration_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CatalogMigrationOut:
    """Request cancellation of an in-flight migration (only before cutover)."""
    await _catalog_for_admin(db, user, catalog_id)
    migration = await migration_service.get_migration(db, catalog_id, migration_id)
    await migration_service.request_cancel(db, migration)
    await db.commit()
    await db.refresh(migration)
    return _migration_out(migration)
