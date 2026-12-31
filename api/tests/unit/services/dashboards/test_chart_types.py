"""Pie, scatter, funnel, waterfall, gauge, radar and the KPI's extras, from the file
to what is drawn."""

from datetime import date

import pytest

from api.services.dashboards.resolve import resolve
from api.services.dashboards.spec import DashboardSpec

from .test_chart_options import chart_of, drawn, query, refused


def pie(**more) -> dict:
    return {"type": "pie", "sql": "select 1", "columns": {"label": "c", "value": "v"}, **more}


def scatter(columns=None, **more) -> dict:
    return {
        "type": "scatter",
        "sql": "select 1",
        "columns": columns or {"x": "a", "y": "b"},
        **more,
    }


def waterfall(**more) -> dict:
    return {"type": "waterfall", "sql": "select 1", "columns": {"x": "s", "y": "v"}, **more}


def gauge(**more) -> dict:
    return {"type": "gauge", "sql": "select 1", "columns": {"value": "v"}, **{"max": 100, **more}}


def radar(**more) -> dict:
    return {"type": "radar", "sql": "select 1", "columns": {"axis": "a", "y": ["v"]}, **more}


def funnel(**more) -> dict:
    return {"type": "funnel", "sql": "select 1", "columns": {"stage": "s", "value": "v"}, **more}


def kpi(**more) -> dict:
    return {"type": "kpi", "sql": "select 1", "columns": {"value": "v"}, **more}


# ── What a file may say ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("widget", "message"),
    [
        (pie(total=True), "needs donut: true"),
        (query("pie", metrics=["revenue"]), "one metric split by one dimension"),
        (query("pie", metrics=["revenue"], dimensions=["a"], limit=5), "leave query.limit out"),
        (pie(reference_lines=[{"value": 1}]), "Extra inputs are not permitted"),
        (query("scatter", metrics=["revenue"], dimensions=["a"]), "x, then y"),
        (query("scatter", metrics=["revenue", "orders"]), "a point per value"),
        (scatter(x_axis={"scale": "log", "min": 0}), "A log axis has no zero"),
        (scatter(x_axis={"min": 2, "max": 1}), "must be below"),
        (query("funnel", metrics=["revenue"]), "several metrics, or the values of one"),
        (query("funnel", metrics=["revenue"], grain="day"), "several metrics, or the values"),
        (waterfall(colors={"EMEA": "#000000"}), "increase, decrease and total"),
        (waterfall(zoom=True), "takes no zoom"),
        (
            {
                "type": "funnel",
                "sql": "select 1",
                "columns": {"stage": "s", "value": "v"},
                "legend": {"show": False},
            },
            "takes no legend",
        ),
        (
            {
                "type": "radar",
                "sql": "select 1",
                "columns": {"axis": "a", "y": ["v"]},
                "tooltip": {"columns": ["n"]},
            },
            "takes no columns",
        ),
        (query("waterfall", metrics=["revenue"]), "over a grain or one dimension"),
        ({k: v for k, v in gauge().items() if k != "max"}, "Field required"),
        (gauge(min=100), "must be below max"),
        (gauge(target=101), "between min and max"),
        (gauge(bands=[{"start": 5, "end": 5, "color": "#000000"}]), "is below its end"),
        (gauge(legend={"show": False}), "Extra inputs are not permitted"),
        (query("gauge", metrics=["revenue"], dimensions=["a"]) | {"max": 1}, "one number"),
        (query("radar", metrics=["revenue"]), "values of one dimension"),
        (query("radar", metrics=["revenue", "orders"], dimensions=["a", "b"]), "only one metric"),
        (radar(axis_max={"speed": 0}), "above 0"),
        (kpi(sparkline={"grain": "month"}), "takes no grain"),
        (kpi(sparkline={}), "reads columns"),
        ({**query("kpi", metrics=["revenue"]), "sparkline": {}}, "needs a grain"),
        (
            kpi(target=1) | {"columns": {"value": "v", "target": "t"}},
            "a number or a column, not both",
        ),
    ],
)
def test_a_file_that_cannot_be_drawn_is_refused(widget, message):
    if message == "only one metric":
        message = "only when it plots one metric"
    assert message in refused(widget)


# ── What the browser is told ──────────────────────────────────────────────────


def test_a_pie_keeps_eight_slices_and_sums_the_rest_where_the_metric_adds_up():
    chart = chart_of(query("pie", metrics=["revenue"], dimensions=["country"]))
    assert (chart.x.field, chart.top.n, chart.top.other) == ("country", 8, True)

    average = chart_of(query("pie", metrics=["aov"], dimensions=["country"]))
    assert average.top.other is False

    donut = chart_of(pie(donut=True, total=True, top=3, other=False, sort="category_asc"))
    assert (donut.donut, donut.total, donut.top.n, donut.top.other) == (True, True, 3, False)
    assert donut.sort == "category_asc"


