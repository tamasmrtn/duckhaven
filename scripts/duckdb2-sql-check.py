#!/usr/bin/env python
"""List the stored SQL that behaves differently on DuckDB 2.0.

Read-only, so safe against a live deployment.

    DUCKLAKE_DATABASE_URL=... DATABASE_URL=... ./scripts/duckdb2-sql-check.py

Reads saved queries (and says which of them run on a schedule), worksheets,
dashboards, semantic model expressions, and the views and macros of DuckLake
catalogs. It works from the text alone, so it knows neither the types nor the
data: a ``change`` fails or returns something else on 2.0, a ``check`` does so
only for some values. SQL sent by other clients, such as dbt, is not stored and
so not covered.

It prints names and reasons, never the SQL. Exits 1 when it lists anything.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "api" / "src"))

import sqlglot  # noqa: E402
from sqlalchemy import select, text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402
from sqlglot import exp  # noqa: E402
from sqlglot.tokens import Token, TokenType  # noqa: E402

from api.db.session import async_session_factory  # noqa: E402
from api.models.catalog import KIND_DUCKLAKE, Catalog  # noqa: E402
from api.models.dashboard import Dashboard  # noqa: E402
from api.models.query import SavedQuery, Schedule  # noqa: E402
from api.models.semantic import SemanticDimension, SemanticMetric, SemanticModel  # noqa: E402
from api.models.worksheet import Worksheet  # noqa: E402
from api.models.workspace import Workspace  # noqa: E402
from api.services.catalog_backends.ducklake import dispose_engine, get_engine  # noqa: E402

# sqlglot's warnings quote the statement.
logging.getLogger("sqlglot").setLevel(logging.CRITICAL)

ARROW = "change: lambda written with an arrow; write it as `lambda x: ...`"
REGEX = (
    "change: ~ or !~ matches part of the text instead of all of it; "
    "use regexp_full_match(text, pattern) to match all of it"
)
DIVISION = (
    "check: //, % or mod() fails when the divisor is zero instead of returning NULL; "
    "wrap it in TRY(...) or the divisor in NULLIF(..., 0)"
)
STRUCT_POSITION = "check: struct_position returns the first match instead of the last"
UNREADABLE = "check: could not be parsed, so it was not checked"

# The functions that take a lambda, always as their second argument.
_LAMBDA_FUNCTIONS = frozenset(
    prefix + name
    for prefix in ("", "list_", "array_")
    for name in ("apply", "filter", "reduce", "transform")
)
_OPEN = frozenset({TokenType.L_PAREN, TokenType.L_BRACKET, TokenType.L_BRACE})
_CLOSE = frozenset({TokenType.R_PAREN, TokenType.R_BRACKET, TokenType.R_BRACE})


def _has_arrow_lambda(tokens: list[Token]) -> bool:
    """Whether a call passes ``x -> ...`` where it takes a lambda.

    Read from the tokens: sqlglot parses both spellings to the same node, and a
    JSON ``->`` inside a call to that node too.
    """
    for i in range(len(tokens) - 1):
        if tokens[i].text.lower() not in _LAMBDA_FUNCTIONS:
            continue
        if tokens[i + 1].token_type != TokenType.L_PAREN:
            continue
        # `l.list_filter(...)` passes the list before the dot, or it is a schema.
        arguments = {0, 1} if i and tokens[i - 1].token_type == TokenType.DOT else {1}
        depth, argument, spelled_out = 0, 0, False
        for token in tokens[i + 1 :]:
            if token.token_type in _OPEN:
                depth += 1
            elif token.token_type in _CLOSE:
                depth -= 1
                if depth == 0:
                    break
            elif token.token_type == TokenType.COMMA and depth == 1:
                argument, spelled_out = argument + 1, False
            elif token.text.lower() == "lambda":
                spelled_out = True
            elif token.token_type == TokenType.ARROW and argument in arguments and not spelled_out:
                return True
    return False


def _is_never_zero(divisor: exp.Expression) -> bool:
    """Whether the divisor is ``NULLIF(x, 0)`` or a number no cast rounds to zero."""
    divisor = divisor.unnest()
    if isinstance(divisor, exp.Nullif):
        zero = divisor.expression
        return isinstance(zero, exp.Literal) and zero.is_number and float(zero.this) == 0
    while isinstance(divisor, (exp.Neg, exp.Cast, exp.Paren)):
        divisor = divisor.this
    return isinstance(divisor, exp.Literal) and divisor.is_number and float(divisor.this) >= 1


def _may_divide_by_zero(tree: exp.Expression) -> bool:
    if isinstance(tree, exp.Command):  # kept as text, so its divisors are not known
        return any(op in tree.text("expression") for op in ("//", "%"))
    for node in tree.find_all(exp.IntDiv, exp.Mod):
        if not _is_never_zero(node.expression) and node.find_ancestor(exp.Try) is None:
            return True
    for call in tree.find_all(exp.Anonymous):  # sqlglot has no node for it
        if call.name.lower() == "divide" and len(call.expressions) == 2:
            if not _is_never_zero(call.expressions[1]) and not call.find_ancestor(exp.Try):
                return True
    return False


def reasons(sql: str) -> list[str]:
    """What DuckDB 2.0 does differently with ``sql``, most certain first."""
    try:
        tokens = sqlglot.tokenize(sql, dialect="duckdb")
    except sqlglot.errors.SqlglotError:
        return [UNREADABLE]
    found = {ARROW} if _has_arrow_lambda(tokens) else set()
    try:
        trees = [t for t in sqlglot.parse(sql, dialect="duckdb") if t is not None]
    except sqlglot.errors.SqlglotError, RecursionError:
        return [*found, UNREADABLE]
    tildes = sum(t.token_type == TokenType.TILDE for t in tokens)
    if tildes > sum(len(list(t.find_all(exp.BitwiseNot))) for t in trees):
        found.add(REGEX)
    if any(_may_divide_by_zero(t) for t in trees):
        found.add(DIVISION)
    if any(t.text.lower() in ("struct_position", "struct_indexof") for t in tokens):
        found.add(STRUCT_POSITION)
    # An EXPLAIN is one token, with the statement inside it.
    for tree in trees:
        if isinstance(tree, exp.Command) and (body := tree.text("expression")):
            found.update(r for r in reasons(body) if r != UNREADABLE)
    return [r for r in (ARROW, REGEX, DIVISION, STRUCT_POSITION) if r in found]


class Stored(NamedTuple):
    """One piece of stored SQL, and how to find it."""

    kind: str
    place: str
    name: str
    sql: str


def _sql_in(spec: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Each ``sql`` in a dashboard's specification, with the path to what holds it."""
    if isinstance(spec, list):
        for i, item in enumerate(spec):
            name = item.get("id", i) if isinstance(item, dict) else i
            yield from _sql_in(item, f"{path}.{name}")
    elif isinstance(spec, dict):
        for key, value in spec.items():
            if key == "sql" and isinstance(value, str):
                yield path.removeprefix("."), value
            else:
                yield from _sql_in(value, f"{path}.{key}")


