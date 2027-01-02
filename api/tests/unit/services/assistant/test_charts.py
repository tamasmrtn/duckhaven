"""Widgets as the model reads them, the lint, and charts drawn in the chat."""

import pytest

from api.services.assistant.charts import (
    CHART_MAX_ROWS,
    ChartRefused,
    answer,
    chat_chart,
    lint,
    result_hash,
)


def _event(**overrides) -> dict:
    event = {
        "type": "widget",
        "id": "revenue",
        "state": "ok",
        "scope": {
            "window": {"start": "2026-10-15", "end": "2026-11-14", "text": "Last 30 days: …"},
            "compare_window": None,
            "applied": ["period"],
            "skipped": [{"parameter": "country", "reason": "own_dimension"}],
        },
        "rows": {
            "columns": [
                {"name": "country", "type": "VARCHAR", "role": "dimension"},
                {"name": "revenue", "type": "DECIMAL", "role": "measure", "format": "currency"},
            ],
            "data": [["NL", "10.5"], ["DE", "8"], ["FR", "2"]],
            "truncated": False,
            "query_id": "q-1",
        },
        "chart": {"type": "bar", "y": [{"field": "revenue", "format": "currency"}]},
        "cache": "hit",
        "sql": "SELECT …",
        "warnings": [],
        "definitions": [{"metric": "revenue", "expression": "sum(amount)"}],
    }
    event.update(overrides)
    return event


def _result(rows: list[dict], **overrides) -> dict:
    result = {
        "query_id": "q-7",
        "sql": "SELECT month, revenue FROM t",
        "row_count": len(rows),
        "columns": list(rows[0]) if rows else ["month", "revenue"],
        "column_schema": None,
        "rows": rows,
        "total": len(rows),
    }
    result.update(overrides)
    return result


# ── answer ────────────────────────────────────────────────────────────────────


def test_an_answer_carries_the_numbers_and_what_they_cover():
    out = answer(_event(), rows=2)

    assert out["window"] == "Last 30 days: …"
    assert out["filtered_by"] == ["period"]
    assert out["not_filtered_by"] == [{"parameter": "country", "reason": "own_dimension"}]
    assert out["rows"] == [["NL", "10.5"], ["DE", "8"]]
    assert out["row_count"] == 3 and out["truncated"] is True
    assert out["definitions"][0]["expression"] == "sum(amount)"
    assert out["from_cache"] is True and out["query_id"] == "q-1"
    # Nothing a page needs only to draw it.
    assert "chart" not in out


def test_a_widget_that_failed_says_why_and_nothing_else():
    out = answer(_event(state="no_access", error="You don't have access."), rows=10)
    assert out["error"] == "You don't have access."
    assert "rows" not in out


# ── lint ──────────────────────────────────────────────────────────────────────


def test_a_number_in_a_title_is_called_out():
    notes = lint({"type": "bar", "title": "Revenue: 2,603,612"}, None)
    assert any("title holds a number" in n for n in notes)
    assert lint({"type": "bar", "title": "Revenue by country"}, None) == []


@pytest.mark.parametrize(
    "title",
    [
        "Revenue by channel, October 2026",
        "Revenue, 1–31 October 2026",
        "Orders since Oct 3",
        "Revenue 2026",
        "Signups, 2026-10",
        "Revenue, Q3 2026",
        "Revenue 2025–2026",
    ],
)
def test_a_date_in_a_title_is_not_a_number(title):
    """A date names what is measured, and stays as the data changes."""
    assert lint({"type": "bar", "title": title}, None) == []


@pytest.mark.parametrize(
    "title", ["Revenue, October 2026: 178,504", "Top 3 markets", "Orders up 12% in May"]
)
def test_a_number_beside_a_date_is_still_called_out(title):
    assert any("title holds a number" in n for n in lint({"type": "bar", "title": title}, None))


@pytest.mark.parametrize(
    ("widget", "data", "says"),
    [
        ({"type": "kpi", "title": "Revenue"}, [["1"], ["2"]], "one number"),
        ({"type": "bar", "title": "Revenue"}, [[str(i), i] for i in range(13)], "13 bars"),
        ({"type": "table", "title": "Revenue"}, [], "No rows"),
    ],
)
def test_a_widget_that_reads_badly_is_called_out(widget, data, says):
    rows = {**_event()["rows"], "data": data}
    assert any(says in n for n in lint(widget, _event(rows=rows)))


def test_a_line_with_one_point_is_called_out():
    event = _event(
        rows={
            "columns": [{"name": "month"}, {"name": "revenue"}],
            "data": [["2026-11-01", 1]],
            "truncated": False,
            "query_id": "q",
        },
        chart={"type": "line", "x": {"field": "month"}, "y": [{"field": "revenue"}]},
    )
    assert any("one point" in n for n in lint({"type": "line", "title": "Revenue"}, event))


def test_measures_in_different_units_on_one_axis_are_called_out():
    chart = {
        "y": [{"field": "revenue", "format": "currency"}, {"field": "rate", "format": "percent"}]
    }
    assert any("own widget" in n for n in lint({"type": "bar", "title": "x"}, _event(chart=chart)))


