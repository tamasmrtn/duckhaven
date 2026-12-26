"""A view's columns for ``info_schema``, which only an engine can work out.

No catalog states them reliably: DuckLake stores none, and Iceberg's are those of
the day the view was made. So a tick describes the views a read marked stale, on
compute that is already connected. None is started for it, and the run does not
count as activity, so it keeps none running either. Until compute has been up, a
view has no columns; afterwards it keeps the last ones described.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, async_sessionmaker

from api.models.agent import Agent
from api.models.catalog import Catalog, WorkspaceCatalog
from api.models.workspace import Workspace
from api.services import query as query_service
from api.services.catalog_backends import CatalogTableInfo
from api.services.sql_metadata import describe_relations_sql
from api.services.system_catalog import store

logger = logging.getLogger(__name__)

# How soon a view is described again, however often its catalog changes.
_AGAIN_AFTER = timedelta(seconds=60)
# Views described by one statement.
_BATCH = 50
_PAGE_ROWS = 1000
_WAIT_S = 30.0

_CACHE = store.VIEW_COLUMNS
# One view's columns, as stored: `[{"name", "type", "nullable"}]`.
Columns = list[dict[str, Any]]


async def keep(
    conn: AsyncConnection, catalog: Catalog, views: list[CatalogTableInfo]
) -> dict[tuple[str, str], Columns]:
    """Keep an entry for each of these views of ``catalog``, just read, and return
    the columns each had, keyed by ``(schema, view)``. A view that is new, or made
    anew under an old name, starts with none and is stale."""
    found: dict[tuple[str, str], Columns] = {}
    for view in views:
        key = (view.schema_name, view.name)
        row = (
            await conn.execute(
                sa.select(_CACHE.c.view_uuid, _CACHE.c.columns).where(*_at(catalog.id, *key))
            )
        ).first()
        if row is not None and row.view_uuid == view.table_id:
            if row.columns:
                found[key] = row.columns
            continue
        values = {"view_uuid": view.table_id, "columns": None, "stale": True}
        await conn.execute(
            pg_insert(_CACHE)
            .values(catalog_id=catalog.id, schema_name=key[0], view_name=key[1], **values)
            .on_conflict_do_update(
                index_elements=["catalog_id", "schema_name", "view_name"], set_=values
            )
        )
    return found


async def forget(
    conn: AsyncConnection, catalog_id: uuid.UUID, keep_only: set[tuple[str, str]]
) -> None:
    """Drop what is kept for views of ``catalog_id`` outside ``keep_only``."""
    stored = await conn.execute(
        sa.select(_CACHE.c.schema_name, _CACHE.c.view_name).where(_CACHE.c.catalog_id == catalog_id)
    )
    for schema, name in stored.all():
        if (schema, name) not in keep_only:
            await conn.execute(sa.delete(_CACHE).where(*_at(catalog_id, schema, name)))


async def mark_stale(conn: AsyncConnection, catalog_id: uuid.UUID) -> None:
    """Have every view of a catalog described again: a table one reads changed."""
    await conn.execute(
        sa.update(_CACHE).where(_CACHE.c.catalog_id == catalog_id).values(stale=True)
    )


def _at(catalog_id: uuid.UUID, schema: str, name: str) -> tuple:
    return (
        _CACHE.c.catalog_id == catalog_id,
        _CACHE.c.schema_name == schema,
        _CACHE.c.view_name == name,
    )


async def describe_stale(session_factory: async_sessionmaker[AsyncSession], now: datetime) -> None:
    """Describe the stale views of each catalog some connected compute can read."""
    async with store.get_engine().connect() as conn:
        rows = await conn.execute(
            sa.select(_CACHE.c.catalog_id, _CACHE.c.schema_name, _CACHE.c.view_name).where(
                _CACHE.c.stale,
                sa.or_(
                    _CACHE.c.described_at.is_(None), _CACHE.c.described_at <= now - _AGAIN_AFTER
                ),
            )
        )
        stale: dict[uuid.UUID, list[tuple[str, str]]] = defaultdict(list)
        for row in rows:
            stale[row.catalog_id].append((row.schema_name, row.view_name))
    for catalog_id, views in stale.items():
        try:
            async with session_factory() as db:
                if (catalog := await db.get(Catalog, catalog_id)) is None:
                    continue
                if (compute := await _compute_for(db, catalog)) is None:
                    continue
                for start in range(0, len(views), _BATCH):
                    batch = views[start : start + _BATCH]
                    await _record(catalog_id, await _describe(db, *compute, catalog, batch), now)
        except Exception as exc:  # noqa: BLE001 - one catalog must not stop the others
            logger.warning("Could not describe the views of catalog %s: %s", catalog_id, exc)


async def _compute_for(db: AsyncSession, catalog: Catalog) -> tuple[Workspace, Agent] | None:
    """A workspace attaching ``catalog`` and a connected agent to run on, or None."""
    workspaces = await db.scalars(
        sa.select(Workspace)
        .join(WorkspaceCatalog, WorkspaceCatalog.workspace_id == Workspace.id)
        .where(WorkspaceCatalog.catalog_id == catalog.id)
    )
    for workspace in workspaces.all():
        agent = await query_service.pick_agent_for(db, workspace, honor_default=False)
        if agent is not None:
            return workspace, agent
    return None


async def _describe(
    db: AsyncSession,
    workspace: Workspace,
    agent: Agent,
    catalog: Catalog,
    views: list[tuple[str, str]],
) -> dict[tuple[str, str], Columns | None]:
    """Each view's columns, None for one the engine cannot describe. A view left
    out was not answered for, and stays stale.

    One statement for the lot; if it fails, one per view, so a broken view does
    not take the others' columns with it.
    """
    try:
        query = await query_service.run_sync_query(
            db,
            workspace=workspace,
            agent=agent,
            # The platform's own statement, run as no one: every reader of the
            # rows is filtered by the system catalog's row filters.
            user_id=None,
            sql=describe_relations_sql(catalog.slug, views),
            origin="describe",
            active_catalog=catalog.slug,
            timeout_s=_WAIT_S,
            platform=True,
        )
        if query.status == "failed":
            if len(views) == 1:
                return {views[0]: None}
            found: dict[tuple[str, str], Columns | None] = {}
            for view in views:
                found |= await _describe(db, workspace, agent, catalog, [view])
            return found
        if query.status != "done":
            return {}
        columns: dict[tuple[str, str], Columns | None] = {view: [] for view in views}
        offset = 0
        while True:
            page = await query_service.fetch_result_page(
                db, query, limit=_PAGE_ROWS, offset=offset, activity=False
            )
            for row in page.rows:
                columns[views[int(row["i"])]].append(
                    {
                        "name": row["column_name"],
                        "type": row["column_type"],
                        "nullable": row["nullable"] == "YES",
                    }
                )
            if page.cursor is None:
                return columns
            offset += _PAGE_ROWS
    except query_service.AgentUnavailable, HTTPException:
        return {}


async def _record(
    catalog_id: uuid.UUID, described: dict[tuple[str, str], Columns | None], now: datetime
) -> None:
    """Keep what was described and publish it. A view that could not be keeps its
    last columns."""
    async with store.get_engine().begin() as conn:
        for (schema, name), columns in described.items():
            values: dict[str, Any] = {"stale": False, "described_at": now}
            if columns is not None:
                values["columns"] = columns
            await conn.execute(
                sa.update(_CACHE).where(*_at(catalog_id, schema, name)).values(values)
            )
            if columns is not None:
                await _publish(conn, catalog_id, schema, name, columns)


async def _publish(
    conn: AsyncConnection, catalog_id: uuid.UUID, schema: str, name: str, columns: Columns
) -> None:
    """Replace a view's rows in ``info_schema.columns``, if it is still published."""
    tables, listed = store.INFO_TABLES, store.INFO_COLUMNS
    where = (
        tables.c.catalog_id == catalog_id,
        tables.c.schema_name == schema,
        tables.c.table_name == name,
        tables.c.table_type == "VIEW",
    )
    catalog_name = await conn.scalar(sa.select(tables.c.catalog_name).where(*where))
    if catalog_name is None:
        return
    await conn.execute(sa.update(tables).where(*where).values(column_count=len(columns)))
    await conn.execute(
        sa.delete(listed).where(
            listed.c.catalog_id == catalog_id,
            listed.c.schema_name == schema,
            listed.c.table_name == name,
        )
    )
    if columns:
        key = {"catalog_id": catalog_id, "catalog_name": catalog_name, "schema_name": schema}
        await conn.execute(sa.insert(listed), column_rows(key, name, columns))


def column_rows(key: dict[str, Any], view: str, columns: Columns) -> list[dict[str, Any]]:
    """A view's rows of ``info_schema.columns``."""
    return [
        {
            **key,
            "table_name": view,
            "column_name": c["name"],
            "ordinal_position": position,
            "data_type": c["type"],
            "source_type": c["type"],
            "is_nullable": "YES" if c["nullable"] else "NO",
            # A view's column takes no `COMMENT ON`.
            "comment": None,
        }
        for position, c in enumerate(columns, start=1)
    ]
