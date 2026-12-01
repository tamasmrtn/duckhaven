"""SQL allowlist enforced before dispatch (G-D8-a).

Data statements — `SELECT`, `INSERT`, `UPDATE`, `DELETE`, `MERGE` — and
catalog DDL — `CREATE`, `ALTER`, `DROP` — are permitted; everything that
could escape the per-query sandbox (`ATTACH`/`DETACH`, `COPY`/`EXPORT`,
`INSTALL`/`LOAD`, `SET`/`PRAGMA`, `CALL`, `VACUUM`, `PREPARE`/`EXECUTE`,
transaction control, …) is rejected. Multi-statement bodies must consist
entirely of allowed statements.

After the type check, `sql_denylist` refuses allowed-type statements that reach
a foreign database or DuckLake's internal metadata, and `CREATE SECRET` /
`DROP SECRET` are refused: DuckDB types them as `CREATE` and `DROP`, but they
manage storage credentials, which only the agent sets up.

Files are readable by path only over a network URL (`s3://`, `https://`, ...),
in every workspace: a filesystem path names the agent's own disk. The rule is
`statement_policy.check_query_path_reads`, which walks the same file readers the
session gate confines to its staging prefix.

The control plane uses DuckDB *as a parser*: `duckdb_parser.extract_statements`
is purely lexical/syntactic — no execution, no storage, no extensions
loaded. D1's intent ("control plane does not run DuckDB") is preserved
because we never bind to a database, and never call `.execute()` on user SQL.

Two kinds of statement are typed differently by each DuckDB line. A
row-returning `PRAGMA` is a `SELECT` to 1.5 and a `PRAGMA` to 2. A `PIVOT` without
an `IN` list first reads its values into a type: 1.5 expands it into that `CREATE`
and the query, and 2 calls the whole a `MULTI`. Both are judged the same on either.
"""

from __future__ import annotations

import re

import duckdb

from api.services.duckdb_parser import extract_statements, statement_type
from api.services.sql_denylist import ForeignAccessDenied, check_sql, has_nested_write, tokens
from api.services.statement_policy import (
    StatementNotAllowed,
    check_query_path_reads,
    check_query_path_reads_lexically,
    is_row_returning_pragma,
)

_ALLOWED_TYPES = {
    duckdb.StatementType.SELECT,
    duckdb.StatementType.INSERT,
    duckdb.StatementType.UPDATE,
    duckdb.StatementType.DELETE,
    duckdb.StatementType.MERGE_INTO,
    duckdb.StatementType.CREATE,
    duckdb.StatementType.ALTER,
    duckdb.StatementType.DROP,
}

# Derived rather than listed again, so a statement type admitted in future is
# gated as a write by default instead of silently becoming a permitted read.
_WRITE_TYPES = _ALLOWED_TYPES - {duckdb.StatementType.SELECT}

_PIVOT_WORDS = frozenset({"pivot", "pivot_wider"})
# What a query with a PIVOT in it may start with, past any parenthesis.
_QUERY_WORDS = _PIVOT_WORDS | {
    "select",
    "with",
    "from",
    "values",
    "describe",
    "desc",
    "summarize",
}
_DML_WORDS = frozenset({"insert", "update", "delete", "merge"})

# Comments DuckDB keeps at the front of a statement's text.
_LEADING_COMMENTS = re.compile(r"\A(?:\s+|--[^\n]*(?:\n|\Z)|/\*.*?\*/)*", re.DOTALL)
# `CREATE [OR REPLACE] [PERSISTENT | TEMP | TEMPORARY] SECRET`, and `DROP` likewise.
_SECRET_STATEMENT = re.compile(
    r"(?:create(?:\s+or\s+replace)?|drop)\s+(?:(?:persistent|temp|temporary)\s+)?secret\b",
    re.IGNORECASE,
)


class SQLNotAllowed(ValueError):
    """Raised when `assert_allowed` rejects the SQL.

    Carries a short, user-facing detail in `args[0]`; routers should
    re-raise as HTTP 422 with `{"error": "sql_not_allowed", "detail": ...}`.
    """


