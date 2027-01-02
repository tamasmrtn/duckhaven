"""Statements that shape a widget's rows before they are drawn.

Shaping is SQL around the widget's own statement, so it runs where the data is,
under the viewer's grants, and the viewer can read and re-run what was asked.
Nothing a client sends is written into the statement.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from sqlglot.tokens import Tokenizer, TokenType

from .spec.base import (
    MAX_BOXES,
    MAX_HISTOGRAM_BINS,
    PIVOT_CELLS,
    PIVOT_COLUMNS,
    TABLE_LIMIT,
)

#: A column the shaped statement adds: how many categories there were before the cut.
CATEGORIES = "_dh_categories"
#: How many rows a shaped statement could not use: a missing or unusable value.
UNUSED = "_dh_unused"
#: Whether a histogram's bins came out wider than its file asked.
WIDENED = "_dh_widened"
#: A table's page: the rows that match its search, and the rows there are.
MATCHED = "_dh_matched"
TOTAL = "_dh_total"
#: Which of a pivot row's keys are summed over: GROUPING(rows..., across...).
GROUPING = "_dh_grouping"
#: Columns with this start are the statement's own, not the widget's.
HIDDEN = "_dh_"

#: The most outliers a box lists, the furthest first.
MAX_OUTLIERS = 100
#: The points a violin's outline is computed at, over values first put in this
#: many narrow bins, so that its cost does not grow with the rows.
VIOLIN_POINTS = 64
VIOLIN_BINS = 512


def _quoted(name: str) -> str:
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def _body(sql: str) -> str:
    """``sql`` without a closing semicolon, so that it can be wrapped."""
    tokens = Tokenizer(dialect="duckdb").tokenize(sql)
    if tokens and tokens[-1].token_type == TokenType.SEMICOLON:
        return sql[: tokens[-1].start]
    return sql


def _literal(text: str) -> str:
    escaped = text.replace("'", "''")
    return f"'{escaped}'"


def page(
    sql: str,
    *,
    sort: tuple[str, bool] | None,
    search: bool,
    hidden: Sequence[str],
    ranged: Sequence[str],
    limit: int,
    offset: int,
) -> str:
    """One page of ``sql``'s rows, sorted and searched over all of them.

    ``sort`` is a column and whether it descends; without it the rows keep their
    order. ``search`` keeps the rows holding the bound ``$_dh_search``, in any
    letter case, in a column that is not ``hidden``. Each row carries how many
    matched, how many there are, and the lowest and highest value of each
    ``ranged`` column over all of them, as ``_dh_lo_<i>`` and ``_dh_hi_<i>``."""
    marks = ["row_number() OVER () AS _dh_at", f"count(*) OVER () AS {TOTAL}"]
    if search:
        shown = "*"
        if hidden:
            shown = f"lambda c: c NOT IN ({', '.join(map(_literal, hidden))})"
        marks.append(f"concat_ws(chr(31), *COLUMNS({shown})) AS _dh_text")
    for i, name in enumerate(ranged):
        column = _quoted(name)
        marks.append(f"min({column}) OVER () AS _dh_lo_{i}")
        marks.append(f"max({column}) OVER () AS _dh_hi_{i}")
    where = "WHERE contains(lower(_dh_text), lower($_dh_search))\n" if search else ""
    order = "_dh_at"
    if sort is not None:
        order = f"{_quoted(sort[0])} {'DESC' if sort[1] else 'ASC'} NULLS LAST, _dh_at"
    return f"""WITH _dh_rows AS (
{_body(sql)}
),
_dh_marked AS (
  SELECT *, {", ".join(marks)}
  FROM _dh_rows
)
SELECT * EXCLUDE (_dh_at{", _dh_text" if search else ""}), count(*) OVER () AS {MATCHED}
FROM _dh_marked
{where}ORDER BY {order}
LIMIT {int(limit)} OFFSET {int(offset)}"""


def records(
    sql: str,
    *,
    time_column: str | None,
    sort: tuple[str, bool] | None,
    search: bool,
    limit: int,
    offset: int,
) -> str:
    """One page of the rows behind a mark, which may be millions: a top-N, where
    :func:`page` holds every row to count them. :func:`records_count` counts.

    Sorted by ``sort``, else newest first by ``time_column``, else as ``sql``
    orders them. A sort ends in every column, so that pages never overlap."""
    order = []
    if sort is not None:
        order.append(f"{_quoted(sort[0])} {'DESC' if sort[1] else 'ASC'} NULLS LAST")
    if time_column is not None:
        order.append(f"{_quoted(time_column)} DESC NULLS LAST")
    if order:
        order.append("COLUMNS(*)")
    exclude = f" EXCLUDE ({_quoted(time_column)})" if time_column else ""
    where = f"WHERE {_holds(time_column)}\n" if search else ""
    ordered = f"ORDER BY {', '.join(order)}\n" if order else ""
    return f"""WITH _dh_rows AS (
{_body(sql)}
)
SELECT *{exclude}
FROM _dh_rows
{where}{ordered}LIMIT {int(limit)} OFFSET {int(offset)}"""


def records_count(sql: str, *, time_column: str | None, search: bool) -> str:
    """One row: how many rows :func:`records` pages, and how many hold its search."""
    matched = f"count(*) FILTER (WHERE {_holds(time_column)})" if search else "count(*)"
    return f"""WITH _dh_rows AS (
{_body(sql)}
)
SELECT count(*) AS {TOTAL}, {matched} AS {MATCHED} FROM _dh_rows"""


def _holds(time_column: str | None) -> str:
    """Whether a row holds the bound ``$_dh_search``, in any letter case."""
    shown = f"lambda c: c <> {_literal(time_column)}" if time_column else "*"
    return f"contains(lower(concat_ws(chr(31), *COLUMNS({shown}))), lower($_dh_search))"


def totals(sql: str, values: Mapping[str, str]) -> str:
    """One row: each of ``values``' columns of ``sql`` added up as it says."""
    added = ", ".join(f"{agg}({_quoted(name)}) AS {_quoted(name)}" for name, agg in values.items())
    return f"""WITH _dh_rows AS (
{_body(sql)}
)
SELECT {added} FROM _dh_rows"""


