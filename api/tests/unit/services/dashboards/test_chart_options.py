"""Colour, overlays, stacking, ordering and top N, from the file to what is drawn."""

import duckdb
import pytest
from pydantic import ValidationError

from api.schemas.query import ColumnSchemaOut, RowsPageOut
from api.services.dashboards import run as run_service
from api.services.dashboards import shape
from api.services.dashboards.chart_spec import chart_spec
from api.services.dashboards.spec import DashboardSpec

from .test_chart_spec import METRICS


def parsed(widget: dict, style: dict | None = None):
    """The widget and its dashboard's style, as a file would give them."""
    data = {"id": "w", "title": "W", **widget}
    spec = {"version": 1, "name": "d", "title": "D", "rows": [{"widgets": [data]}]}
    if style is not None:
        spec["style"] = style
    model = DashboardSpec.model_validate(spec)
    return model.rows[0].widgets[0], model.style


def refused(widget: dict) -> str:
    with pytest.raises(ValidationError) as caught:
        parsed(widget)
    return " ".join(e["msg"] for e in caught.value.errors())


def chart_of(widget: dict, style: dict | None = None, metrics=METRICS):
    model, dashboard = parsed(widget, style)
    return chart_spec(model, metrics, dashboard)


def sql(type_: str, x="region", y=("points",), series=None, **more) -> dict:
    columns = {"x": x, "y": list(y)}
    if series:
        columns["series"] = series
    return {"type": type_, "sql": "select 1", "columns": columns, **more}


def query(type_: str, **q) -> dict:
    return {"type": type_, "query": {"model": "orders", **q}}


def drawn(widget: dict, rows: list[list], names, style=None, types=None, authoring=False):
    model, dashboard = parsed(widget, style)
    page = RowsPageOut(
        rows=[dict(zip(names, row, strict=True)) for row in rows],
        columns=list(names),
        cursor=None,
        total=len(rows),
        column_schema=[
            ColumnSchemaOut(name=n, type=t)
            for n, t in zip(names, types or ["VARCHAR"] * len(names), strict=True)
        ],
    )
    chart = chart_spec(model, METRICS, dashboard)
    return run_service.drawn(model, chart, page, authoring=authoring)


# ── What a file may say ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("widget", "message"),
    [
        (sql("area", y_axis={"scale": "log"}), "An area fills down to zero"),
        (sql("line", y_axis={"scale": "log", "min": 0}), "A log axis has no zero"),
        (sql("combo", y=("a", "b"), y2_axis={"title": "R"}), "no measure is on it"),
        (sql("combo", measures={"nope": {"type": "line"}}), "does not measure"),
        (sql("combo", y_axis={"scale": "log"}), "takes no log"),
        (query("combo", metrics=["revenue"]), "a grain or exactly one dimension"),
        (
            query("combo", metrics=["revenue"], grain="day", dimensions=["region"]),
            "a grain and no dimensions",
        ),
        (sql("bar", other=True), "needs top"),
        (sql("bar", y=("a", "b"), series="s"), "only when it plots one y column"),
        (sql("bar", series_limit=3), "needs columns.series"),
        (
            query("bar", metrics=["revenue", "orders"], dimensions=["a", "b"]),
            "only when it plots one metric",
        ),
        (
            {**query("bar", metrics=["revenue"], dimensions=["a"], limit=5), "top": 3},
            "leave query.limit out",
        ),
        (sql("bar", colors={"a": "red"}), "String should match pattern"),
        (
            sql(
                "bar",
                color_rules=[
                    {"when": {"column": "c", "op": "between", "value": 1}, "color": "#000000"}
                ],
            ),
            "between takes two values",
        ),
        (sql("line", reference_lines=[{"value": 1, "stat": "avg"}]), "one of the two"),
        (sql("line", reference_lines=[{"stat": "avg", "axis": "x"}]), "goes on a y axis"),
        (sql("line", reference_lines=[{"value": "May"}]), "value is a number"),
        (sql("line", reference_lines=[{"stat": "avg", "of": "nope"}]), "does not measure"),
        (sql("bar", reference_lines=[{"value": 1, "axis": "y2"}]), "right axis of a combo"),
        (sql("line", trend={"type": "moving_average"}), "takes a window"),
        (sql("line", trend={"type": "linear", "window": 3}), "takes none"),
        (sql("bar", trend={"type": "linear"}), "Extra inputs are not permitted"),
        (sql("bar", height=100), "greater than or equal to 160"),
    ],
)
def test_what_a_chart_cannot_draw_is_refused(widget, message):
    assert message in refused(widget)


