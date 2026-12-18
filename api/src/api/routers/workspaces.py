import logging
import uuid
from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_current_user, get_db, get_polaris_client, require_permission
from api.models.agent import Agent
from api.models.user import User
from api.models.workspace import Workspace, WorkspaceMember
from api.schemas.agent import AgentOut
from api.schemas.workspace import (
    AddMemberRequest,
    ComputeStartRequest,
    DefaultAgentOut,
    MemberOut,
    WorkspaceCreate,
    WorkspaceOut,
    WorkspaceUpdate,
)
from api.services import query as query_service
from api.services.agent_access import agent_tier, assert_agent_use, assert_can_set_default_agent
from api.services.agent_dispatch import connected_agent_ids
from api.services.agent_view import build_agent_out, effective_status
from api.services.audit import record
from api.services.audit.events import record_membership
from api.services.compute import service as compute_service
from api.services.permissions import Permission
from api.services.polaris import PolarisClient
from api.services.runtimes import (
    AgentNotDispatchable,
    RuntimeRetired,
    assert_restartable,
    check_dispatchable,
)
from api.services.workspace import (
    ROLE_ORDER,
    UNSET,
    assert_workspace_member,
    get_default_catalog,
    member_of,
    mirror_member_grant,
    resolve_workspace_catalogs,
)

# Aliased: the route handlers are named for the operations they expose, which
# collides with the service functions they call.
from api.services.workspace import delete_workspace as remove_workspace
from api.services.workspace import get_workspace as lookup_workspace
from api.services.workspace import update_workspace as apply_workspace_update

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces")


async def _workspace_out(db: AsyncSession, workspace: Workspace) -> WorkspaceOut:
    """Serialize a workspace, summarizing its default catalog's storage so the
    UI's backend badge keeps rendering after storage moved onto catalogs."""
    default = await get_default_catalog(db, workspace.id)
    default_agent = await _default_agent_out(db, workspace)
    return WorkspaceOut(
        id=workspace.id,
        slug=workspace.slug,
        name=workspace.name,
        description=workspace.description,
        created_at=workspace.created_at,
        default_catalog=default.slug if default is not None else None,
        storage_backend_id=default.storage_backend_id if default is not None else None,
        storage_backend_kind=(default.storage_backend.kind if default is not None else None),
        result_cache_enabled=workspace.result_cache_enabled,
        default_agent_id=workspace.default_agent_id,
        default_agent=default_agent,
        timezone=workspace.timezone,
    )


async def _default_agent_out(db: AsyncSession, workspace: Workspace) -> DefaultAgentOut | None:
    """The workspace's default compute, shown to every member.

    Not filtered by the caller's agent grants: members can use the default whether
    or not a grant reaches it, so hiding its name would hide the agent their
    queries run on."""
    if workspace.default_agent_id is None:
        return None
    agent = await db.get(Agent, workspace.default_agent_id)
    if agent is None:
        return None
    status = effective_status(agent, await connected_agent_ids(db))
    return DefaultAgentOut(
        id=agent.id,
        name=agent.name,
        provider=agent.provider,
        lifecycle=agent.lifecycle,
        status=status,
        ready=status != "unavailable" and agent.capabilities is not None,
    )


async def _validate_default_agent(
    db: AsyncSession, user: User, workspace: Workspace, agent_id: uuid.UUID | None
) -> None:
    """Refuse a default the workspace could never run on.

    The tier check comes first so a caller without access learns nothing about the
    agent. What is checked after it depends on what is knowable: a connected agent
    has reported its capabilities, so it is judged against the workspace's catalogs
    now. A stopped agent has not, so only whether its runtime can still be
    started is checked; anything else surfaces when it comes back up."""
    agent = await assert_can_set_default_agent(db, user, agent_id)
    if agent is None:
        return
    if agent.capabilities:
        try:
            await check_dispatchable(agent, await resolve_workspace_catalogs(db, workspace.id))
        except AgentNotDispatchable as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={"error": exc.code, "detail": exc.detail},
            ) from None
    if agent.lifecycle in ("terminated", "failed"):
        try:
            assert_restartable(agent)
        except RuntimeRetired as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"error": "runtime_retired", "detail": str(exc)},
            ) from None