def pivot_sets(
    rows: Sequence[str],
    across: Sequence[str],
    *,
    row_totals: bool,
    column_totals: bool,
    subtotals: bool,
) -> list[tuple[str, ...]]:
    """The groupings a pivot reads, its cells first: every row column and column
    across, then what its totals sum over."""
    levels = [len(rows)] + (list(range(len(rows) - 1, 0, -1)) if subtotals else [])
    sets: list[tuple[str, ...]] = []
    for level in levels:
        sets.append((*rows[:level], *across))
        if row_totals:
            sets.append(tuple(rows[:level]))
    if column_totals:
        sets.append(tuple(across))
        if row_totals:
            sets.append(())
    return sets


def rollup(sql: str, sets: Sequence[Sequence[str]], values: Mapping[str, str]) -> str:
    """``sql``'s ``values`` added up over each of ``sets``, the first of which
    holds every key."""
    keys = ", ".join(map(_quoted, sets[0]))
    grouped = ", ".join(f"({', '.join(map(_quoted, names))})" for names in sets)
    added = ", ".join(f"{agg}({_quoted(name)}) AS {_quoted(name)}" for name, agg in values.items())
    return f"""WITH _dh_in AS (
{_body(sql)}
)
SELECT {keys}, {added}, GROUPING({keys}) AS {GROUPING}
FROM _dh_in
GROUP BY GROUPING SETS ({grouped})"""


