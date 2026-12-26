"""Object/function denials shared by both statement gates.

``sql_guard`` and ``statement_policy`` admit statement shapes, not which
database a statement reaches. Loading ``postgres`` for DuckLake opened three
holes: ``postgres_query`` against the catalog database, maintenance verbs
disguised as ``SELECT ... FROM ducklake_*()``, and direct writes to
``__ducklake_metadata_<alias>``. All are denied unconditionally, regardless of
feature flags.

Some functions get past a static check by what they take: SQL or a table name
inside a string, which no gate can read. Those are denied here too, along with
functions that return storage credentials or change shared engine state.

Some statement shapes get past a check of the statement's type, and are refused
here for the same reason: a write inside a query, which DuckDB 2.0 types as a
read; a name with more parts than ``catalog.schema.table``, which sqlglot and
DuckDB read differently; and triggers. So is a subquery in a sort key, which
DuckDB accepts when the key is set and then refuses on every write to the table.

Unparseable SQL falls back to a lexical check that over-matches on purpose.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import duckdb
from sqlglot import exp

from api.services.sql_parse import parse_duckdb

# Table functions that reach a foreign database. Non-postgres ones are listed so
# a future extension load cannot silently reopen the hole.
DENIED_FUNCTIONS = frozenset(
    {
        "postgres_query",
        "postgres_scan",
        "postgres_scan_pushdown",
        "postgres_execute",
        "mysql_query",
        "mysql_execute",
        "mysql_scan",
        "sqlite_query",
        "sqlite_scan",
        "sqlite_attach",
        "postgres_attach",
        "postgres_configure_pool",
        "pg_clear_cache",
        # DuckDB 2.0's names, beside 1.5's above.
        "postgres_clear_cache",
        "postgres_pin_connection",
        "postgres_close_pinned_connection",
    }
)

# Functions that run SQL, or read a table, named inside a string. No gate can see
# what the string names, so these are denied in every workspace: besides getting
# past grants, they reach `__ducklake_metadata_*`, which the prefix check below
# only recognizes as a table reference.
SQL_STRING_FUNCTIONS = frozenset(
    {"query", "query_table", "json_execute_serialized_sql", "duckdb_table_sample"}
)

# Built-in table macros over `query_table`. `histogram` is also an aggregate, so
# these are denied only where a table function goes.
SQL_STRING_TABLE_MACROS = frozenset({"histogram", "histogram_values"})

# Functions that return storage credentials, or name the secrets holding them.
CREDENTIAL_FUNCTIONS = frozenset({"iceberg_load_table_response", "duckdb_secrets", "which_secret"})

# Functions that change a catalog, or the engine every user of an agent shares.
ENGINE_WRITE_FUNCTIONS = frozenset(
    {
        # The table-function form of `CHECKPOINT`.
        "checkpoint",
        "force_checkpoint",
        "set_iceberg_table_properties",
        "remove_iceberg_table_properties",
        "set_iceberg_schema_properties",
        "remove_iceberg_schema_properties",
        "iceberg_to_ducklake",
        # DuckLake rewrites `cat.merge_adjacent_files()` into the prefixed verb,
        # so the method form carries no prefix to match.
        "merge_adjacent_files",
        "set_option",
        "enable_logging",
        "disable_logging",
        "truncate_duckdb_logs",
        "enable_profiling",
        "disable_profiling",
        # Take a raw memory pointer; no user query needs them.
        "arrow_scan",
        "arrow_scan_dumb",
        "pandas_scan",
        "python_arrow_scan",
        "python_map_function",
        "iceberg_rollback_to_snapshot",
        "iceberg_rewrite_data_files",
        "iceberg_expire_snapshots",
        # Objects outside the catalog, and the engine's own grammar.
        "create_external_resource",
        "register_external_resource",
        "register_external_resource_type",
        "deregister_external_resource",
        "destroy_external_resource",
        "add_grammar_extension",
        "remove_grammar_extension",
        # Writes a sequence named in a string.
        "setval",
    }
)

# Cannot collide with a catalog slug, which must start with a letter.
DUCKLAKE_METADATA_PREFIX = "__ducklake_metadata_"

# Denied by prefix so a future maintenance verb is refused by default. The
# read-only surface (`catalog.snapshots()`, time travel) has no prefix.
DUCKLAKE_FUNCTION_PREFIX = "ducklake_"


# `CHECKPOINT <catalog>` runs every DuckLake maintenance verb without the prefix.
# The gates' allowlists already refuse it only because of how sqlglot parses it;
# denied by name so the guarantee does not depend on that.
DENIED_COMMAND_HEADS = frozenset({"checkpoint"})


def function_name(node: exp.Expression) -> str | None:
    """The lower-cased name of a call sqlglot has no typed node for, else ``None``.

    Every gate reads names through this. ``node.this`` is a ``str`` for
    ``f()`` but an ``Identifier`` for ``"f"()``, and DuckDB runs both, so a
    check on ``this`` alone let the quoted spelling through.
    """
    if isinstance(node, exp.Anonymous):
        return node.name.lower()
    return None


class ForeignAccessDenied(Exception):
    """A statement reaches a foreign database or DuckLake's internal metadata."""

    def __init__(self, message: str, rule: str) -> None:
        super().__init__(message)
        self.rule = rule