def test_a_colour_is_one_value_or_one_for_each_theme():
    model, _ = parsed(
        sql("bar", colors={"north": "#1d4ed8", 2024: {"light": "#9a3412", "dark": "#fdba74"}})
    )
    # A YAML key that reads as a number still names a series.
    assert list(model.colors) == ["north", "2024"]


# ── What the chart carries ────────────────────────────────────────────────────


def test_the_options_reach_the_chart():
    chart = chart_of(
        sql(
            "line",
            legend={"position": "right", "hidden": ["ROM"]},
            labels={"content": "percent"},
            tooltip={"mode": "item", "columns": ["code"]},
            reference_lines=[{"stat": "avg", "label": "Average"}],
            reference_bands=[{"start": 1, "end": 2}],
            annotations=[{"x": "2026-03-01", "label": "Launch"}],
            trend={"type": "moving_average", "window": 4},
            x_axis={"rotate": 45, "grid": True, "date_format": "%b %Y"},
            y_axis={"grid": False, "scale": "log"},
            curve="smooth",
            points=True,
            missing="connect",
            height=400,
            zoom=False,
        )
    )

    assert (chart.legend.position, chart.legend.hidden) == ("right", ["ROM"])
    assert (chart.labels.show, chart.labels.content) == (True, "percent")
    assert (chart.tooltip.mode, chart.tooltip.columns) == ("item", ["code"])
    assert chart.reference_lines[0].dash == "dashed"
    assert chart.reference_bands[0].end == 2
    assert chart.annotations[0].label == "Launch"
    assert chart.trend.window == 4
    assert (chart.x.rotate, chart.x.grid, chart.x.date_format) == (45, True, "%b %Y")
    assert (chart.y_axis.grid, chart.y_axis.scale) == (False, "log")
    assert (chart.curve, chart.show_points, chart.missing) == ("smooth", True, "connect")
    assert (chart.height, chart.zoom) == (400, False)


def test_a_widget_palette_replaces_the_dashboards_and_its_colors_stay_on_the_server():
    style = {"palette": ["#111111", "#222222"], "colors": {"north": "#333333"}}

    assert chart_of(sql("bar"), style).palette == ["#111111", "#222222"]
    assert chart_of(sql("bar", palette=["#444444"]), style).palette == ["#444444"]
    assert "defaults" not in chart_of(sql("bar"), style).model_dump()


def test_a_query_widgets_formats_replace_the_metrics():
    chart = chart_of(
        {
            **query("bar", metrics=["revenue"], dimensions=["country"]),
            "formats": {"revenue": {"label": "Sales", "decimals": 0}},
        }
    )
    measure = chart.y[0]

    # What the override leaves out still reads as the metric does.
    assert (measure.label, measure.format, measure.currency) == ("Sales", "currency", "EUR")
    assert (measure.decimals, measure.polarity) == (0, "up_good")