def pivot(sql: str, *, rows: Sequence[str], across: Sequence[str], values: int) -> str:
    """A grouped statement cut to the columns and rows a pivot draws, each row
    placed by ``_dh_line`` and ``_dh_col``.

    ``sql`` carries GROUPING(rows..., across...) as ``_dh_grouping``. The first
    columns and rows in key order are kept, so that the cells stay within
    PIVOT_COLUMNS across and PIVOT_CELLS in all. Totals are of everything, cut
    or not."""
    size = len(rows) + len(across)
    down = [1 << (size - 1 - i) for i in range(len(rows))]
    rows_mask, across_mask = sum(down), (1 << len(across)) - 1
    most = PIVOT_COLUMNS // values
    r, a = [_quoted(n) for n in rows], [_quoted(n) for n in across]

    def same(table: str, names: list[str]) -> str:
        return " AND ".join(f"{table}.{n} IS NOT DISTINCT FROM _dh_src.{n}" for n in names)

    under = " AND ".join(
        f"((_dh_src.{GROUPING} & {bit}) <> 0 OR k.{n} IS NOT DISTINCT FROM _dh_src.{n})"
        for n, bit in zip(r, down, strict=True)
    )
    return f"""WITH _dh_src AS MATERIALIZED (
{_body(sql)}
),
_dh_heads AS (
  SELECT {", ".join(a)},
         row_number() OVER (ORDER BY {", ".join(f"{n} NULLS LAST" for n in a)}) AS _dh_col
  FROM (SELECT DISTINCT {", ".join(a)} FROM _dh_src WHERE ({GROUPING} & {across_mask}) = 0)
),
_dh_lines AS (
  SELECT {", ".join(r)},
         row_number() OVER (ORDER BY {", ".join(f"{n} NULLS LAST" for n in r)}) AS _dh_line
  FROM (SELECT DISTINCT {", ".join(r)} FROM _dh_src WHERE ({GROUPING} & {rows_mask}) = 0)
),
_dh_kept AS (
  SELECT * FROM _dh_lines
  WHERE _dh_line <= (
    SELECT least({TABLE_LIMIT}, greatest(1,
             {PIVOT_CELLS} // ({values} * greatest(1, least({most}, count(*))))))
    FROM _dh_heads)
)
SELECT _dh_src.*, _dh_heads._dh_col, _dh_kept._dh_line,
       (SELECT count(*) FROM _dh_heads) AS _dh_col_count,
       (SELECT count(*) FROM _dh_lines) AS _dh_line_count
FROM _dh_src
LEFT JOIN _dh_heads
  ON (_dh_src.{GROUPING} & {across_mask}) = 0 AND {same("_dh_heads", a)}
LEFT JOIN _dh_kept
  ON (_dh_src.{GROUPING} & {rows_mask}) = 0 AND {same("_dh_kept", r)}
WHERE ((_dh_src.{GROUPING} & {across_mask}) <> 0 OR _dh_heads._dh_col <= {most})
  AND EXISTS (SELECT 1 FROM _dh_kept AS k WHERE {under})
ORDER BY _dh_kept._dh_line NULLS LAST, _dh_heads._dh_col NULLS LAST"""


