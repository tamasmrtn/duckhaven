"""The SQL that counts, summarises and links a widget's rows, run on DuckDB and
checked against values worked out by hand."""

from __future__ import annotations

import math
import statistics

import duckdb
import pytest

from api.services.dashboards import shape
from api.services.sql_denylist import check_sql


def run(sql: str) -> list[dict]:
    # A dashboard's statement passes the same gate as any other query.
    assert check_sql(sql) is not None
    result = duckdb.connect().execute(sql)
    names = [d[0] for d in result.description]
    return [dict(zip(names, row, strict=True)) for row in result.fetchall()]


def column(rows: list[dict], name: str) -> list:
    return [row[name] for row in rows]


VALUES = "SELECT * FROM (VALUES (1),(2),(2),(3),(3),(3),(4),(10),(NULL)) t(v);"


def test_a_histogram_takes_round_bins_and_counts_each_value_once():
    rows = run(shape.histogram(VALUES, value="v", bins=None, width=None))

    # Eight values from 1 to 10 take bins of 2 from 0, the last one holding 10.
    assert column(rows, "bin_start") == [0, 2, 4, 6, 8]
    assert column(rows, "bin_end") == [2, 4, 6, 8, 10]
    assert column(rows, "count") == [1, 5, 1, 0, 1]
    assert column(rows, "share") == [0.125, 0.625, 0.125, 0, 0.125]
    assert column(rows, "cumulative") == [1, 6, 7, 7, 8]
    assert column(rows, "cumulative_share")[-1] == 1
    assert column(rows, shape.UNUSED) == [1] * 5


@pytest.mark.parametrize(
    ("bins", "width", "starts", "counts"),
    [
        (3, None, [1, 4, 7], [6, 1, 1]),
        (None, 5, [0, 5], [7, 1]),
    ],
)
def test_a_histogram_takes_the_bins_or_width_asked_for(bins, width, starts, counts):
    rows = run(shape.histogram(VALUES, value="v", bins=bins, width=width))

    assert column(rows, "bin_start") == starts
    assert column(rows, "count") == counts


def test_a_histogram_of_fractions_has_no_stray_edges():
    rows = run(
        shape.histogram(
            "SELECT i / 100.0 AS v FROM range(100) t(i)", value="v", bins=None, width=None
        )
    )

    assert column(rows, "bin_start") == [0, 0.2, 0.4, 0.6, 0.8]
    assert column(rows, "count") == [20] * 5


def test_a_histogram_of_one_value_or_none():
    one = run(shape.histogram("SELECT 7 AS v FROM range(3)", value="v", bins=None, width=None))
    none = run(shape.histogram("SELECT NULL::INTEGER AS v", value="v", bins=None, width=None))

    assert [(r["bin_start"], r["bin_end"], r["count"]) for r in one] == [(7, 8, 3)]
    assert none == []


def test_a_bin_width_that_makes_too_many_bins_is_widened():
    rows = run(
        shape.histogram("SELECT i AS v FROM range(1000) t(i)", value="v", bins=None, width=1)
    )

    assert len(rows) <= 200
    assert all(column(rows, shape.WIDENED))
    assert sum(column(rows, "count")) == 1000


BOXES = (
    "SELECT * FROM (VALUES ('a',1),('a',2),('a',3),('a',4),('a',100),('b',5),('b',5),(NULL,1))"
    " t(c, v)"
)


def test_a_boxplot_gives_the_five_numbers_and_the_outliers():
    a, b, nameless = run(
        shape.boxplot(BOXES, value="v", category="c", outliers=True, violin=False, sort=None)
    )

    assert (a["c"], a["count"], a["q1"], a["median"], a["q3"]) == ("a", 5, 2, 3, 4)
    # The fence is 4 + 1.5 x 2 = 7: 100 is past it, and the whisker stops at 4.
    assert (a["low"], a["high"], a["max"], a["outliers"], a["outlier_count"]) == (
        1, 4, 100, [100], 1,
    )  # fmt: skip
    assert (b["median"], b["outliers"]) == (5, [])
    assert (nameless["c"], nameless["count"]) == (None, 1)
    assert a[shape.CATEGORIES] == 3