@pytest.mark.parametrize(
    ("widget", "stack", "percent"),
    [
        (query("area", metrics=["revenue"], grain="day", dimensions=["region"]), True, False),
        (query("area", metrics=["aov"], grain="day", dimensions=["region"]), False, False),
        (query("area", metrics=["revenue"], grain="day"), False, False),
        (query("bar", metrics=["revenue"], dimensions=["country", "channel"]), True, False),
        (query("bar", metrics=["aov"], dimensions=["country", "channel"]), False, False),
        (sql("bar", series="channel"), True, False),
        (sql("bar", y=("a", "b")), False, False),
        (sql("bar", series="channel", stack="none"), False, False),
        (sql("area", series="channel", stack="percent"), True, True),
    ],
)
def test_series_stack_where_they_add_up_unless_the_file_says(widget, stack, percent):
    chart = chart_of(widget)

    assert (chart.stack, chart.percent) == (stack, percent)


@pytest.mark.parametrize(
    ("more", "orientation"),
    [
        ({}, "horizontal"),
        ({"orientation": "vertical"}, "vertical"),
        ({"sort": "category_asc"}, "vertical"),
        ({"sort": "value_desc", "orientation": "auto"}, "horizontal"),
    ],
)
def test_bars_run_the_way_the_file_says(more, orientation):
    assert chart_of(sql("bar", **more)).orientation == orientation


def test_a_combo_draws_its_first_measure_as_bars_and_the_rest_as_lines():
    chart = chart_of(
        {
            **query("combo", metrics=["revenue", "orders", "aov"], grain="month"),
            "measures": {"aov": {"type": "area", "axis": "right", "dash": "dotted"}},
        }
    )

    assert [(m.mark, m.axis, m.dash) for m in chart.y] == [
        ("bar", "left", "solid"),
        ("line", "left", "solid"),
        ("area", "right", "dotted"),
    ]
    assert chart.x.kind == "time"


def test_a_facet_of_a_query_line_takes_its_dimension():
    chart = chart_of(
        {
            **query("line", metrics=["revenue"], grain="month", dimensions=["customers.region"]),
            "facet": {"by": "region"},
        }
    )

    assert chart.facet.field == "region"
    assert chart.series is None


# ── What a run draws ──────────────────────────────────────────────────────────

REGIONS = [["north", "web", 10], ["south", "web", 30], ["north", "shop", 5]]
NAMES = ("region", "channel", "points")


def test_a_named_colour_outranks_the_column_which_outranks_the_dashboard():
    widget = sql("line", x="channel", series="region", colors={"north": "#111111"})
    widget["columns"]["color"] = "hue"
    rows = [
        ["web", "north", 1, "#aaaaaa"],
        ["web", "south", 2, "#bbbbbb"],
        ["web", "east", 3, None],
    ]

    _, _, chart, _ = drawn(
        widget,
        rows,
        ("channel", "region", "points", "hue"),
        style={"colors": {"north": "#222222", "south": "#222222", "east": "#333333"}},
    )

    assert {k: v.color for k, v in chart.styles.items()} == {
        "north": "#111111",
        "south": "#bbbbbb",
        "east": "#333333",
    }


def test_series_without_a_colour_take_slots_of_the_palette_given():
    rows = [["x", key, i] for i, key in enumerate(["a", "b", "c"])]

    _, _, chart, notes = drawn(
        sql("bar", series="channel", palette=["#111111", "#222222"]), rows, NAMES
    )

    assert sorted(chart.colors.values()) == [0, 1]
    assert any("Colours go to the 2 largest of 3 series" in n for n in notes)


def test_measures_and_single_bars_take_their_named_colours():
    _, _, chart, _ = drawn(
        sql("bar", colors={"points": "#111111", "south": "#222222"}),
        [["north", 1], ["south", 2]],
        ("region", "points"),
    )

    assert chart.styles["points"].color == "#111111"
    assert {k: v.color for k, v in chart.points.items()} == {"south": "#222222"}


def test_colours_hard_to_see_are_pointed_out_while_authoring_on_their_own_theme():
    pair = {"light": "#eeeeee", "dark": "#dddddd"}

    *_, notes = drawn(
        sql("bar", colors={"points": pair}),
        [["north", 1]],
        ("region", "points"),
        authoring=True,
    )

    assert any("light theme" in n for n in notes)
    assert not any("dark theme" in n for n in notes)