def lay_out(
    records: Sequence[Mapping[str, object]],
    *,
    rows: Sequence[str],
    across: Sequence[str],
    values: Sequence[str],
) -> dict:
    """A pivot's grid from the rows its statement gave: the headings across, and a
    line per row of the grid, each group's subtotal after its rows."""

    def key(record: Mapping[str, object], names: Sequence[str]) -> str:
        return json.dumps([record.get(n) for n in names], default=str)

    across_mask = (1 << len(across)) - 1
    heads: dict[int, list] = {}
    columns: dict[str, int] = {}
    leaves: dict[int, list] = {}
    # A line's cells and total, by how many row columns it keeps and their values.
    found: dict[tuple[int, str], tuple[dict[str, list], list]] = {}
    for record in records:
        grouping = int(record[GROUPING])
        level = len(rows) - (grouping >> len(across)).bit_count()
        cells, total = found.setdefault((level, key(record, rows[:level])), ({}, []))
        value = [record.get(name) for name in values]
        if grouping & across_mask:
            total.extend(value)
        else:
            heading = key(record, across)
            cells[heading] = value
            if record.get("_dh_col") is not None:
                heads[int(record["_dh_col"])] = [record.get(n) for n in across]
        if level == len(rows) and record.get("_dh_line") is not None:
            leaves[int(record["_dh_line"])] = [record.get(n) for n in rows]
    ordered = [heads[i] for i in sorted(heads)]
    for i, head in enumerate(ordered):
        columns[json.dumps(head, default=str)] = i

    def line(level: int, keys: list) -> dict | None:
        cells, total = found.get((level, json.dumps(keys, default=str)), ({}, []))
        if not cells and not total:
            return None
        grid: list = [None] * len(ordered)
        for heading, value in cells.items():
            at = columns.get(heading)
            if at is not None:
                grid[at] = value
        return {"keys": keys, "cells": grid, "total": total or None}

    lines: list[dict] = []
    keyed = [leaves[i] for i in sorted(leaves)]
    for i, keys in enumerate(keyed):
        lines.append(line(len(rows), keys))
        after = keyed[i + 1] if i + 1 < len(keyed) else None
        # Close each group this row is the last of, the innermost first.
        for level in range(len(rows) - 1, 0, -1):
            if after is None or after[:level] != keys[:level]:
                lines.append(line(level, keys[:level]))
    grand = line(0, [])
    return {
        "rows": list(rows),
        "across": list(across),
        "values": list(values),
        "columns": ordered,
        "lines": [entry for entry in lines if entry is not None],
        "totals": {"cells": grand["cells"], "total": grand["total"]} if grand else None,
    }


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


def capped(sql: str, *, n: int) -> str:
    """The first ``n`` rows of ``sql``, each saying how many rows there were."""
    return f"""WITH _dh_rows AS (
{_body(sql)}
)
SELECT *, count(*) OVER () AS {CATEGORIES} FROM _dh_rows LIMIT {int(n)}"""