def test_without_outliers_the_whiskers_reach_every_value():
    rows = run(
        shape.boxplot(
            BOXES, value="v", category="c", outliers=False, violin=False, sort="value_desc"
        )
    )

    assert column(rows, "c") == ["b", "a", None]
    assert (rows[1]["high"], rows[1]["outliers"]) == (100, [])


def test_one_box_needs_no_category():
    (box,) = run(
        shape.boxplot(
            "SELECT i AS v FROM range(5) t(i)",
            value="v",
            category=None,
            outliers=True,
            violin=False,
            sort=None,
        )
    )

    assert (box["count"], box["q1"], box["median"], box["q3"]) == (5, 1, 2, 3)


def test_a_violin_outlines_each_boxs_spread():
    a, b, _ = run(
        shape.boxplot(BOXES, value="v", category="c", outliers=True, violin=True, sort=None)
    )

    # Silverman's bandwidth and a Gaussian kernel, worked out directly.
    values = [1, 2, 3, 4, 100]
    h = 0.9 * min(statistics.stdev(values), 2 / 1.34) * len(values) ** -0.2
    expected = [
        sum(math.exp(-0.5 * ((g - v) / h) ** 2) for v in values)
        / (len(values) * h * math.sqrt(2 * math.pi))
        for g in a["density_at"]
    ]
    assert (a["density_at"][0], a["density_at"][-1], len(a["density"])) == (1, 100, 64)
    assert a["density"] == pytest.approx(expected, rel=0.01)
    # A box of one value still has a shape about it.
    assert b["density_at"][0] < 5 < b["density_at"][-1]


PARTS = (
    "SELECT * FROM (VALUES ('e','x',10),('e','y',5),('a','x',3),('a','z',2),('a','w',1),"
    "('a','q',-1),('a','x',1)) t(r, c, v)"
)


def test_leaves_are_summed_and_the_unusable_counted():
    rows = run(shape.leaves(PARTS, levels=["r", "c"], value="v", n=10))

    assert [(r["r"], r["c"], r["v"]) for r in rows] == [
        ("e", "x", 10),
        ("e", "y", 5),
        ("a", "x", 4),
        ("a", "z", 2),
        ("a", "w", 1),
    ]
    assert rows[0][shape.UNUSED] == 1


def test_past_the_most_leaves_the_rest_are_one_other():
    rows = run(shape.leaves(PARTS, levels=["r", "c"], value="v", n=3))

    assert [(r["r"], r["c"], r["v"]) for r in rows] == [
        ("e", "x", 10),
        ("e", "y", 5),
        ("Other", None, 7),
    ]
    # The whole stays the whole.
    assert sum(column(rows, "v")) == 22


FLOWS = (
    "SELECT * FROM (VALUES ('ad','trial','paid',3),('ad','trial','lost',7),"
    "('seo','trial','paid',2),('seo','trial',NULL,0)) t(a, b, c, v)"
)


def test_links_add_up_between_each_stage_and_the_next():
    rows = run(shape.links(FLOWS, levels=["a", "b", "c"], value="v", n=10, layered=True))

    assert [(r["depth"], r["source"], r["target"], r["v"]) for r in rows] == [
        (0, "ad", "trial", 10),
        (1, "trial", "lost", 7),
        (1, "trial", "paid", 5),
        (0, "seo", "trial", 2),
    ]
    assert rows[0][shape.UNUSED] == 1


def test_links_of_a_source_and_target_keep_the_largest():
    (row,) = run(shape.links(FLOWS, levels=["a", "b"], value="v", n=1, layered=False))

    assert (row["source"], row["target"], row["v"], row[shape.CATEGORIES]) == ("ad", "trial", 10, 2)
    assert "depth" not in row


def test_a_cap_keeps_the_statements_order_and_counts_the_rows():
    rows = run(shape.capped("SELECT i FROM range(5) t(i) ORDER BY i DESC;", n=2))

    assert column(rows, "i") == [4, 3]
    assert column(rows, shape.CATEGORIES) == [5, 5]