@pytest.mark.parametrize(
    ("sort", "order"),
    [
        (None, ["north", "south"]),
        ("value_desc", ["south", "north"]),
        ("value_asc", ["north", "south"]),
        ("category_desc", ["south", "north"]),
    ],
)
def test_categories_come_in_the_order_asked(sort, order):
    widget = sql("bar", series="channel", **({"sort": sort} if sort else {}))

    _, data, _, _ = drawn(widget, REGIONS, NAMES)

    assert list(dict.fromkeys(row[0] for row in data)) == order


def test_a_split_bar_from_a_metric_ranks_categories_by_their_totals():
    widget = query("bar", metrics=["revenue"], dimensions=["region", "channel"])
    # The query orders single cells: north's largest comes before south's total.
    rows = [["north", "web", 20], ["south", "web", 15], ["south", "shop", 15]]

    _, data, _, _ = drawn(widget, rows, ("region", "channel", "revenue"))

    assert [row[0] for row in data] == ["south", "south", "north"]


def test_top_says_what_it_left_out_and_keeps_its_count_to_itself():
    rows = [["north", 9, 12], ["Other", 4, 12]]

    columns, data, _, notes = drawn(
        sql("bar", top=1, other=True, sort="category_desc"),
        rows,
        ("region", "points", shape.CATEGORIES),
    )

    assert [c["name"] for c in columns] == ["region", "points"]
    assert [row[0] for row in data] == ["north", "Other"]
    assert notes == ["Showing the 1 largest of 12 categories; the rest are summed into Other."]


def test_a_log_axis_says_what_it_cannot_show():
    *_, notes = drawn(
        sql("line", x="week", y_axis={"scale": "log"}),
        [["a", 0], ["b", -1], ["c", 3]],
        ("week", "points"),
    )

    assert "2 values are 0 or below, which a log axis does not show." in notes


# ── Top N, in DuckDB ──────────────────────────────────────────────────────────


def shaped(statement: str, **options):
    settings = {"category": "k", "measures": ["v"], "series": None, "n": 2, "other": True}
    out = shape.top_categories(statement, **{**settings, **options})
    rows = duckdb.connect().execute(out).fetchall()
    return rows


FOUR = "SELECT * FROM (VALUES ('a', 10), ('b', 5), ('c', 3), (NULL, 2)) t(k, v);"


def test_top_keeps_the_largest_and_sums_the_rest():
    assert shaped(FOUR) == [("a", 10, 4), ("b", 5, 4), ("Other", 5, 4)]
    assert shaped(FOUR, other=False) == [("a", 10, 4), ("b", 5, 4)]


def test_top_adds_no_other_when_nothing_is_left():
    assert shaped("SELECT 'a' AS k, 1 AS v -- one") == [("a", 1, 1)]


def test_top_sums_the_rest_of_each_series_and_keeps_a_category_called_other():
    statement = """WITH x AS (
      SELECT * FROM (VALUES ('a', 'x', 1), ('Other', 'x', 100), ('c', 'x', 3), ('c', 'y', 9))
      t(k, s, v)
    ) SELECT * FROM x"""

    assert shaped(statement, series="s") == [
        ("Other", "x", 100, 3),
        ("c", "x", 3, 3),
        ("c", "y", 9, 3),
        ("Other (rest)", "x", 1, 3),
    ]


def test_top_takes_column_names_that_need_quoting_and_numbered_categories():
    statement = 'SELECT * FROM (VALUES (2024, 7), (2025, 5), (2026, 1)) t("the ""year""", v)'

    rows = shaped(statement, category='the "year"', n=1)

    assert rows == [("2024", 7, 3), ("Other", 6, 3)]


def test_top_leaves_a_statements_placeholders_to_be_bound():
    out = shape.top_categories(
        "SELECT region AS k, 1 AS v FROM t WHERE region = $region;",
        category="k",
        measures=["v"],
        series=None,
        n=3,
        other=False,
    )

    assert "WHERE region = $region\n)" in out
