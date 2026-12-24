"""What agents sign in to Polaris with: one principal per workspace.

A workspace's principal reaches the Iceberg catalogs attached to that workspace and
nothing else, and Polaris is what enforces it: an agent holds the credential, so
nothing the agent does widens it. The API's own login never leaves the API.

The principal is created on the workspace's first dispatch that needs it. Its secret,
which Polaris shows once, is kept in ``credentials``. Every change to what it reaches
is made under a lock on the workspace row, so a detach and a dispatch that is granting
access cannot overtake each other.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import settings
from api.models.catalog import Catalog, WorkspaceCatalog
from api.models.catalog_migration import CatalogMigration
from api.models.user import Credential
from api.models.workspace import Workspace
from api.services.polaris import PolarisClient, PolarisError, PolarisNotFoundError
from api.services.runtimes import AgentNotDispatchable

logger = logging.getLogger(__name__)

KIND = "polaris_principal"
# How long a principal is taken to exist without asking Polaris again.
_RECHECK_S = 60.0


@dataclass
class _Access:
    client_id: str
    client_secret: str
    #: Polaris names it was let into, or that Polaris does not have.
    catalogs: frozenset[str]
    #: False when Polaris did not have one of them.
    complete: bool
    checked_at: float


_client: PolarisClient | None = None
_cache: dict[uuid.UUID, _Access] = {}
_rechecks: set[asyncio.Task[None]] = set()


def use_client(client: PolarisClient) -> None:
    """The client to manage principals with. Forgets what the last one was told."""
    global _client
    _client = client
    _cache.clear()


def _polaris() -> PolarisClient:
    if _client is None:
        raise RuntimeError("polaris_access.use_client was not called")
    return _client


def principal_name(workspace_id: uuid.UUID) -> str:
    return f"duckhaven_ws_{workspace_id.hex}"


async def build_polaris_block(
    db: AsyncSession, workspace_id: uuid.UUID, catalogs: Iterable[Catalog]
) -> dict[str, str]:
    """The Polaris connection put in every frame that opens a connection or may
    attach to one: the address agents reach, and the workspace's own login.

    ``catalogs`` are all of the workspace's, since a view can lead a statement to one
    it does not name. A workspace without Iceberg catalogs gets no login. Commits
    ``db`` when it had to create or grant anything, which a workspace's first
    dispatch in this process does; later ones touch neither Polaris nor the database.

    Raises ``AgentNotDispatchable`` when there is no login and Polaris cannot be
    asked for one.
    """
    block = {"endpoint": settings.agent_polaris_base_url}
    names = {c.polaris_name for c in catalogs if c.polaris_name}
    if not names:
        return block
    access = _cache.get(workspace_id)
    if access is None or not names <= access.catalogs:
        access = await _ensure(db, workspace_id)
        await db.commit()
    elif time.monotonic() - access.checked_at > _RECHECK_S:
        access.checked_at = time.monotonic()
        task = asyncio.create_task(_recheck(workspace_id, access))
        _rechecks.add(task)
        task.add_done_callback(_rechecks.discard)
    return {**block, "client_id": access.client_id, "client_secret": access.client_secret}


async def on_attach(db: AsyncSession, workspace_id: uuid.UUID, catalog: Catalog) -> None:
    """Let the workspace's principal, if it has one, into a catalog just attached.

    Done here and not only on dispatch because another API replica may remember
    granting it before an earlier detach.
    """
    if catalog.polaris_name is None or await _locked_login(db, workspace_id) is None:
        return
    try:
        await _polaris().grant_agent_access(principal_name(workspace_id), catalog.polaris_name)
    except PolarisNotFoundError:
        pass  # Not in Polaris yet; the dispatch after it is grants it.


async def on_detach(db: AsyncSession, workspace_id: uuid.UUID, catalog: Catalog) -> None:
    """Shut the workspace's principal out of a catalog being detached.

    Before the commit, so a detach that Polaris did not apply fails. Covers the
    copies a storage migration keeps for its retention window.
    """
    if catalog.polaris_name is None or await _locked_login(db, workspace_id) is None:
        return
    retained = await db.scalars(
        sa.select(CatalogMigration.source_polaris_name).where(
            CatalogMigration.catalog_id == catalog.id,
            CatalogMigration.source_polaris_name.is_not(None),
        )
    )
    for name in {catalog.polaris_name, *retained}:
        await _polaris().revoke_agent_access(principal_name(workspace_id), name)
    _cache.pop(workspace_id, None)


async def on_workspace_delete(db: AsyncSession, workspace_id: uuid.UUID) -> None:
    """Remove the workspace's principal with the workspace."""
    login = await _locked_login(db, workspace_id)
    if login is None:
        return
    await _polaris().delete_principal(principal_name(workspace_id))
    await db.delete(login)
    _cache.pop(workspace_id, None)


async def _locked_login(db: AsyncSession, workspace_id: uuid.UUID) -> Credential | None:
    """The workspace's stored login, with its Polaris access locked until commit."""
    # NO KEY UPDATE: rows that refer to the workspace can still be written.
    await db.execute(
        sa.select(Workspace.id).where(Workspace.id == workspace_id).with_for_update(key_share=True)
    )
    return await db.scalar(sa.select(Credential).where(Credential.workspace_id == workspace_id))


async def _ensure(db: AsyncSession, workspace_id: uuid.UUID) -> _Access:
    """Bring the workspace's principal in line with its attached catalogs."""
    login = await _locked_login(db, workspace_id)
    attached = await db.scalars(
        sa.select(Catalog.polaris_name)
        .join(WorkspaceCatalog, WorkspaceCatalog.catalog_id == Catalog.id)
        .where(WorkspaceCatalog.workspace_id == workspace_id, Catalog.polaris_name.is_not(None))
    )
    names = frozenset(attached)
    polaris, principal = _polaris(), principal_name(workspace_id)
    complete = True
    try:
        known = login.token.partition(":")[0] if login is not None else None
        if known is None or await polaris.principal_client_id(principal) != known:
            client_id, client_secret = await polaris.create_principal(principal)
            if login is None:
                login = Credential(kind=KIND, workspace_id=workspace_id)
                db.add(login)
            login.token = f"{client_id}:{client_secret}"
            await db.flush()
        # One at a time: they all write to the principal's one role.
        for name in sorted(names):
            try:
                await polaris.grant_agent_access(principal, name)
            except PolarisNotFoundError:
                complete = False
    except (PolarisError, httpx.HTTPError) as exc:
        logger.warning("Could not set up Polaris access for workspace %s: %r", workspace_id, exc)
        if login is None:
            raise AgentNotDispatchable(
                "polaris_unavailable",
                "Polaris could not be reached to give this workspace's agents access to its "
                "Iceberg catalogs. Try again once it is available.",
                status=503,
            ) from exc
        # The login it has may well work. Not remembered, so the next dispatch retries.
        return _access(login, names, complete=False)
    access = _cache[workspace_id] = _access(login, names, complete=complete)
    return access


def _access(login: Credential, names: frozenset[str], *, complete: bool) -> _Access:
    client_id, _, client_secret = login.token.partition(":")
    return _Access(client_id, client_secret, names, complete, time.monotonic())


async def _recheck(workspace_id: uuid.UUID, access: _Access) -> None:
    """Forget a login Polaris no longer has, say after a restore, or that lacks a
    catalog. The next dispatch sets it up again."""
    try:
        current = await _polaris().principal_client_id(principal_name(workspace_id))
    except PolarisError, httpx.HTTPError:
        return
    if (current != access.client_id or not access.complete) and (
        _cache.get(workspace_id) is access
    ):
        del _cache[workspace_id]