def test_a_scatter_reads_two_measures_and_names_its_points():
    chart = chart_of(
        query("scatter", metrics=["revenue", "orders", "aov"], dimensions=["shop", "region"])
    )
    assert (chart.x.field, chart.x.kind, chart.x_measure.format) == (
        "revenue",
        "number",
        "currency",
    )
    assert [m.field for m in chart.y] == ["orders"]
    assert (chart.size.field, chart.label, chart.series.field) == ("aov", "shop", "region")

    pinned = chart_of(scatter(x_axis={"title": "A", "min": 1, "scale": "log"}))
    assert (pinned.x.title, pinned.x_axis.min, pinned.x_axis.scale) == ("A", 1, "log")


def test_a_funnel_takes_its_stages_from_metrics_or_from_a_dimension():
    stages = chart_of(query("funnel", metrics=["revenue", "refunds"]))
    assert stages.x is None
    assert [m.field for m in stages.y] == ["revenue", "refunds"]
    assert (stages.percent_of, stages.orientation) == ("first", "vertical")

    split = chart_of(
        {
            **query("funnel", metrics=["orders"], dimensions=["step"]),
            "percent_of": "previous",
            "orientation": "horizontal",
        }
    )
    assert (split.x.field, split.percent_of, split.orientation) == (
        "step",
        "previous",
        "horizontal",
    )


def test_a_gauge_and_a_kpi_carry_their_scale_and_target():
    chart = chart_of(
        gauge(min=10, target=50, bands=[{"start": 10, "end": 40, "color": "#dc2626"}]),
        style={"colors": {"v": "#2563eb"}},
    )
    assert (chart.minimum, chart.maximum, chart.target) == (10, 100, 50)
    assert chart.bands[0].end == 40
    assert chart.color == "#2563eb"

    card = chart_of(
        {
            "type": "kpi",
            "sql": "select 1",
            "columns": {"value": "v", "sparkline": "h"},
            "target": 5,
        }
    )
    assert (card.target, card.sparkline) == (5, "line")


def test_a_radar_and_a_waterfall_carry_their_options():
    shape = chart_of(radar(max=10, axis_max={2024: 5}, fill=False))
    assert (shape.maximum, shape.axis_max, shape.fill) == (10, {"2024": 5}, False)

    steps = chart_of(waterfall(totals=[2024, "Close"], total=True, total_label="Sum"))
    assert (steps.totals, steps.total, steps.total_label) == (["2024", "Close"], True, "Sum")


# ── How the metric query is asked ─────────────────────────────────────────────


def _resolved(widget: dict):
    spec = DashboardSpec.model_validate(
        {
            "version": 1,
            "name": "d",
            "title": "D",
            "rows": [{"widgets": [{"id": "w", "title": "W", **widget}]}],
        }
    )
    resolved = resolve(spec, {}, today=date(2026, 3, 15), reachable=lambda *_: [])
    return resolved.widgets["w"]


@pytest.mark.parametrize(
    ("widget", "order", "limit"),
    [
        (query("pie", metrics=["revenue"], dimensions=["c"]), ("revenue", True), 1000),
        (query("scatter", metrics=["a", "b"], dimensions=["c"]), ("b", True), 5000),
        (query("funnel", metrics=["a"], dimensions=["c"]), ("a", True), 50),
        (query("waterfall", metrics=["a"], dimensions=["t.step"]), ("step", False), 50),
        (query("waterfall", metrics=["a"], grain="month"), ("month", True), 1000),
        (query("radar", metrics=["a"], dimensions=["t.axis"]), ("axis", False), 1000),
    ],
)
def test_each_type_asks_in_the_order_it_draws(widget, order, limit):
    asked = _resolved(widget).query
    assert [(o.field, o.descending) for o in asked.order_by] == [order]
    assert asked.limit == limit


def test_a_sparkline_is_the_same_question_by_period():
    widget = _resolved(
        {**query("kpi", metrics=["revenue"]), "sparkline": {"grain": "month", "type": "bar"}}
    )
    assert widget.query.grain is None
    assert (widget.spark.grain, widget.spark.metrics) == ("month", ("revenue",))
    assert [(o.field, o.descending) for o in widget.spark.order_by] == [("month", True)]


# ── What is made of the rows ──────────────────────────────────────────────────