def test_series_colours_that_are_hard_to_see_are_called_out():
    chart = {
        "y": [{"field": "seconds"}],
        "styles": {
            "BER": {"color": "#ffd700", "dash": None},
            "ROM": {"color": "#3671c6", "dash": "solid"},
            "MAD": {"color": "#3671c6", "dash": "dotted"},
        },
    }

    notes = lint({"type": "line", "title": "Wait times"}, _event(chart=chart))

    assert "On the light theme, BER (1.3:1) fall under the 3:1 a line needs to be seen." in notes
    # Two stores in one colour, one dotted, are told apart by their line.
    assert not [n for n in notes if "read as one line" in n]


# ── chat_chart ────────────────────────────────────────────────────────────────


def test_a_chart_is_drawn_from_the_querys_own_rows():
    rows = [{"month": "2026-09-01", "revenue": "4"}, {"month": "2026-10-01", "revenue": "6"}]
    widget = {
        "id": "trend",
        "type": "line",
        "title": "Revenue",
        "columns": {"x": "month", "y": ["revenue"]},
    }

    drawn, event = chat_chart(widget, _result(rows))

    # A whole dashboard widget, taking the query's SQL.
    assert drawn == {**widget, "sql": "SELECT month, revenue FROM t"}
    assert event["state"] == "ok"
    assert event["rows"]["data"] == [["2026-09-01", "4"], ["2026-10-01", "6"]]
    assert event["rows"]["query_id"] == "q-7"
    assert event["chart"]["x"]["field"] == "month"
    assert [c["role"] for c in event["rows"]["columns"]] == ["time", "measure"]
    assert result_hash(event) == result_hash(chat_chart(widget, _result(rows))[1])


@pytest.mark.parametrize(
    ("widget", "result", "says"),
    [
        (
            {
                "id": "a",
                "type": "bar",
                "title": "A",
                "sql": "SELECT 1",
                "columns": {"x": "m", "y": ["r"]},
            },
            _result([{"m": 1, "r": 2}]),
            "not a query or SQL",
        ),
        ({"id": "a", "type": "text", "title": "A"}, _result([{"m": 1}]), "A chart is one of"),
        (
            {"id": "a", "type": "line", "title": "A", "columns": {"x": "month", "y": ["r"]}},
            _result([{"month": 1, "r": 2}], total=CHART_MAX_ROWS + 1, row_count=CHART_MAX_ROWS + 1),
            "more than a chart draws",
        ),
        (
            {"id": "a", "type": "bar", "title": "A", "columns": {"x": "m", "y": ["r"]}},
            _result([{"m": i, "r": i} for i in range(51)]),
            "at most 50 bars",
        ),
        (
            {"id": "a", "type": "bar", "title": "A", "columns": {"x": "country", "y": ["r"]}},
            _result([{"m": 1, "r": 2}]),
            "no column 'country'",
        ),
        ({"id": "a", "type": "kpi", "title": "A"}, _result([{"r": 2}]), "names its number"),
    ],
)
def test_a_chart_that_should_not_be_drawn_is_refused(widget, result, says):
    with pytest.raises(ChartRefused, match=says):
        chat_chart(widget, result)


def test_a_split_bar_is_limited_by_its_categories_not_its_rows():
    rows = [{"m": m, "s": s, "r": 1} for m in range(40) for s in ("web", "shop")]
    widget = {
        "id": "a",
        "type": "bar",
        "title": "A",
        "columns": {"x": "m", "y": ["r"], "series": "s"},
    }

    _, event = chat_chart(widget, _result(rows))

    assert sorted(event["chart"]["series"]["keys"]) == ["shop", "web"]
    too_many = [{"m": m, "s": "web", "r": 1} for m in range(51)]
    with pytest.raises(ChartRefused, match="51 categories"):
        chat_chart(widget, _result(too_many))


def test_a_chat_chart_takes_no_top_since_nothing_cuts_its_rows():
    widget = {
        "id": "a",
        "type": "bar",
        "title": "A",
        "top": 3,
        "columns": {"x": "m", "y": ["r"]},
    }
    with pytest.raises(ChartRefused, match="ORDER BY and LIMIT"):
        chat_chart(widget, _result([{"m": "a", "r": 1}]))


def test_a_combo_on_two_axes_is_drawn_and_pointed_out():
    rows = [{"m": "2026-09-01", "r": 4, "n": 40}, {"m": "2026-10-01", "r": 6, "n": 50}]
    widget = {
        "id": "a",
        "type": "combo",
        "title": "A",
        "columns": {"x": "m", "y": ["r", "n"]},
        "formats": {"r": {"format": "currency", "currency": "EUR"}},
        "measures": {"n": {"axis": "right"}},
    }

    drawn, event = chat_chart(widget, _result(rows))

    assert [(m["mark"], m["axis"]) for m in event["chart"]["y"]] == [
        ("bar", "left"),
        ("line", "right"),
    ]
    notes = lint(drawn, event)
    assert any("two y axes" in n for n in notes)
    # Each axis reads in one unit, so nothing shares a scale it should not.
    assert not any("share one axis" in n for n in notes)