@router.get("", response_model=list[WorkspaceOut])
async def list_workspaces(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[WorkspaceOut]:
    """The workspaces the caller is a member of, with each one's default catalog.

    Membership is the filter: this is not an admin listing, and a workspace the
    caller has no role in is invisible rather than forbidden."""
    result = await db.execute(select(Workspace).where(member_of(db, user.id)))
    return [await _workspace_out(db, ws) for ws in result.scalars().all()]


@router.post("", response_model=WorkspaceOut, status_code=status.HTTP_201_CREATED)
async def create_workspace(
    body: WorkspaceCreate,
    user: User = Depends(require_permission(Permission.WORKSPACES_CREATE)),
    db: AsyncSession = Depends(get_db),
) -> WorkspaceOut:
    """Create a workspace with its creator as owner. A workspace starts with **no catalog** —
    the owner creates or attaches catalogs afterward (catalogs are decoupled,
    M:N). No storage backend or Polaris provisioning happens here."""
    existing = await db.execute(select(Workspace).where(Workspace.slug == body.slug))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Slug already taken")
    ws = Workspace(slug=body.slug, name=body.name)
    db.add(ws)
    await db.flush()
    member = WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner")
    db.add(member)
    record(db, "workspace.create", target_id=ws.id, target_name=ws.slug, workspace=ws)
    record_membership(
        db,
        "workspace_member.add",
        workspace=ws,
        member=user,
        after="owner",
        details={"reason": "workspace_creator"},
    )
    await db.commit()
    await db.refresh(ws)
    return await _workspace_out(db, ws)


@router.get("/{workspace}", response_model=WorkspaceOut)
async def get_workspace(
    ws: Annotated[str, Path(alias="workspace")],
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> WorkspaceOut:
    """One workspace, in the same shape the list returns.

    ``ws`` accepts the slug or the id: a slug is what a person types, an id is
    what a stored reference holds."""
    workspace = await lookup_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    await assert_workspace_member(db, workspace.id, user.id)
    return await _workspace_out(db, workspace)


@router.patch("/{workspace}", response_model=WorkspaceOut)
async def update_workspace(
    ws: Annotated[str, Path(alias="workspace")],
    body: WorkspaceUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> WorkspaceOut:
    """Rename a workspace, change its description, turn its result cache on or off,
    set its default compute, or set the time zone its relative time windows use.

    A partial update: an omitted field is left alone, and an explicit ``null``
    description clears it. The slug is immutable -- it addresses the workspace."""
    workspace = await lookup_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    # Identity edits are gated at the same tier as membership management.
    await assert_workspace_member(db, workspace.id, user.id, min_role="owner")
    description = body.description if "description" in body.model_fields_set else UNSET
    default_agent_id = UNSET
    if "default_agent_id" in body.model_fields_set:
        default_agent_id = body.default_agent_id
        # An unchanged value is not re-validated: re-saving the page must not fail
        # because the setter's own access has since changed.
        if default_agent_id != workspace.default_agent_id:
            await _validate_default_agent(db, user, workspace, default_agent_id)
            logger.info(
                "workspace_default_agent_changed workspace=%s actor=%s old=%s new=%s",
                workspace.slug,
                user.id,
                workspace.default_agent_id,
                default_agent_id,
            )
    workspace = await apply_workspace_update(
        db,
        workspace,
        name=body.name,
        description=description,
        result_cache_enabled=body.result_cache_enabled,
        default_agent_id=default_agent_id,
        timezone=body.timezone,
    )
    return await _workspace_out(db, workspace)


@router.delete("/{workspace}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace(
    ws: Annotated[str, Path(alias="workspace")],
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Delete a workspace and everything scoped to it.

    Owner only. Catalogs survive: they are attached M:N and may be bound to other
    workspaces, so this removes the bindings, not the data."""
    workspace = await lookup_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    await assert_workspace_member(db, workspace.id, user.id, min_role="owner")
    await remove_workspace(db, workspace)


@router.get("/{workspace}/members", response_model=list[MemberOut])
async def list_members(
    ws: Annotated[str, Path(alias="workspace")],
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[WorkspaceMember]:
    """Everyone with a role in the workspace. Owner only -- the membership list
    is also the access-control list."""
    workspace = await lookup_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    await assert_workspace_member(db, workspace.id, user.id, min_role="owner")
    result = await db.execute(
        select(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace.id)
    )
    return list(result.scalars().all())


@router.post("/{workspace}/members", response_model=MemberOut, status_code=status.HTTP_201_CREATED)
async def add_member(
    ws: Annotated[str, Path(alias="workspace")],
    body: AddMemberRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    polaris: PolarisClient = Depends(get_polaris_client),
) -> WorkspaceMember:
    """Give an existing user a role in the workspace.

    Roles are ordered reader < writer < owner; the role granted here is the floor
    every workspace-scoped permission check measures against."""
    workspace = await lookup_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    await assert_workspace_member(db, workspace.id, user.id, min_role="owner")
    if body.role not in ROLE_ORDER:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"role must be one of {sorted(ROLE_ORDER)}",
        )
    # Both lookups come before the insert: a pending row would be autoflushed by
    # the second `get`, turning a refusal the caller can fix into a 500.
    target = await db.get(User, body.user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    # Read now: a rollback expires `target`, and an expired attribute cannot be
    # loaded again from async code.
    email = target.email
    if await db.get(WorkspaceMember, (workspace.id, target.id)) is not None:
        raise _already_a_member(email)
    member = WorkspaceMember(workspace_id=workspace.id, user_id=target.id, role=body.role)
    db.add(member)
    record_membership(
        db, "workspace_member.add", workspace=workspace, member=target, after=body.role
    )
    try:
        await db.commit()
    except IntegrityError as exc:
        # Two owners adding the same person at once both pass the check above.
        # Rolling back also drops the audit row staged in this transaction.
        await db.rollback()
        raise _already_a_member(email) from exc
    await db.refresh(member)

    # Permission authority is the API boundary (D10); the catalog grant mirror
    # is a no-op (see services/workspace.mirror_member_grant).
    await mirror_member_grant(polaris, workspace.slug, email, body.role)

    return member


def _already_a_member(email: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=(
            f"{email} is already a member of this workspace. "
            "Changing a role takes the users:manage permission."
        ),
    )


@router.post(
    "/{workspace}/compute/start", response_model=AgentOut, status_code=status.HTTP_202_ACCEPTED
)
async def start_compute(
    ws: Annotated[str, Path(alias="workspace")],
    body: ComputeStartRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AgentOut:
    """Start compute for this workspace without running anything on it.

    For the actions that run on a connected agent but never start one (a table's
    sample, a recount, DuckLake DDL, an export, maintenance): the caller starts
    compute here, then retries. ``agent_id`` names the agent; without it, what a
    query naming none would start: the workspace default, else an automatic pool
    agent. Needs only ``use`` on the agent, the tier that already lets a query
    start it. An agent already up or starting is returned as it is.
    """
    workspace = await lookup_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found")
    await assert_workspace_member(db, workspace.id, user.id)

    if body.agent_id is not None:
        agent = await db.get(Agent, body.agent_id)
        if agent is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
        tier = await assert_agent_use(db, user, agent, workspace)
        restart = agent.lifecycle in ("terminated", "failed")
        if agent.lifecycle == "terminating":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "error": "not_startable",
                    "detail": f"Compute '{agent.name}' is shutting down; retry shortly.",
                },
            )
    else:
        decision = await query_service.resolve_compute(db, workspace, principal_id=user.id)
        if decision.placement is query_service.Placement.UNAVAILABLE:
            # A connected default that refuses work (it has not reported yet, or
            # cannot read a catalog) is still up: there is nothing to start.
            if decision.reason != "incompatible":
                raise query_service.compute_unavailable_error(decision)
            decision = replace(decision, placement=query_service.Placement.USE)
        if decision.placement is query_service.Placement.SCALE_OUT:
            pool_key = await compute_service.resolve_pool_key(db, workspace)
            agent = await compute_service.ensure_agent(db, pool_key)
            if agent is None:
                # Another request started the pool's agent first: report that one.
                agent = await compute_service.active_pool_agent(db, pool_key)
            if agent is None:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail={
                        "error": "provision_failed",
                        "detail": "Could not start compute for this workspace.",
                    },
                )
            return build_agent_out(
                agent,
                status=effective_status(agent, await connected_agent_ids(db)),
                access_tier=await agent_tier(db, user, agent),
            )
        agent = decision.agent
        assert agent is not None  # USE, WAIT and RESTART all name an agent
        tier = await agent_tier(db, user, agent) or "use"  # the default's embedded grant
        restart = decision.placement is query_service.Placement.RESTART

    if restart:
        try:
            assert_restartable(agent)
        except RuntimeRetired as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"error": "runtime_retired", "detail": str(exc)},
            ) from None
        started = await compute_service.restart_elastic_agent(db, agent)
        if started is None:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={"error": "provision_failed", "detail": f"Could not start '{agent.name}'."},
            )
        agent = started
    # The live status, so a caller polling this sees when the agent is connected.
    return build_agent_out(
        agent, status=effective_status(agent, await connected_agent_ids(db)), access_tier=tier
    )