def test_slices_take_colours_by_name_and_the_other_slice_takes_none():
    names = ["c", "v", "_dh_categories"]
    rows = [["DE", 9, 4], ["NL", 5, 4], ["Other", 3, 4]]
    _, _, chart, notes = drawn(pie(top=2, colors={"NL": "#000000"}), rows, names)

    assert sorted(chart.colors) == ["DE"]
    assert chart.points["NL"].color == "#000000"
    assert notes == ["Showing the 2 largest of 4 categories; the rest are summed into Other."]


def test_slices_past_the_palette_draw_grey_and_say_so():
    rows = [["a", 3], ["b", 2], ["c", 1]]
    _, _, chart, notes = drawn(pie(top=3, palette=["#000000", "#ffffff"]), rows, ["c", "v"])
    assert sorted(chart.colors) == ["a", "b"]
    assert notes == ["Colours go to the 2 largest of 3 slices; the rest are grey."]


@pytest.mark.parametrize(
    ("widget", "rows", "names", "note"),
    [
        (pie(), [["a", -1], ["a", 2]], ["c", "v"], "1 slice is below 0"),
        (pie(), [["a", 1], ["a", 2]], ["c", "v"], "c repeats"),
        (funnel(), [["a", -1], ["b", -2]], ["s", "v"], "2 stages are below 0"),
        (waterfall(), [["a", None], ["b", 1]], ["s", "v"], "1 step has no value"),
        (waterfall(totals=["z"]), [["a", 1]], ["s", "v"], "totals names z"),
        (gauge(), [[130]], ["v"], "130 is past the gauge's max of 100"),
        (gauge(min=10), [[1]], ["v"], "1 is past the gauge's min of 10"),
        (radar(), [["a", 1], ["b", 2]], ["a", "v"], "three axes or more"),
        (radar(), [["a", -1], ["b", 2], ["c", 3]], ["a", "v"], "draw at the centre"),
        (radar(), [[str(i), 1] for i in range(25)], ["a", "v"], "Showing 24 of 25 axes"),
    ],
)
def test_it_says_what_a_shape_cannot_show(widget, rows, names, note):
    *_, notes = drawn(widget, rows, names)
    assert any(note in n for n in notes), notes


def test_a_waterfall_keeps_its_rows_order_and_is_pinned_against_its_levels():
    rows = [["Open", 100], ["Sales", 40], ["Costs", -30]]
    _, data, chart, notes = drawn(
        waterfall(totals=["Open"], y_axis={"max": 120}, colors={"decrease": "#000000"}),
        rows,
        ["s", "v"],
    )
    assert [row[0] for row in data] == ["Open", "Sales", "Costs"]
    assert chart.styles["decrease"].color == "#000000"
    # The running level reaches 140 at Sales, past the pin.
    assert any("1 bar runs past the y axis's max of 120" in n for n in notes), notes


def test_a_scatter_reads_its_x_type_and_drops_pins_a_time_axis_cannot_take():
    names = ["a", "b"]
    _, data, chart, notes = drawn(
        scatter(x_axis={"min": 3}), [[3, 1], [2, 5]], names, types=["BIGINT", "DOUBLE"]
    )
    assert (chart.x.kind, [row[0] for row in data]) == ("number", [2, 3])
    assert notes == ["1 point falls outside the x axis and is cut off."]

    _, _, chart, notes = drawn(
        scatter(x_axis={"min": 1}), [["2026-01-01", 1]], names, types=["DATE", "DOUBLE"]
    )
    assert (chart.x.kind, chart.x_axis.min) == ("time", None)
    assert "so they are left out" in notes[0]


def test_a_scatter_says_which_points_a_log_x_hides_and_colours_its_series():
    _, _, chart, notes = drawn(
        scatter(
            columns={"x": "a", "y": "b", "series": "s", "size": "n", "label": "l"},
            x_axis={"scale": "log"},
        ),
        [[0, 1, "p", 3, "one"], [2, 5, "q", 4, "two"]],
        ["a", "b", "s", "n", "l"],
        types=["BIGINT", "BIGINT", "VARCHAR", "BIGINT", "VARCHAR"],
    )
    assert chart.series.keys == ["p", "q"]
    assert sorted(chart.colors) == ["p", "q"]
    assert "1 point is at 0 or below on x, which a log axis does not show." in notes


def test_a_scatter_column_reads_as_what_it_is_for():
    columns, *_ = drawn(
        scatter(
            columns={"x": "a", "y": "b", "size": "n", "label": "l"},
            formats={"a": {"format": "percent"}},
        ),
        [[0.5, 1, 3, "one"]],
        ["a", "b", "n", "l"],
        types=["DOUBLE", "BIGINT", "BIGINT", "VARCHAR"],
    )
    assert [(c["name"], c["role"], c.get("format")) for c in columns] == [
        ("a", "measure", "percent"),
        ("b", "measure", None),
        ("n", "measure", None),
        ("l", "dimension", None),
    ]
