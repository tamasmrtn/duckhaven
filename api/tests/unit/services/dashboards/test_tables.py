"""What a file may say about a table's columns, totals and pages, and about a pivot."""

import pytest

from api.services.dashboards.loader import DashboardInvalid, load

from .test_chart_options import drawn, query, refused


def table(**more) -> dict:
    return {**query("table", metrics=["revenue"], dimensions=["region"]), **more}


def pivot(*dimensions: str, **more) -> dict:
    widget = query("pivot", metrics=["revenue"], dimensions=list(dimensions))
    return {**widget, **more}


def sql(type_: str, **more) -> dict:
    return {"type": type_, "sql": "select 1", **more}


COLUMNS = {"rows": ["r"], "across": ["c"], "values": {"n": "sum"}}


@pytest.mark.parametrize(
    ("widget", "message"),
    [
        (table(totals={"revenue": "sum"}), "write totals: true"),
        (sql("table", totals=True), "how each column adds up"),
        (sql("table", totals={"n": "median"}), "Input should be"),
        (table(column_options={"profit": {"bar": True}}), "profit is not a column"),
        (
            table(
                color_rules=[{"when": {"column": "x", "op": "gt", "value": 1}, "color": "#000000"}]
            ),
            "x is not a column",
        ),
        (sql("table", column_options={"a": {"sparkline": True, "bar": True}}), "draws a list"),
        (sql("table", column_options={"a": {"link": "javascript:alert(1)"}}), "A link is"),
        (sql("table", column_options={"a": {"link": "//evil.example"}}), "A link is"),
        (sql("table", column_options={"a": {"link": "https://{a}/x"}}), "A link is"),
        (sql("table", column_options={"a": {"link": "/x y"}}), "A link is"),
        (sql("table", page_size=5), "greater than or equal to 10"),
        (pivot("region", "channel"), "which columns run across"),
        (pivot("region", "channel", across=["month"]), "not a dimension or the grain"),
        (pivot("region", across=["region"]), "one to four down"),
        (pivot("region", "channel", across=["channel"], subtotals=True), "two row columns"),
        (
            {**pivot("region", "channel", across=["channel"]), "columns": COLUMNS},
            "columns is for SQL widgets",
        ),
        (sql("pivot"), "names its columns"),
        (sql("pivot", columns=COLUMNS, across=["c"]), "across is for query widgets"),
        (sql("pivot", columns={**COLUMNS, "across": ["r"]}), "once"),
        (sql("pivot", columns={**COLUMNS, "values": ["n"]}), "Input should be"),
        (
            sql(
                "pivot",
                columns=COLUMNS,
                color_rules=[{"when": {"column": "r", "op": "eq", "value": 1}, "color": "#000000"}],
            ),
            "tests a value column",
        ),
    ],
)
def test_a_file_is_told_what_a_table_or_pivot_cannot_take(widget, message):
    assert message in refused(widget)


def test_a_query_pivot_takes_no_limit_or_order():
    for extra in ({"limit": 10}, {"order_by": [{"field": "revenue"}]}):
        widget = pivot("region", "channel", across=["channel"])
        widget["query"].update(extra)

        assert "adds up every group" in refused(widget)


def test_a_name_the_sql_does_not_return_is_pointed_out():
    widget = sql("table", column_options={"nope": {"width": 80}})

    *_, notes = drawn(widget, [[1]], ["a"])

    assert notes == ["column_options or color_rules name nope, which the result does not have."]


def bar(**more) -> dict:
    return {**query("bar", metrics=["revenue"], dimensions=["region"]), **more}


@pytest.mark.parametrize(
    ("widget", "message"),
    [
        (bar(interactions={"click": "explode"}), "Input should be"),
        (bar(interactions={"set": {"store": "region"}}), "for SQL widgets"),
        (
            {**query("kpi", metrics=["revenue"]), "interactions": {"click": "none"}},
            "nothing to click",
        ),
    ],
)
def test_a_file_is_told_what_a_click_cannot_do(widget, message):
    assert message in refused(widget), refused(widget)


def test_a_column_a_click_names_but_the_sql_does_not_return_is_pointed_out():
    widget = sql("table", interactions={"set": {"store": "nope"}})

    *_, notes = drawn(widget, [[1]], ["a"])

    assert notes == ["interactions.set names nope, which the result does not have."]


def test_a_click_sets_only_a_dimension_or_a_select_that_is_declared():
    source = """
version: 1
name: d
title: D
parameters:
  flag: {type: boolean}
rows:
  - widgets:
      - id: w
        type: table
        title: W
        sql: SELECT 1 AS a;
        interactions:
          set: {flag: a, nope: a}
"""

    with pytest.raises(DashboardInvalid) as caught:
        load(source)

    said = [(d.path, d.message) for d in caught.value.diagnostics]
    assert [path for path, _ in said] == [
        "rows[0].widgets[0].interactions.set.flag",
        "rows[0].widgets[0].interactions.set.nope",
    ]
    assert "needs a dimension or select parameter" in said[0][1]