def assert_allowed(sql: str) -> None:
    try:
        statements = extract_statements(sql)
    except Exception as exc:  # ParserException et al
        raise SQLNotAllowed(f"SQL parse error: {exc}") from exc

    if not statements:
        raise SQLNotAllowed("Empty SQL")

    disallowed = {_type_name(s) for s in statements if not _is_allowed(s)}
    if disallowed:
        names = ", ".join(sorted(disallowed))
        raise SQLNotAllowed(
            f"Disallowed statement type(s): {names}. Allowed: SELECT, INSERT, "
            "UPDATE, DELETE, MERGE, CREATE, ALTER, DROP."
        )

    if any(_is_secret(s) for s in statements):
        raise SQLNotAllowed(
            "CREATE SECRET and DROP SECRET are not permitted: storage credentials are "
            "managed by DuckHaven."
        )

    # Re-raised as SQLNotAllowed to keep the router's 422 shape.
    try:
        parsed = check_sql(sql)
    except ForeignAccessDenied as exc:
        raise SQLNotAllowed(str(exc)) from exc

    try:
        if parsed is None:
            check_query_path_reads_lexically(sql)
        else:
            for stmt in parsed:
                check_query_path_reads(stmt)
    except StatementNotAllowed as exc:
        raise SQLNotAllowed(str(exc)) from exc


def _type_name(statement: duckdb.Statement) -> str:
    kind = statement_type(statement)
    return "UNKNOWN" if kind is None else kind.name


def _is_read(statement: duckdb.Statement) -> bool:
    kind = statement_type(statement)
    if kind == duckdb.StatementType.PRAGMA:
        # Never on the type alone: `IMPORT DATABASE` and `COPY FROM DATABASE` are
        # typed PRAGMA too (2), and so is every pragma that changes something.
        return is_row_returning_pragma(statement.query)
    return kind == duckdb.StatementType.SELECT


def _is_allowed(statement: duckdb.Statement) -> bool:
    kind = statement_type(statement)
    if kind == duckdb.StatementType.MULTI:
        return _is_pivot_query(statement.query)
    return kind in _WRITE_TYPES or _is_read(statement)


def _is_pivot_query(sql: str) -> bool:
    """Whether a ``MULTI`` statement is a query that pivots. ``COPY``, ``EXPLAIN``,
    ``PREPARE`` and a write whose source pivots are ``MULTI`` as well, and 1.5
    expands those into statements that are refused."""
    words = [w.lower() for w in tokens(sql)]
    first = next((w for w in words if w != "("), "")
    if first not in _QUERY_WORDS or _PIVOT_WORDS.isdisjoint(words):
        return False
    return first != "with" or _DML_WORDS.isdisjoint(words)


def _is_secret(statement: duckdb.Statement) -> bool:
    """True for ``CREATE SECRET`` and ``DROP SECRET``, which DuckDB types as an
    ordinary ``CREATE`` or ``DROP``."""
    if statement_type(statement) not in (duckdb.StatementType.CREATE, duckdb.StatementType.DROP):
        return False
    text = statement.query
    return _SECRET_STATEMENT.match(text, _LEADING_COMMENTS.match(text).end()) is not None


def is_read_only(sql: str) -> bool:
    """True iff every statement is a read with no write inside it.

    A ``PIVOT`` without an ``IN`` list is not: it creates the type of its columns.

    Used by the catalog-migration freeze gate to keep reads flowing while a
    catalog is read-only mid-migration. Reuses the same lexical parse as
    ``assert_allowed`` — no execution. Unparseable SQL is treated as not
    read-only so the stricter ``assert_allowed`` path reports the parse error."""
    try:
        statements = extract_statements(sql)
    except Exception:  # noqa: BLE001 - parse failure -> not provably read-only
        return False
    return bool(statements) and all(_is_read(s) for s in statements) and not has_nested_write(sql)


def is_write(sql: str) -> bool:
    """True iff some statement writes data or changes the catalog.

    Deliberately **not** the negation of :func:`is_read_only`. Three things are
    neither: SQL that does not parse, an empty body, and a statement this
    platform refuses outright (``EXPLAIN``, ``ATTACH``, ``PRAGMA``, …). Each is
    rejected for a reason that has nothing to do with write permission, so a
    caller gating on writes must let them through to ``assert_allowed`` and
    report *its* message instead.

    Answering "is this a write?" with "yes" for a typo would send someone off
    to grant write access, or an operator off to change a setting, when the fix
    is a missing letter.
    """
    try:
        statements = extract_statements(sql)
    except Exception:  # noqa: BLE001 - unparseable is not provably a write
        return False
    writes = _WRITE_TYPES | {duckdb.StatementType.MULTI}
    return any(statement_type(s) in writes for s in statements) or has_nested_write(sql)