async def _in_workspaces(db: AsyncSession) -> list[Stored]:
    workspaces = {w.id: w.slug for w in await db.scalars(select(Workspace))}
    found: list[Stored] = []

    scheduled = set(await db.scalars(select(Schedule.saved_query_id).where(Schedule.enabled)))
    for query in await db.scalars(select(SavedQuery)):
        kind = "scheduled query" if query.id in scheduled else "saved query"
        found.append(Stored(kind, workspaces[query.workspace_id], query.name, query.sql))

    for sheet in await db.scalars(select(Worksheet)):
        found.append(Stored("worksheet", workspaces[sheet.workspace_id], sheet.title, sheet.sql))

    for dashboard in await db.scalars(select(Dashboard)):
        place = workspaces[dashboard.workspace_id]
        for state, spec in (("published", dashboard.spec), ("draft", dashboard.draft_spec)):
            for path, sql in _sql_in(spec):
                name = f"{dashboard.name} ({state}) {path}"
                found.append(Stored("dashboard", place, name, sql))

    models = {m.id: m for m in await db.scalars(select(SemanticModel))}
    for definition in [
        *await db.scalars(select(SemanticDimension)),
        *await db.scalars(select(SemanticMetric)),
    ]:
        model = models[definition.model_id]
        place, name = workspaces[model.workspace_id], f"{model.slug}.{definition.name}"
        is_metric = isinstance(definition, SemanticMetric)
        for sql in (definition.expr, definition.filter if is_metric else None):
            if sql:
                kind = "semantic metric" if is_metric else "semantic dimension"
                found.append(Stored(kind, place, name, f"SELECT {sql}"))
    return found


async def _in_ducklake(catalog: Catalog) -> list[Stored]:
    """The live views and macros of one DuckLake catalog."""
    schema = catalog.metadata_schema or ""
    found: list[Stored] = []
    async with get_engine().connect() as conn:
        tables = set(
            await conn.scalars(
                text("SELECT table_name FROM information_schema.tables WHERE table_schema = :s"),
                {"s": schema},
            )
        )
        if "ducklake_view" in tables:
            rows = await conn.execute(
                text(
                    f'SELECT s.schema_name, v.view_name, v.sql FROM "{schema}".ducklake_view v '
                    f'JOIN "{schema}".ducklake_schema s ON s.schema_id = v.schema_id '
                    "WHERE v.end_snapshot IS NULL AND s.end_snapshot IS NULL"
                )
            )
            for owner, name, sql in rows:
                found.append(Stored("view", catalog.slug, f"{owner}.{name}", sql))
        # A catalog from before macro support has no macro tables.
        if "ducklake_macro_impl" in tables:
            rows = await conn.execute(
                text(
                    "SELECT s.schema_name, m.macro_name, i.sql, i.type "
                    f'FROM "{schema}".ducklake_macro m '
                    f'JOIN "{schema}".ducklake_macro_impl i ON i.macro_id = m.macro_id '
                    f'JOIN "{schema}".ducklake_schema s ON s.schema_id = m.schema_id '
                    "WHERE m.end_snapshot IS NULL AND s.end_snapshot IS NULL"
                )
            )
            for owner, name, sql, kind in rows:
                body = sql if kind == "table" else f"SELECT {sql}"
                found.append(Stored("macro", catalog.slug, f"{owner}.{name}", body))
    return found


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.parse_args()

    unread: list[str] = []
    async with async_session_factory() as db:
        stored = await _in_workspaces(db)
        catalogs = (await db.scalars(select(Catalog).where(Catalog.kind == KIND_DUCKLAKE))).all()
        for catalog in catalogs:
            try:
                stored += await _in_ducklake(catalog)
            except Exception as exc:  # noqa: BLE001 - report, never abort the sweep
                unread.append(f"catalog {catalog.slug}: could not read it ({type(exc).__name__})")
    await dispose_engine()

    listed = 0
    for item in sorted(stored):
        if found := reasons(item.sql):
            listed += 1
            print(f"{item.kind}: {item.place}: {item.name}")
            for reason in found:
                print(f"  {reason}")
    for line in unread:
        print(line)
    print(f"{len(stored)} checked, {listed} listed.")
    return 1 if listed or unread else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
