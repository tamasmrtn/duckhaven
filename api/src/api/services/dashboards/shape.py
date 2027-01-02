"""Statements that shape a widget's rows before they are drawn.

Shaping is SQL around the widget's own statement, so it runs where the data is,
under the viewer's grants, and the viewer can read and re-run what was asked.
Nothing a client sends is written into the statement.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlglot.tokens import Tokenizer, TokenType

#: A column the shaped statement adds: how many categories there were before the cut.
CATEGORIES = "_dh_categories"


def _quoted(name: str) -> str:
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def _body(sql: str) -> str:
    """``sql`` without a closing semicolon, so that it can be wrapped."""
    tokens = Tokenizer(dialect="duckdb").tokenize(sql)
    if tokens and tokens[-1].token_type == TokenType.SEMICOLON:
        return sql[: tokens[-1].start]
    return sql


def top_categories(
    sql: str,
    *,
    category: str,
    measures: Sequence[str],
    series: str | None,
    n: int,
    other: bool,
) -> str:
    """``sql`` cut to the ``n`` categories with the largest total of ``measures``,
    largest first, with the rest summed into one "Other" category when ``other``.

    Every row carries the number of categories there were."""
    x = _quoted(category)
    total = " + ".join(f"coalesce(sum({_quoted(m)}), 0)" for m in measures)
    head = f"""WITH _dh_rows AS (
{_body(sql)}
),
_dh_ranked AS (
  SELECT {x} AS _dh_key,
         row_number() OVER (ORDER BY {total} DESC, {x}) AS _dh_rank,
         count(*) OVER () AS {CATEGORIES}
  FROM _dh_rows
  GROUP BY {x}
),
_dh_joined AS (
  SELECT _dh_rows.*, _dh_rank, {CATEGORIES}
  FROM _dh_rows JOIN _dh_ranked ON {x} IS NOT DISTINCT FROM _dh_key
)"""
    kept = f"""SELECT * REPLACE (CAST({x} AS VARCHAR) AS {x})
  FROM _dh_joined WHERE _dh_rank <= {int(n)}"""
    if not other:
        return f"""{head}
SELECT * EXCLUDE (_dh_rank) FROM (
  {kept}
) ORDER BY _dh_rank"""
    # A category already called Other keeps its name; the rest take another.
    name = f"""(SELECT CASE WHEN coalesce(bool_or(CAST({x} AS VARCHAR) = 'Other'), false)
            THEN 'Other (rest)' ELSE 'Other' END
          FROM _dh_joined WHERE _dh_rank <= {int(n)})"""
    split = f"{_quoted(series)}, " if series else ""
    sums = ", ".join(f"sum({_quoted(m)}) AS {_quoted(m)}" for m in measures)
    return f"""{head}
SELECT * EXCLUDE (_dh_rank) FROM (
  {kept}
  UNION ALL BY NAME
  SELECT {name} AS {x}, {split}{sums}, {int(n) + 1} AS _dh_rank,
         max({CATEGORIES}) AS {CATEGORIES}
  FROM _dh_joined WHERE _dh_rank > {int(n)}
  {"GROUP BY " + _quoted(series) if series else "HAVING count(*) > 0"}
) ORDER BY _dh_rank{", " + _quoted(series) if series else ""}"""
