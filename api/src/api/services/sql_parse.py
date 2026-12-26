"""One sqlglot parse of a statement, shared by every check that reads it.

A submitted statement is parsed by the denylist, then again when its type is
classified, and in a scoped workspace three more times by the grant checks:
about 10 ms each for a 6 KB dbt model, all on the event loop. The checks run
within milliseconds of each other, so a small cache keyed on the text serves
all of them from the first parse.

:class:`DuckHavenDuckDB` is the dialect to read a user's statement with, shared or
not: sqlglot's DuckDB plus the sort-order clauses it lacks. Without it
``SET SORTED BY``, ``RESET SORTED BY`` and ``CREATE TABLE … SORTED BY`` are kept as
text, in which no check can see a table or a function.

The trees are shared, so a caller must only read them, never modify one;
``tests/unit/services/test_sql_parse.py`` holds every caller to that. A parse
that raises is not cached, and raises again for the next caller.
"""

from __future__ import annotations

import functools

import sqlglot
from sqlglot import exp
from sqlglot.dialects.duckdb import DuckDB
from sqlglot.parsers.duckdb import DuckDBParser


class _Parser(DuckDBParser):
    """DuckDB's sort-order clauses.

    A sort key is an expression the engine evaluates on every later write, so each
    one stays in the tree whatever it holds: these methods never drop a clause to
    reject it. A ``CREATE`` whose property parser returns nothing is built without
    that clause, which would hide what it reads from the checks.
    """

    def _parse_sort_keys(self) -> list[exp.Ordered]:
        return self._parse_wrapped_csv(self._parse_ordered)

    def _parse_alter_table_set(self) -> exp.AlterSet:
        if self._match_text_seq("SORTED", "BY"):
            return self.expression(exp.AlterSet(expressions=self._parse_sort_keys()))
        return super()._parse_alter_table_set()

    def _parse_alter_table_reset(self) -> exp.AlterSet | None:
        # Returning nothing is safe here: sqlglot keeps the whole ALTER as text.
        if self._match_text_seq("SORTED", "BY"):
            return self.expression(exp.AlterSet(option=exp.var("RESET SORTED BY")))
        return None

    ALTER_PARSERS = {
        **DuckDBParser.ALTER_PARSERS,
        "RESET": lambda self: self._parse_alter_table_reset(),
    }

    def _parse_property(self):
        if self._match_text_seq("SORTED", "BY"):
            return self.expression(exp.SortKeyProperty(this=self._parse_sort_keys()))
        return super()._parse_property()


class DuckHavenDuckDB(DuckDB):
    """sqlglot's DuckDB dialect, reading the sort-order clauses too."""

    Parser = _Parser


@functools.lru_cache(maxsize=16)
def parse_duckdb(sql: str) -> tuple[exp.Expression | None, ...]:
    """``sql`` parsed with :class:`DuckHavenDuckDB`, shared; read the result, never
    modify it."""
    return tuple(sqlglot.parse(sql, read=DuckHavenDuckDB))
