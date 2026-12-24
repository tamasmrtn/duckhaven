"""Who may read a run's error.

An engine error can quote the data it failed on (``Could not convert string '…'``), so
in a workspace with a scoped catalog it is guarded like the result: whoever ran the
query sees it, and anyone else needs the grants running it would.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.models.catalog import WorkspaceCatalog
from api.models.query import Query
from api.models.user import User
from api.schemas.query import QueryOut
from api.services.delegation import bound
from api.services.grants import GrantDenied
from api.services.permissions import Permission
from api.services.query import assert_result_access
from api.services.rbac import has_permission

#: In a list, where checking every row's SQL would cost a parse and a lookup each.
HIDDEN_IN_LIST = "Open the run to see its error."
HIDDEN = "You don't have access to the data this query read, so its error can't be shown."


def _ran_by(db: AsyncSession, query: Query, user_id: uuid.UUID) -> bool:
    """Whether the caller ran ``query`` or it ran for them. Acting for someone
    (``services.delegation``), only what ran for that same person counts."""
    delegation = bound(db)
    if delegation is not None and delegation.actor_id == user_id:
        return query.user_id == user_id and query.on_behalf_of_id == delegation.delegator_id
    if query.on_behalf_of_id is not None:
        return query.on_behalf_of_id == user_id
    return query.user_id == user_id


async def queries_out(db: AsyncSession, queries: list[Query], user: User) -> list[QueryOut]:
    """A page of runs, without the errors the caller may not have access to."""
    out = [QueryOut.model_validate(q, from_attributes=True) for q in queries]
    others = [
        i for i, q in enumerate(queries) if q.error is not None and not _ran_by(db, q, user.id)
    ]
    if not others:
        return out
    scoped = set(
        await db.scalars(
            select(WorkspaceCatalog.workspace_id).where(
                WorkspaceCatalog.workspace_id.in_({queries[i].workspace_id for i in others}),
                WorkspaceCatalog.access_mode == "scoped",
            )
        )
    )
    hidden = [i for i in others if queries[i].workspace_id in scoped]
    if hidden and not await has_permission(db, user, Permission.QUERIES_ADMIN):
        for i in hidden:
            out[i].error = HIDDEN_IN_LIST
    return out


async def query_out(db: AsyncSession, query: Query, user: User) -> QueryOut:
    """One run, with its error if the caller could run the query themselves."""
    out = QueryOut.model_validate(query, from_attributes=True)
    if query.error is None or _ran_by(db, query, user.id):
        return out
    if await has_permission(db, user, Permission.QUERIES_ADMIN):
        return out
    try:
        await assert_result_access(db, query, user.id)
    except GrantDenied:
        out.error = HIDDEN
    return out
