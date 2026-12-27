"""Cross-catalog search for the command palette (⌘K).

Fans out over every catalog attached to the workspace, matching catalog,
schema, table and view names by substring and reusing the exact grant redaction the
schema/table list endpoints already apply (`schemas.py`'s `list_schemas` /
`list_tables`) so a scoped-catalog grant can't be bypassed by searching
instead of browsing. Also matches saved queries, dashboards and semantic
models by name, each hidden exactly as its own list endpoint hides it. `types`
narrows the report, which is how the catalog tree searches objects without
the rest.
Deliberately narrow — the palette's and tree's data source, not a
general-purpose search framework.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_current_user, get_db, get_polaris_client
from api.models.dashboard import Dashboard
from api.models.query import SavedQuery
from api.models.semantic import SemanticModel
from api.models.user import User
from api.schemas.search import SearchResultOut, SearchResultsOut
from api.services import catalog_tree
from api.services import grants as grant_service
from api.services.polaris import PolarisClient
from api.services.semantic import store as semantic_store
from api.services.workspace import (
    ROLE_ORDER,
    assert_workspace_member,
    get_workspace,
    resolve_workspace_catalogs,
)

router = APIRouter(prefix="/workspaces")

DEFAULT_LIMIT = 20
# High enough for the catalog tree to show every match for a short prefix.
MAX_LIMIT = 200

ResultType = Literal["catalog", "schema", "table", "saved_query", "dashboard", "semantic_model"]
ALL_TYPES: tuple[ResultType, ...] = (
    "catalog",
    "schema",
    "table",
    "saved_query",
    "dashboard",
    "semantic_model",
)


def _escape_like(s: str) -> str:
    """Escape LIKE/ILIKE metacharacters so a literal name search (e.g. a saved
    query named "daily_report") can't act as an accidental wildcard."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("/{workspace}/search", response_model=SearchResultsOut)