def histogram(sql: str, *, value: str, bins: int | None, width: float | None) -> str:
    """``sql``'s ``value`` counted into bins of equal width, each with its share
    and the running total.

    Without ``bins`` or ``width``, the bins are round numbers, about as many as
    Sturges' rule gives, and at least one wide over whole numbers. The last bin
    holds the largest value."""
    if bins is not None:
        # Exactly the bins asked for, from the smallest value to the largest.
        plan = f"""_dh_plan AS (
  SELECT lo AS first, CASE WHEN hi > lo THEN (hi - lo) / {int(bins)} ELSE 1 END AS width,
         CASE WHEN hi > lo THEN {int(bins)} ELSE 1 END AS bins, false AS widened, n
  FROM _dh_stats WHERE n > 0
)"""
    elif width is not None:
        asked = float(width)
        plan = f"""_dh_sized AS (
  SELECT *, greatest({asked!r}, (hi - lo) / {MAX_HISTOGRAM_BINS - 1}) AS width
  FROM _dh_stats WHERE n > 0
),
_dh_plan AS (
  SELECT floor(round(lo / width, 9)) * width AS first, width,
         greatest(1, CAST(ceil(round((hi - floor(round(lo / width, 9)) * width) / width, 9))
                          AS BIGINT)) AS bins,
         width > {asked!r} AS widened, n
  FROM _dh_sized
)"""
    else:
        plan = """_dh_raw AS (
  SELECT *, (hi - lo) / least(50, greatest(5, ceil(log2(n)) + 1)) AS raw
  FROM _dh_stats WHERE n > 0
),
_dh_scaled AS (
  SELECT *, pow(10, floor(log10(CASE WHEN raw > 0 THEN raw ELSE 1 END))) AS magnitude
  FROM _dh_raw
),
_dh_rounded AS (
  SELECT *, CASE WHEN raw <= 0 THEN 1
                 WHEN raw / magnitude <= 1 THEN magnitude
                 WHEN raw / magnitude <= 2 THEN 2 * magnitude
                 WHEN raw / magnitude <= 2.5 THEN 2.5 * magnitude
                 WHEN raw / magnitude <= 5 THEN 5 * magnitude
                 ELSE 10 * magnitude END AS nice
  FROM _dh_scaled
),
_dh_sized AS (
  SELECT *, CASE WHEN whole THEN greatest(1, ceil(nice)) ELSE nice END AS width
  FROM _dh_rounded
),
_dh_plan AS (
  SELECT floor(round(lo / width, 9)) * width AS first, width,
         greatest(1, CAST(ceil(round((hi - floor(round(lo / width, 9)) * width) / width, 9))
                          AS BIGINT)) AS bins,
         false AS widened, n
  FROM _dh_sized
)"""
    return f"""WITH _dh_rows AS (
{_body(sql)}
),
_dh_values AS (
  SELECT CAST({_quoted(value)} AS DOUBLE) AS v FROM _dh_rows
),
_dh_stats AS (
  SELECT min(v) FILTER (WHERE isfinite(v)) AS lo,
         max(v) FILTER (WHERE isfinite(v)) AS hi,
         count(*) FILTER (WHERE isfinite(v)) AS n,
         bool_and(v = floor(v)) FILTER (WHERE isfinite(v)) AS whole,
         count(*) - count(*) FILTER (WHERE isfinite(v)) AS unused
  FROM _dh_values
),
{plan},
_dh_counts AS (
  SELECT least(CAST(floor(round((v - first) / width, 9)) AS BIGINT), bins - 1) AS i,
         count(*) AS c
  FROM _dh_values, _dh_plan
  WHERE isfinite(v)
  GROUP BY 1
),
_dh_slots AS (
  SELECT unnest(range(bins)) AS i, first, width, widened, n FROM _dh_plan
)
SELECT round(first + i * width, 10) AS bin_start,
       round(first + (i + 1) * width, 10) AS bin_end,
       coalesce(c, 0) AS "count",
       coalesce(c, 0) / n AS share,
       CAST(sum(coalesce(c, 0)) OVER (ORDER BY i) AS BIGINT) AS cumulative,
       sum(coalesce(c, 0)) OVER (ORDER BY i) / n AS cumulative_share,
       (SELECT unused FROM _dh_stats) AS {UNUSED},
       widened AS {WIDENED}
FROM _dh_slots LEFT JOIN _dh_counts USING (i)
ORDER BY i"""


_BOX_ORDER = {
    "category_asc": "k NULLS LAST",
    "category_desc": "k DESC NULLS LAST",
    "value_asc": "med, k NULLS LAST",
    "value_desc": "med DESC, k NULLS LAST",
}


