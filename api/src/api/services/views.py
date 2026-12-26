"""What finished statements did to views: who made one, its new name, its drop.

DuckHaven has no API that creates or renames a view, so what it records about one
comes from the statements it runs: the view's owner (`view_owners`), and lineage
that follows a rename. A view changed by another engine keeps neither.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Literal

import sqlalchemy as sa
import sqlglot
from sqlalchemy.ext.asyncio import AsyncSession
from sqlglot import exp

from api.models.query import Query
from api.models.user import User
from api.models.view_owner import ViewOwner
from api.services.grants import target_tables
from api.services.lineage.ingest import WorkspaceCatalogs, rekey_table_lineage
from api.services.semantic import impact as semantic_impact
from api.services.sql_parse import DuckHavenDuckDB
from api.services.workspace import DEFAULT_SCHEMA

# dbt replaces a view by renaming it aside, under this suffix, and renaming its
# successor into the name. Lineage stays with the name, for the successor.
_SET_ASIDE = "__dbt_backup"
# A cheap superset of the statements that change a view, so others are not parsed.
_MAY_CHANGE = re.compile(r"\b(view|schema)\b", re.IGNORECASE)


@dataclass(frozen=True)
class ViewChange:
    """One view a statement changed, as it named it; ``catalog`` and ``schema``
    None for the current ones. A dropped schema's views have no ``name``."""

    action: Literal["create", "rename", "drop", "drop_schema"]
    catalog: str | None
    schema: str | None
    name: str | None = None
    new_name: str | None = None


def view_changes(sql: str) -> list[ViewChange]:
    """The views ``sql`` created, renamed or dropped, in order. Empty when it
    cannot be parsed."""
    if not _MAY_CHANGE.search(sql):
        return []
    try:
        statements = [s for s in sqlglot.parse(sql, read=DuckHavenDuckDB) if s is not None]
    except Exception:  # noqa: BLE001 - sqlglot raises several kinds
        return []
    found: list[ViewChange] = []
    for stmt in statements:
        if not isinstance(stmt, exp.Create | exp.Drop | exp.Alter):
            continue
        kind = str(stmt.args.get("kind") or "").upper()
        if isinstance(stmt, exp.Drop) and kind == "SCHEMA":
            # sqlglot names the schema as a table's `db`, and its catalog as usual.
            found += [
                ViewChange("drop_schema", t.catalog or None, t.db or t.name)
                for t in target_tables(stmt)
            ]
            continue
        if kind != "VIEW":
            continue
        if isinstance(stmt, exp.Create):
            # `IF NOT EXISTS` may have created nothing, and a temporary view is in
            # no catalog.
            if stmt.args.get("exists") or stmt.find(exp.TemporaryProperty):
                continue
        for t in target_tables(stmt):
            address = (t.catalog or None, t.db or None, t.name)
            if isinstance(stmt, exp.Create):
                found.append(ViewChange("create", *address))
            elif isinstance(stmt, exp.Drop):
                found.append(ViewChange("drop", *address))
            else:
                found += [
                    ViewChange("rename", *address, new_name=action.this.name)
                    for action in stmt.args.get("actions") or []
                    if isinstance(action, exp.AlterRename)
                ]
    return found


def _rows(catalog_id: uuid.UUID, schema: str, name: str | None = None) -> list:
    # DuckDB matches names without regard to case.
    where = [
        ViewOwner.catalog_id == catalog_id,
        sa.func.lower(ViewOwner.schema_name) == schema.lower(),
    ]
    if name is not None:
        where.append(sa.func.lower(ViewOwner.view_name) == name.lower())
    return where


async def view_owners(
    db: AsyncSession, catalog_id: uuid.UUID, schema: str | None = None
) -> dict[tuple[str, str], tuple[str, str]]:
    """Each view's owner as ``(name, email)``, keyed by lower-cased ``(schema, view)``."""
    where = [ViewOwner.catalog_id == catalog_id]
    if schema is not None:
        where.append(sa.func.lower(ViewOwner.schema_name) == schema.lower())
    rows = await db.execute(
        sa.select(ViewOwner.schema_name, ViewOwner.view_name, User.name, User.email)
        .join(User, User.id == ViewOwner.owner_id)
        .where(*where)
    )
    return {(r.schema_name.lower(), r.view_name.lower()): (r.name, r.email) for r in rows}


async def forget_views(
    db: AsyncSession, catalog_id: uuid.UUID, schema: str, name: str | None = None
) -> None:
    """Drop what is recorded of a view, or of every view of a schema. The caller commits."""
    await db.execute(sa.delete(ViewOwner).where(*_rows(catalog_id, schema, name)))


async def record_view_changes(db: AsyncSession, query: Query, context: WorkspaceCatalogs) -> None:
    """Record what ``query``, which succeeded, did to views. The caller commits.

    Names resolve as lineage resolves them, in the catalog and schema the run used.
    """
    for change in view_changes(query.sql):
        slug = change.catalog or query.active_catalog or context.default_slug
        catalog_id = context.ids.get(slug) if slug else None
        if catalog_id is None:
            continue
        schema = change.schema or query.active_schema or DEFAULT_SCHEMA
        if change.action == "drop_schema":
            await forget_views(db, catalog_id, schema)
            continue
        if change.action == "rename":
            await _rename(db, catalog_id, schema, change.name, change.new_name)
            continue
        await forget_views(db, catalog_id, schema, change.name)
        if change.action == "create" and query.user_id is not None:
            db.add(
                ViewOwner(
                    catalog_id=catalog_id,
                    schema_name=schema,
                    view_name=change.name,
                    owner_id=query.user_id,
                )
            )
            await db.flush()


async def _rename(db: AsyncSession, catalog_id: uuid.UUID, schema: str, old: str, new: str) -> None:
    if old.lower() != new.lower():
        await db.execute(sa.delete(ViewOwner).where(*_rows(catalog_id, schema, new)))
    await db.execute(
        sa.update(ViewOwner).where(*_rows(catalog_id, schema, old)).values(view_name=new)
    )
    if new.lower().endswith(_SET_ASIDE):
        return
    moved = {"old_schema": schema, "old_table": old, "new_schema": schema, "new_table": new}
    await rekey_table_lineage(db, catalog_id, **moved)
    await semantic_impact.rekey_bindings(db, catalog_id=catalog_id, **moved)