async def search_workspace(
    ws: Annotated[str, Path(alias="workspace")],
    q: str = Query(min_length=1, max_length=500),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    types: Annotated[
        list[ResultType] | None,
        Query(description="Only these kinds of object. Every kind when omitted."),
    ] = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    polaris: PolarisClient = Depends(get_polaris_client),
) -> SearchResultsOut:
    """Find catalogs, schemas, tables, saved queries, dashboards and semantic models by name.

    A view is a `table` result with `table_type` `VIEW`.

    Prefix and substring matching over names only, not contents. Results are
    filtered by grant, so a caller never sees an object they could not open.

    A truncated report rather than a page: `limit` caps how many come back and
    `has_more` says whether it cut, but there is no cursor to walk -- narrow the
    query instead."""
    workspace = await get_workspace(db, ws)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    member = await assert_workspace_member(db, workspace.id, user.id)

    needle = q.strip().lower()
    if not needle:
        return SearchResultsOut(items=[])
    wanted = set(types or ALL_TYPES)
    pattern = f"%{_escape_like(q.strip())}%"

    catalogs = await resolve_workspace_catalogs(db, workspace.id)
    # The workspace's own objects come first, so a broad term that matches many
    # tables cannot push every saved query, dashboard and model past the limit.
    # The palette groups results by type, so this order is not what it shows.
    results: list[SearchResultOut] = []
    if "saved_query" in wanted:
        sq_result = await db.execute(
            select(SavedQuery)
            .where(
                SavedQuery.workspace_id == workspace.id,
                SavedQuery.name.ilike(pattern, escape="\\"),
            )
            .order_by(SavedQuery.name)
            .limit(limit + 1)
        )
        for sq in sq_result.scalars().all():
            results.append(
                SearchResultOut(
                    type="saved_query",
                    name=sq.name,
                    id=sq.id,
                    sql=sq.sql,
                    default_agent_id=sq.default_agent_id,
                )
            )

    if "dashboard" in wanted:
        stmt = select(Dashboard).where(
            Dashboard.workspace_id == workspace.id,
            or_(
                Dashboard.name.ilike(pattern, escape="\\"),
                Dashboard.title.ilike(pattern, escape="\\"),
            ),
        )
        # As the dashboard list: a dashboard nobody has published is invisible
        # to readers.
        if ROLE_ORDER.get(member.role, -1) < ROLE_ORDER["writer"]:
            stmt = stmt.where(Dashboard.status == "published")
        for d in (await db.execute(stmt.order_by(Dashboard.name).limit(limit + 1))).scalars():
            results.append(SearchResultOut(type="dashboard", name=d.name, title=d.title, id=d.id))

    if "semantic_model" in wanted:
        stmt = (
            select(SemanticModel)
            .where(
                SemanticModel.workspace_id == workspace.id,
                or_(
                    SemanticModel.slug.ilike(pattern, escape="\\"),
                    SemanticModel.name.ilike(pattern, escape="\\"),
                ),
            )
            .order_by(SemanticModel.slug)
            .limit(limit + 1)
        )
        for m in (await db.execute(stmt)).scalars():
            # The models list's own check: a model is hidden unless every table
            # it is built on is visible to the caller.
            if await semantic_store.visible(
                db, m, workspace_id=workspace.id, user_id=user.id, catalogs=catalogs
            ):
                results.append(
                    SearchResultOut(type="semantic_model", name=m.slug, title=m.name, id=m.id)
                )

    # Already more than the limit: the catalog listing below is the expensive
    # part, and nothing it found would be returned.
    if len(results) > limit:
        return SearchResultsOut(items=results[:limit], has_more=True)

    # Catalog names need no listing and no grant check: every attached catalog is
    # already visible in the tree to every member.
    if "catalog" in wanted:
        results.extend(
            SearchResultOut(type="catalog", catalog=cat.slug, name=cat.slug)
            for cat in catalogs
            if needle in cat.slug.lower()
        )
    if not wanted & {"schema", "table"}:
        catalogs = []

    # The listing calls run concurrently, and a stale or unreachable catalog is left
    # out rather than failing the search. Listing every schema's tables is the
    # expensive half; skip it when only schemas were asked for. The grant checks
    # below share one AsyncSession and stay sequential.
    listed = await catalog_tree.list_catalogs(catalogs, polaris, with_tables="table" in wanted)
    live = [(entry.catalog, entry.schemas) for entry in listed]
    tables_by_schema = {
        (entry.catalog.slug, schema_name): tables
        for entry in listed
        for schema_name, tables in entry.tables.items()
    }

    for cat, schemas in live:
        scoped = await grant_service.is_scoped(db, workspace.id, cat)

        matched_schemas = (
            [s for s in schemas if needle in s.name.lower()] if "schema" in wanted else []
        )
        if scoped and matched_schemas:
            visible = await grant_service.visible_schemas(
                db, workspace.id, cat, user.id, [s.name for s in matched_schemas]
            )
            matched_schemas = [s for s in matched_schemas if s.name in visible]
        for s in matched_schemas:
            results.append(SearchResultOut(type="schema", catalog=cat.slug, name=s.name))

        for s in schemas:
            tables = tables_by_schema.get((cat.slug, s.name), [])
            matched_tables = [t for t in tables if needle in t.name.lower()]
            if not matched_tables:
                continue
            if scoped:
                visible = await grant_service.visible_tables(
                    db, workspace.id, cat, user.id, s.name, [t.name for t in matched_tables]
                )
                matched_tables = [t for t in matched_tables if t.name in visible]
            for t in matched_tables:
                results.append(
                    SearchResultOut(
                        type="table",
                        catalog=cat.slug,
                        schema_name=s.name,
                        name=t.name,
                        table_type=t.table_type,
                    )
                )

    return SearchResultsOut(items=results[:limit], has_more=len(results) > limit)