def boxplot(
    sql: str,
    *,
    value: str,
    category: str | None,
    outliers: bool,
    violin: bool,
    sort: str | None,
) -> str:
    """The five numbers of ``value`` in each ``category``, one row a box.

    With ``outliers``, the whiskers reach the furthest value within one and a
    half times the middle half, and the values past them are listed; without,
    the whiskers reach the smallest and largest. ``violin`` adds the outline of
    each box's spread: a Gaussian kernel estimate, Silverman's bandwidth."""
    order = _BOX_ORDER[sort or "category_asc"]
    key = f"CAST({_quoted(category)} AS VARCHAR)" if category else "''"
    fence = "v < q1 - 1.5 * (q3 - q1) OR v > q3 + 1.5 * (q3 - q1)" if outliers else "false"
    ctes = [
        f"""_dh_rows AS (
{_body(sql)}
)""",
        f"""_dh_values AS (
  SELECT {key} AS k, CAST({_quoted(value)} AS DOUBLE) AS v FROM _dh_rows
)""",
        """_dh_clean AS (
  SELECT * FROM _dh_values WHERE isfinite(v)
)""",
        f"""_dh_boxes AS (
  SELECT k, count(*) AS n, min(v) AS lo, max(v) AS hi,
         quantile_cont(v, 0.25) AS q1, quantile_cont(v, 0.5) AS med,
         quantile_cont(v, 0.75) AS q3, coalesce(stddev_samp(v), 0) AS sd,
         count(*) OVER () AS boxes
  FROM _dh_clean
  GROUP BY k
  ORDER BY {order}
  LIMIT {MAX_BOXES}
)""",
        """_dh_points AS (
  SELECT _dh_boxes.*, v
  FROM _dh_boxes JOIN _dh_clean ON _dh_clean.k IS NOT DISTINCT FROM _dh_boxes.k
)""",
        f"""_dh_whiskers AS (
  SELECT k,
         min(v) FILTER (WHERE NOT ({fence})) AS low,
         max(v) FILTER (WHERE NOT ({fence})) AS high,
         count(*) FILTER (WHERE {fence}) AS outlier_count,
         coalesce(list_slice(list(v ORDER BY abs(v - med) DESC, v) FILTER (WHERE {fence}),
                             1, {MAX_OUTLIERS}), []) AS outliers
  FROM _dh_points
  GROUP BY k
)""",
    ]
    extra = ""
    joined = ""
    if violin:
        ctes += [
            """_dh_spread AS (
  SELECT k, n, lo, hi,
         coalesce(nullif(0.9 * least(sd, nullif((q3 - q1) / 1.34, 0)) * pow(n, -0.2), 0),
                  nullif(0.9 * sd * pow(n, -0.2), 0), 1) AS h
  FROM _dh_boxes
)""",
            f"""_dh_fine AS (
  SELECT k, v_bin, count(*) AS c, avg(v) AS centre
  FROM (
    SELECT _dh_spread.k, v,
           CASE WHEN hi > lo
                THEN least(CAST(floor((v - lo) / (hi - lo) * {VIOLIN_BINS}) AS INTEGER),
                           {VIOLIN_BINS - 1})
                ELSE 0 END AS v_bin
    FROM _dh_spread JOIN _dh_clean ON _dh_clean.k IS NOT DISTINCT FROM _dh_spread.k
  ) AS _dh_placed
  GROUP BY k, v_bin
)""",
            f"""_dh_density AS (
  SELECT _dh_grid.k, j, g,
         sum(c * exp(-0.5 * pow((g - centre) / h, 2))) / (n * h * sqrt(2 * pi())) AS d
  FROM (
    SELECT k, n, h, j,
           CASE WHEN hi > lo THEN lo + (hi - lo) * j / {VIOLIN_POINTS - 1}
                ELSE lo - h + 2 * h * j / {VIOLIN_POINTS - 1} END AS g
    FROM _dh_spread, range({VIOLIN_POINTS}) AS steps(j)
  ) AS _dh_grid
  JOIN _dh_fine ON _dh_fine.k IS NOT DISTINCT FROM _dh_grid.k
  GROUP BY _dh_grid.k, n, h, j, g
)""",
            """_dh_outline AS (
  SELECT k, list(g ORDER BY j) AS density_at, list(d ORDER BY j) AS density
  FROM _dh_density
  GROUP BY k
)""",
        ]
        extra = ", density_at, density"
        joined = "\nJOIN _dh_outline ON _dh_outline.k IS NOT DISTINCT FROM _dh_boxes.k"
    named = f"_dh_boxes.k AS {_quoted(category)},\n       " if category else ""
    return f"""WITH {",\n".join(ctes)}
SELECT {named}n AS "count", lo AS min, q1, med AS median, q3, hi AS max, low, high,
       outliers, outlier_count{extra},
       boxes AS {CATEGORIES},
       (SELECT count(*) FROM _dh_values) - (SELECT count(*) FROM _dh_clean) AS {UNUSED}
FROM _dh_boxes
JOIN _dh_whiskers ON _dh_whiskers.k IS NOT DISTINCT FROM _dh_boxes.k{joined}
ORDER BY {order.replace("k ", "_dh_boxes.k ")}"""