def _deny_function(name: str) -> ForeignAccessDenied:
    return ForeignAccessDenied(
        f"{name}() is not permitted: it opens a connection to a foreign database.",
        "foreign_database_function",
    )


def _deny_maintenance(name: str) -> ForeignAccessDenied:
    return ForeignAccessDenied(
        f"{name}() is not permitted: DuckLake maintenance rewrites or deletes data, "
        "and DuckHaven does not run it from user SQL. Use the Lakehouse health page "
        "to see what a catalog needs.",
        "ducklake_maintenance_function",
    )


def _deny_command(name: str) -> ForeignAccessDenied:
    return ForeignAccessDenied(
        f"{name.upper()} is not permitted: it runs DuckLake's maintenance verbs, "
        "which rewrite and delete data. Use the Lakehouse health page to see what "
        "a catalog needs.",
        "ducklake_checkpoint",
    )


def _deny_sql_string(name: str) -> ForeignAccessDenied:
    return ForeignAccessDenied(
        f"{name}() is not permitted: it runs SQL or reads a table named inside a "
        "string, which DuckHaven cannot check. Name the table in the query itself.",
        "sql_string_function",
    )


def _deny_credential(name: str) -> ForeignAccessDenied:
    return ForeignAccessDenied(
        f"{name}() is not permitted: it exposes storage credentials.",
        "credential_function",
    )


def _deny_engine_write(name: str) -> ForeignAccessDenied:
    return ForeignAccessDenied(
        f"{name}() is not permitted: it changes a catalog or the shared query engine "
        "outside DuckHaven's control.",
        "engine_write_function",
    )


# The denials matched as calls, for the checks below.
_CALL_DENIALS = (
    (SQL_STRING_FUNCTIONS | SQL_STRING_TABLE_MACROS, _deny_sql_string),
    (CREDENTIAL_FUNCTIONS, _deny_credential),
    (ENGINE_WRITE_FUNCTIONS, _deny_engine_write),
)


def _leading_words(stmt: exp.Expression) -> list[str]:
    """The leading bare words of a statement sqlglot could not model as SQL.

    Root only, so a column named `checkpoint` in a `Select` is not matched.
    """
    if isinstance(stmt, exp.Column | exp.Alias | exp.Command):
        return stmt.sql(dialect="duckdb").lower().replace('"', " ").split()
    return []


