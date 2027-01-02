"""Histograms, boxplots, heatmaps, treemaps, sunbursts and sankeys: what a file may
say, what the chart is told, and what a run adds to the rows it shaped."""

import pytest

from .test_chart_options import chart_of, drawn, query, refused

SCALE = {"type": "diverging", "colors": ["#cc0000", "#eeeeee", "#0044cc"], "mid": 10}


def one(type_: str, *dimensions: str, **more) -> dict:
    return {**query(type_, metrics=["revenue"], dimensions=list(dimensions)), **more}


def table_sql(type_: str, columns: dict | None, **more) -> dict:
    widget = {"type": type_, "sql": "select 1", **more}
    if columns is not None:
        widget["columns"] = columns
    return widget


@pytest.mark.parametrize(
    ("widget", "message"),
    [
        (one("histogram"), "needs something to take a value each of"),
        (one("histogram", "customer", bins=4, bin_width=2), "one of the two"),
        (
            one("histogram", "customer", reference_lines=[{"stat": "avg"}]),
            "takes a value, not a stat",
        ),
        (table_sql("histogram", None), "names its column"),
        (one("boxplot"), "something to take a value each of"),
        (one("boxplot", "a", "b", "c"), "something to take a value each of"),
        (one("heatmap", "a"), "over two dimensions"),
        (one("heatmap", "a", layout="calendar"), "grain: day"),
        (
            table_sql("heatmap", {"x": "d", "y": "r", "value": "n"}, layout="calendar"),
            "with no y",
        ),
        (table_sql("heatmap", {"x": "d", "value": "n"}), "needs columns.y"),
        (one("treemap"), "1 to 3 dimensions"),
        (one("sunburst", "a", "b", "c", "d"), "1 to 3 dimensions"),
        (
            one("treemap", "a", color_scale={}, colors={"x": "#000000"}),
            "takes no colors or palette",
        ),
        (one("sankey", "a"), "2 to 4 dimensions"),
        (table_sql("sankey", {"source": "s", "value": "n"}), "source and target, or levels"),
        (
            table_sql("sankey", {"source": "s", "levels": ["a", "b"], "value": "n"}),
            "source and target, or levels",
        ),
        (one("heatmap", "a", "b", color_scale={"mid": 0}), "set type: diverging"),
        (one("heatmap", "a", "b", color_scale={"min": 5, "max": 5}), "must be below max"),
        (one("heatmap", "a", "b", color_scale={**SCALE, "max": 5}), "between min and max"),
        (
            one(
                "heatmap",
                "a",
                "b",
                color_scale={"type": "diverging", "colors": SCALE["colors"][:2]},
            ),
            "a low, a middle and a high",
        ),
        # Keys a type would ignore are refused.
        (one("boxplot", "a", legend={"show": False}), "Extra inputs"),
        (one("histogram", "a", palette=["#000000"]), "Extra inputs"),
        (one("sankey", "a", "b", zoom=True), "Extra inputs"),
        (one("boxplot", "a", labels={}), "writes no values on it"),
        (one("histogram", "a", labels={"position": "inside"}), "labels takes show, not position"),
        (one("sankey", "a", "b", labels={"content": "name"}), "labels takes show, not content"),
        (one("treemap", "a", tooltip={"columns": ["n"]}), "tooltip takes mode, not columns"),
        (one("heatmap", "a", "b", tooltip={"sort": "value"}), "takes mode and columns, not sort"),
        (one("boxplot", "a", "b", reference_lines=[{"axis": "x", "value": 1}]), "value axis, y"),
        (one("boxplot", "a", sort="value_desc"), "One box has no categories"),
        (one("boxplot", "a", x_axis={"title": "T"}), "One box has no categories"),
        (one("boxplot", "a", "b", x_axis={"grid": True}), "x_axis takes no grid"),
        (one("heatmap", "a", "b", x_axis={"grid": True}), "x_axis takes no grid"),
        (
            table_sql("boxplot", {"value": "v"}, colors={"a": "#000000"}),
            "One box has no categories",
        ),
    ],
)
def test_a_shaped_chart_refuses_what_it_cannot_draw(widget, message):
    assert message in refused(widget)


@pytest.mark.parametrize("type_", ["histogram", "boxplot", "treemap", "sankey"])
@pytest.mark.parametrize("key", [{"limit": 10}, {"order_by": [{"field": "revenue"}]}])
def test_a_shaped_chart_reads_every_group(type_, key):
    widget = one(type_, "a", "b")
    widget["query"].update(key)

    assert "takes no query." in refused(widget)


def test_a_histogram_draws_the_column_of_its_bins_the_file_asks_for():
    plain = chart_of(one("histogram", "customer"))
    shares = chart_of(one("histogram", "customer", percent=True, cumulative=True))

    assert (plain.x.field, plain.x_measure.field, plain.y[0].field) == (
        "bin_start",
        "revenue",
        "count",
    )
    assert (shares.y[0].field, shares.y[0].format) == ("cumulative_share", "percent")