def test_a_result_the_agent_cut_short_is_refused():
    rows = [{"month": 1, "r": 2}]
    widget = {"id": "a", "type": "line", "title": "A", "columns": {"x": "month", "y": ["r"]}}
    with pytest.raises(ChartRefused, match="more than a chart draws"):
        chat_chart(widget, _result(rows, total=5))


@pytest.mark.parametrize(
    ("widget", "columns", "rows", "message"),
    [
        (
            {"type": "pie", "columns": {"label": "c", "value": "v"}},
            ["c", "v"],
            [{"c": str(i), "v": 1} for i in range(25)],
            "at most 24 slices",
        ),
        (
            {"type": "gauge", "max": 10, "columns": {"value": "v"}},
            ["v"],
            [{"v": 1}, {"v": 2}],
            "at most 1 number",
        ),
        (
            {"type": "radar", "columns": {"axis": "a", "y": ["v"]}},
            ["a", "v"],
            [{"a": str(i), "v": 1} for i in range(25)],
            "at most 24 axes",
        ),
        (
            {"type": "scatter", "columns": {"x": "a", "y": "b", "label": "gone"}},
            ["a", "b"],
            [{"a": 1, "b": 2}],
            "no column 'gone'",
        ),
    ],
)
def test_a_new_type_is_refused_where_it_could_not_draw_the_rows(widget, columns, rows, message):
    result = {"rows": rows, "columns": columns, "total": len(rows), "sql": "s", "query_id": "q"}
    with pytest.raises(ChartRefused, match=message):
        chat_chart({"id": "w", "title": "W", **widget}, result)


def test_a_chat_pie_draws_every_row_and_a_chat_kpi_reaches_for_its_target():
    rows = [{"c": str(i), "v": 10 - i} for i in range(10)]
    result = {"rows": rows, "columns": ["c", "v"], "total": 10, "sql": "s", "query_id": "q"}
    _, event = chat_chart(
        {"id": "w", "title": "W", "type": "pie", "columns": {"label": "c", "value": "v"}}, result
    )
    assert event["chart"]["top"] is None
    assert len(event["rows"]["data"]) == 10
    assert any("hard to tell apart" in n for n in lint({"type": "pie"}, event))

    result = {
        "rows": [{"v": 5, "h": [1, 5]}],
        "columns": ["v", "h"],
        "total": 1,
        "sql": "s",
        "query_id": "q",
    }
    _, event = chat_chart(
        {
            "id": "k",
            "title": "K",
            "type": "kpi",
            "target": 10,
            "columns": {"value": "v", "sparkline": "h"},
        },
        result,
    )
    assert event["target"] == {"value": 10.0, "share": 0.5, "applies": True}
    assert event["sparkline"]["y"] == [1.0, 5.0]
    assert answer(event, rows=5)["target"]["share"] == 0.5


@pytest.mark.parametrize(
    ("widget", "columns", "rows", "message"),
    [
        (
            {"type": "histogram", "columns": {"value": "v"}},
            ["v"],
            [{"v": 1}],
            "shaped from every row",
        ),
        (
            {"type": "sankey", "columns": {"levels": ["a", "b"], "value": "v"}},
            ["a", "b", "v"],
            [{"a": "x", "b": "y", "v": 1}],
            "columns source and target",
        ),
        (
            {"type": "sankey", "columns": {"source": "a", "target": "b", "value": "v"}},
            ["a", "b", "v"],
            [{"a": str(i), "b": "y", "v": 1} for i in range(501)],
            "at most 500 flows",
        ),
        (
            {"type": "treemap", "columns": {"levels": ["a", "gone"], "value": "v"}},
            ["a", "v"],
            [{"a": "x", "v": 1}],
            "no column 'gone'",
        ),
    ],
)
def test_a_shaped_type_is_refused_where_the_chat_cannot_draw_it(widget, columns, rows, message):
    result = {"rows": rows, "columns": columns, "total": len(rows), "sql": "s", "query_id": "q"}
    with pytest.raises(ChartRefused, match=message):
        chat_chart({"id": "w", "title": "W", **widget}, result)


def test_a_chat_treemap_and_sankey_draw_the_querys_rows():
    rows = [{"a": "x", "b": "y", "v": 3}, {"a": "y", "b": "x", "v": 1}]
    result = {"rows": rows, "columns": ["a", "b", "v"], "total": 2, "sql": "s", "query_id": "q"}

    _, treemap = chat_chart(
        {"id": "t", "title": "T", "type": "treemap", "columns": {"levels": ["a"], "value": "v"}},
        result,
    )
    _, sankey = chat_chart(
        {
            "id": "s",
            "title": "S",
            "type": "sankey",
            "columns": {"source": "a", "target": "b", "value": "v"},
        },
        result,
    )

    assert treemap["chart"]["levels"] == ["a"]
    assert list(treemap["chart"]["colors"]) == ["x", "y"]
    # The second flow would close a circle.
    assert [row[:2] for row in sankey["rows"]["data"]] == [["x", "y"]]
    assert "loops back" in sankey["warnings"][0]