def _deny_metadata(ref: str) -> ForeignAccessDenied:
    return ForeignAccessDenied(
        f"{ref!r} is DuckLake's internal catalog metadata and is not queryable. "
        "Use the catalog browser, or query the tables themselves.",
        "ducklake_metadata_access",
    )


def _deny_nested_write() -> ForeignAccessDenied:
    return ForeignAccessDenied(
        "INSERT, UPDATE, DELETE, MERGE and TRUNCATE are not permitted inside another "
        "statement. Run the write as a statement of its own.",
        "nested_write",
    )


def _deny_nested_name(name: str) -> ForeignAccessDenied:
    return ForeignAccessDenied(
        f"{name!r} has too many parts: name a table as catalog.schema.table and a "
        "schema as catalog.schema.",
        "nested_name",
    )


def _deny_sort_subquery() -> ForeignAccessDenied:
    return ForeignAccessDenied("A sort key cannot contain a subquery.", "sort_key_subquery")


def _deny_secret() -> ForeignAccessDenied:
    return ForeignAccessDenied(
        "CREATE SECRET and DROP SECRET are not permitted: storage credentials are "
        "managed by DuckHaven.",
        "secret_ddl",
    )


def _deny_trigger() -> ForeignAccessDenied:
    return ForeignAccessDenied("Triggers are not supported.", "trigger")


_DATA_WRITES = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.TruncateTable)
_DATA_WRITE_WORDS = frozenset({"insert", "update", "delete", "merge", "truncate"})


def nested_writes(stmt: exp.Expression) -> list[exp.Expression]:
    """The writes inside ``stmt``, other than ``stmt`` itself.

    DuckDB 2.0 runs a write in a CTE and types the whole statement ``SELECT``, so
    every check that decides by statement type must look inside as well. The
    branches of a ``MERGE`` are nodes of the same classes, and are not writes of
    their own.
    """
    return [
        node
        for node in stmt.find_all(*_DATA_WRITES)
        if node is not stmt and not isinstance(node.parent, exp.When)
    ]