@pytest.mark.parametrize(
    ("q", "category"),
    [
        ({"dimensions": ["customer"]}, None),
        ({"dimensions": ["country", "customer"]}, "country"),
        ({"grain": "day"}, None),
        ({"grain": "day", "dimensions": ["country"]}, "country"),
    ],
)
def test_a_boxplots_last_grouping_is_what_each_value_is_one_of(q, category):
    chart = chart_of(query("boxplot", metrics=["revenue"], **q))

    assert (chart.x.field if chart.x else None) == category


def test_a_heatmap_reads_across_and_down():
    grid = chart_of(one("heatmap", "region", "channel"))
    months = chart_of(query("heatmap", metrics=["revenue"], dimensions=["region"], grain="month"))

    assert (grid.x.field, grid.y_category, grid.layout) == ("region", "channel", "grid")
    assert (months.x.field, months.x.kind, months.y_category) == ("month", "time", "region")


@pytest.mark.parametrize("type_", ["treemap", "sunburst", "sankey"])
def test_parts_and_wholes_need_a_metric_that_adds_up(type_):
    from api.services.dashboards.chart_spec import unaddable

    from .test_chart_options import parsed
    from .test_chart_spec import METRICS

    widget, _ = parsed(query(type_, metrics=["aov"], dimensions=["a", "b"]))
    summed, _ = parsed(query(type_, metrics=["orders"], dimensions=["a", "b"]))

    assert "does not add up" in unaddable(widget, METRICS)
    assert unaddable(summed, METRICS) is None


def test_a_treemap_colours_its_outermost_parts_and_leaves_other_grey():
    widget = one("treemap", "region", "city", colors={"North": "#112233"})
    names = ["region", "city", "revenue", "_dh_categories", "_dh_unused"]
    rows = [["North", "a", 5, 2001, 2], ["South", "b", 3, 2001, 2], ["Other", None, 1, 2001, 2]]

    columns, data, chart, notes = drawn(widget, rows, names)

    assert [c["name"] for c in columns] == ["region", "city", "revenue"]
    assert chart.points["North"].color == "#112233"
    assert list(chart.colors) == ["South"]
    assert notes == [
        "Showing the 1,999 largest of 2,001 parts; the rest are summed into Other.",
        "2 parts are at or below 0, which takes no area.",
    ]


def test_a_sankey_drops_the_flow_that_would_loop_and_says_so():
    widget = table_sql("sankey", {"source": "source", "target": "target", "value": "n"})
    names = ["source", "target", "n", "_dh_unused", "_dh_categories"]
    rows = [["a", "b", 5, 0, 4], ["b", "c", 4, 0, 4], ["c", "a", 3, 0, 4], ["a", "a", 1, 0, 4]]

    _, data, chart, notes = drawn(widget, rows, names)

    assert [row[:2] for row in data] == [["a", "b"], ["b", "c"]]
    assert notes == ["2 flows loop back, which a sankey cannot draw."]
    assert chart.layered is False


def test_a_heatmap_says_when_two_rows_share_a_cell():
    widget = table_sql("heatmap", {"x": "x", "y": "y", "value": "n"})

    *_, notes = drawn(widget, [["a", "b", 1], ["a", "b", 2]], ["x", "y", "n"])

    assert notes == ["x and y repeat, so some cells are drawn over."]


@pytest.mark.parametrize("type_", ["table", "treemap"])
def test_a_query_widgets_formats_name_its_dimension_columns(type_):
    """A metric says how its column reads; only the file can say for a dimension."""
    widget = one(type_, "category", "product", formats={"category": {"label": "Family"}})

    columns, *_, notes = drawn(widget, [["Audio", "DAC", 5]], ["category", "product", "revenue"])

    labels = {c["name"]: c.get("label") for c in columns}
    assert (labels["category"], labels["product"]) == ("Family", None)
    assert notes == []


def test_a_query_widgets_formats_name_its_time_column():
    widget = {
        **query("table", metrics=["revenue"], grain="month"),
        "formats": {"month": {"label": "Billed"}},
    }

    columns, *_ = drawn(widget, [["2026-01-01", 5]], ["month", "revenue"], types=["DATE", "DOUBLE"])

    assert {c["name"]: c.get("label") for c in columns}["month"] == "Billed"


def test_shaped_columns_say_what_they_are_and_how_they_read():
    widget = table_sql(
        "boxplot",
        {"value": "spend"},
        formats={"spend": {"format": "currency", "currency": "EUR"}},
    )
    names = ["count", "median", "outliers", "density_at", "_dh_unused"]

    columns, _, _, notes = drawn(widget, [[3, 2.0, [], [1.0], 0]], names)

    # The summarised column is not in the result, and its format is still used.
    assert notes == []

    by_name = {c["name"]: c for c in columns}
    assert by_name["median"]["format"] == "currency"
    assert (by_name["count"]["format"], by_name["count"]["label"]) == ("number", "Count")
    assert by_name["density_at"]["hidden"] is True
    assert "_dh_unused" not in by_name