def leaves(sql: str, *, levels: Sequence[str], value: str, n: int) -> str:
    """``sql`` as one row a leaf of the ``levels``, the ``n`` largest, with the
    rest summed into one "Other" leaf so that the whole stays the whole.

    A leaf at or below zero takes no area, so it is left out and counted."""
    names = [_quoted(level) for level in levels]
    cast = ", ".join(f"CAST({c} AS VARCHAR) AS {c}" for c in names)
    keys = ", ".join(names)
    total = _quoted(value)
    rest = ", ".join(
        [
            f"""(SELECT CASE WHEN coalesce(bool_or({names[0]} = 'Other'), false)
            THEN 'Other (rest)' ELSE 'Other' END FROM _dh_ranked) AS {names[0]}"""
        ]
        + [f"CAST(NULL AS VARCHAR) AS {c}" for c in names[1:]]
    )
    return f"""WITH _dh_rows AS (
{_body(sql)}
),
_dh_summed AS (
  SELECT {cast}, sum({total}) AS {total} FROM _dh_rows GROUP BY ALL
),
_dh_ranked AS (
  SELECT *, row_number() OVER (ORDER BY {total} DESC, {keys}) AS _dh_rank,
         count(*) OVER () AS {CATEGORIES}
  FROM _dh_summed
  WHERE {total} > 0
),
_dh_unusable AS (
  SELECT count(*) AS {UNUSED} FROM _dh_summed WHERE NOT coalesce({total} > 0, false)
)
SELECT * EXCLUDE (_dh_rank) FROM (
  SELECT * FROM _dh_ranked
  WHERE _dh_rank <= CASE WHEN {CATEGORIES} > {int(n)} THEN {int(n) - 1} ELSE {int(n)} END
  UNION ALL BY NAME
  SELECT {rest}, sum({total}) AS {total}, {int(n)} AS _dh_rank,
         max({CATEGORIES}) AS {CATEGORIES}
  FROM _dh_ranked
  WHERE {CATEGORIES} > {int(n)} AND _dh_rank >= {int(n)}
  HAVING count(*) > 0
), _dh_unusable
ORDER BY _dh_rank"""


def links(sql: str, *, levels: Sequence[str], value: str, n: int, layered: bool) -> str:
    """The flows of a sankey: from each of ``levels`` to the next, summed, the
    ``n`` largest.

    ``layered`` levels are stages, so a name in one is not the same node as that
    name in another, and each link says which stage it leaves. Otherwise the two
    levels are a source and a target, whose names are nodes wherever they stand."""
    total = _quoted(value)
    steps = []
    for depth in range(len(levels) - 1):
        source, target = (_quoted(levels[depth]), _quoted(levels[depth + 1]))
        at = f"{depth} AS depth, " if layered else ""
        steps.append(f"""  SELECT {at}coalesce(CAST({source} AS VARCHAR), '(none)') AS source,
         coalesce(CAST({target} AS VARCHAR), '(none)') AS target,
         sum({total}) AS {total}
  FROM _dh_rows
  GROUP BY ALL""")
    union = "\n  UNION ALL\n".join(steps)
    order = f"{total} DESC, {'depth, ' if layered else ''}source, target"
    return f"""WITH _dh_rows AS (
{_body(sql)}
),
_dh_links AS (
{union}
),
_dh_unusable AS (
  SELECT count(*) AS {UNUSED} FROM _dh_links WHERE NOT coalesce({total} > 0, false)
)
SELECT *, count(*) OVER () AS {CATEGORIES}
FROM _dh_links, _dh_unusable
WHERE {total} > 0
ORDER BY {order}
LIMIT {int(n)}"""