# A token's text: a string, a quoted identifier, a word, or one other character.
_TOKEN = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|\w+|.""", re.DOTALL)


def tokens(sql: str, *, strings: bool = False) -> list[str]:
    """``sql`` as DuckDB tokenizes it, without comments, and with each string as
    ``''`` unless ``strings`` asks for its text."""
    data = sql.encode()  # offsets are in bytes
    tokens = duckdb.tokenize(sql)
    words = []
    for i, (start, kind) in enumerate(tokens):
        if kind == duckdb.token_type.string_const and not strings:
            words.append("''")
        elif kind != duckdb.token_type.comment:
            end = tokens[i + 1][0] if i + 1 < len(tokens) else len(data)
            match = _TOKEN.match(data[start:end].decode(errors="replace"))
            words.append(match.group() if match else "")
    return words


_SECRET_MODIFIERS = frozenset({"or", "replace", "persistent", "temp", "temporary"})


def has_secret_ddl(sql: str) -> bool:
    """Whether a statement in ``sql`` is ``CREATE SECRET`` or ``DROP SECRET``, which
    DuckDB types as an ordinary ``CREATE`` or ``DROP``.

    Read from the tokens, where a comment between two words is not a word.
    """
    words = [word.lower() for word in tokens(sql)]
    for i, word in enumerate(words):
        if word in ("create", "drop") and (i == 0 or words[i - 1] == ";"):
            rest = (w for w in words[i + 1 :] if w not in _SECRET_MODIFIERS)
            if next(rest, "") == "secret":
                return True
    return False


def _has_nested_write_lexically(sql: str) -> bool:
    """:func:`nested_writes` for SQL sqlglot cannot model: a write's keyword where a
    parenthesized query starts, or after the CTEs at its head."""
    depth, before = 0, ""
    for word in tokens(sql):
        if depth and before in ("(", ")") and word.lower() in _DATA_WRITE_WORDS:
            return True
        depth += (word == "(") - (word == ")")
        before = word
    return False


def has_nested_write(sql: str) -> bool:
    """Whether a statement in ``sql`` writes inside another statement."""
    try:
        statements = parse_duckdb(sql)
    except Exception:  # noqa: BLE001 - unparseable falls back to the lexical check
        return _has_nested_write_lexically(sql)
    return any(
        _has_nested_write_lexically(stmt.sql(dialect="duckdb"))
        if isinstance(stmt, exp.Command)
        else nested_writes(stmt)
        for stmt in statements
        if stmt is not None
    )


def _schema_ddl_names(tokens: list[str]) -> Iterator[list[str]]:
    """The name of each schema a ``CREATE SCHEMA`` or ``DROP SCHEMA`` names, in parts."""
    for i, word in enumerate(tokens):
        if word.lower() != "schema" or i == 0:
            continue
        if tokens[i - 1].lower() not in ("create", "replace", "drop"):
            continue
        rest = iter(tokens[i + 1 :])
        parts: list[str] = []
        for token in rest:
            if not parts and token.lower() in ("if", "not", "exists"):
                continue
            parts.append(token)
            separator = next(rest, "")
            if separator == ".":
                continue
            yield parts
            parts = []
            if separator != ",":
                break


def check_schema_ddl(sql: str) -> None:
    """Refuse ``CREATE SCHEMA`` and ``DROP SCHEMA`` of a name with more than two parts.

    Read from the tokens because sqlglot keeps only the last two, so the schema it
    reports is not the one the engine would create or drop.
    """
    if "schema" not in sql.lower():
        return
    for parts in _schema_ddl_names(tokens(sql)):
        if len(parts) > 2:
            raise _deny_nested_name(".".join(parts))


# The reserved words a query can start with. `values` is not reserved, and starts
# one only where a row follows it.
_QUERY_STARTS = frozenset(
    {
        "select",
        "from",
        "table",
        "with",
        "show",
        "describe",
        "desc",
        "summarize",
        "pivot",
        "pivot_wider",
        "pivot_longer",
        "unpivot",
    }
)


def check_sort_keys(sql: str) -> None:
    """Refuse a subquery in a sort key.

    Read from the tokens because sqlglot does not know every subquery: it reads
    ``(SHOW t)`` as a column named ``show`` with the alias ``t``.
    """
    if "sorted" not in sql.lower():
        return
    words = [word.lower() for word in tokens(sql)]
    for i, word in enumerate(words):
        if word != "sorted" or words[i + 1 : i + 3] != ["by", "("]:
            continue
        depth = 1  # the clause's own parenthesis
        for j in range(i + 3, len(words)):
            depth += (words[j] == "(") - (words[j] == ")")
            if depth == 0:
                break
            if words[j] == "(":
                first, second = (words[j + 1 : j + 3] + ["", ""])[:2]
                if first in _QUERY_STARTS or (first == "values" and second == "("):
                    raise _deny_sort_subquery()


def _check_shape(stmt: exp.Expression) -> None:
    """Refuse the statement shapes the module docstring lists."""
    if isinstance(stmt, exp.Create | exp.Drop) and stmt.args.get("kind") == "TRIGGER":
        raise _deny_trigger()
    if nested_writes(stmt):
        raise _deny_nested_write()
    # `UPDATE EXTENSIONS`, which sqlglot reads as an update of a table by that name.
    if isinstance(stmt, exp.Update) and not stmt.expressions:
        raise ForeignAccessDenied(
            "UPDATE without SET is not permitted: agents manage their own extensions.",
            "engine_write_function",
        )
    for table in stmt.find_all(exp.Table):
        if isinstance(table.this, exp.Dot):
            raise _deny_nested_name(".".join(part.name for part in table.parts))
    # `COMMENT ON COLUMN` of a table in a nested schema.
    if isinstance(stmt, exp.Comment) and isinstance(stmt.this, exp.Dot):
        raise _deny_nested_name(stmt.this.sql(dialect="duckdb"))
    if isinstance(stmt, exp.Use) and isinstance(stmt.this, exp.Table) and stmt.this.catalog:
        raise _deny_nested_name(".".join(part.name for part in stmt.this.parts))


def check_statement(stmt: exp.Expression) -> None:
    """Raise :class:`ForeignAccessDenied` if ``stmt`` touches a denied name, or has a
    shape its type does not show."""
    # sqlglot kept it as text, so its functions and names are invisible to a walk.
    if isinstance(stmt, exp.Command):
        _check_lexically(stmt.sql(dialect="duckdb"))
    _check_shape(stmt)

    # `CHECKPOINT db` and `FORCE CHECKPOINT db` put the keyword first or second.
    for word in _leading_words(stmt)[:2]:
        if word in DENIED_COMMAND_HEADS:
            raise _deny_command(word)

    for node in stmt.find_all(exp.Anonymous):
        name = function_name(node)
        if name in DENIED_FUNCTIONS:
            raise _deny_function(name)
        if name.startswith(DUCKLAKE_FUNCTION_PREFIX):
            raise _deny_maintenance(name)
        if name in SQL_STRING_TABLE_MACROS and not isinstance(node.parent, exp.Table):
            continue
        for names, deny in _CALL_DENIALS:
            if name in names:
                raise deny(name)

    # Check every part of a table reference: `cat.schema.table` puts the catalog
    # in `.catalog`, but `USE cat` parses it into `.name`, a two-part into `.db`.
    for table in stmt.find_all(exp.Table):
        for part in (table.catalog, table.db, table.name):
            if part and part.lower().startswith(DUCKLAKE_METADATA_PREFIX):
                raise _deny_metadata(part)


def check_sql(sql: str) -> list[exp.Expression] | None:
    """Raise :class:`ForeignAccessDenied` if any statement in ``sql`` is denied.

    For gates with no sqlglot AST of their own. Returns the statements it parsed,
    so the caller can run further checks on the same AST, or ``None`` when sqlglot
    could not parse ``sql`` and the lexical check was used instead.
    """
    check_schema_ddl(sql)
    check_sort_keys(sql)
    try:
        statements = parse_duckdb(sql)
    except Exception:  # noqa: BLE001 - unparseable falls back to the lexical check
        _check_lexically(sql)
        return None

    parsed = [s for s in statements if s is not None]
    if not parsed:
        # Nothing parsed; DuckDB's own parse decides validity.
        _check_lexically(sql)
        return None
    for stmt in parsed:
        check_statement(stmt)
    return parsed


_TRIGGER_DDL = re.compile(r"\b(?:create|drop)\s+(?:\w+\s+){0,3}trigger\b")


def _check_lexically(sql: str) -> None:
    lowered = sql.lower()
    if _TRIGGER_DDL.search(lowered):
        raise _deny_trigger()
    if has_secret_ddl(sql):
        raise _deny_secret()
    if _has_nested_write_lexically(sql):
        raise _deny_nested_write()
    for name in DENIED_FUNCTIONS:
        if name in lowered:
            raise _deny_function(name)
    # Checked before the function prefix, which "ducklake_" also matches.
    if DUCKLAKE_METADATA_PREFIX in lowered:
        raise _deny_metadata(DUCKLAKE_METADATA_PREFIX + "*")
    if DUCKLAKE_FUNCTION_PREFIX in lowered:
        raise _deny_maintenance(DUCKLAKE_FUNCTION_PREFIX + "*")
    for name in DENIED_COMMAND_HEADS:
        if re.search(rf"\b{name}\b", lowered):
            raise _deny_command(name)
    # Matched as a call, not a substring: `query` alone is an ordinary word.
    for names, deny in _CALL_DENIALS:
        for name in names:
            if re.search(rf'\b{name}\b"?\s*\(', lowered):
                raise deny(name)
