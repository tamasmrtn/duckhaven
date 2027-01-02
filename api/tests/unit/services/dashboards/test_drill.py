"""Breaking a widget down further: the next level, the next finer grain."""

from datetime import date

import pytest

from api.services.dashboards import drill
from api.services.dashboards.drill import Crumb, DrillStep
from api.services.dashboards.resolve import OWN_DIMENSION, CrossFilter, resolve
from api.services.dashboards.spec import DashboardSpec
from api.services.semantic.compile import DimensionFilter, OrderTerm
from api.services.semantic.timespec import TimeRange

TODAY = date(2026, 11, 13)
GRAINS = ("day", "week", "month", "quarter", "year")


def spec(widget: dict) -> DashboardSpec:
    return DashboardSpec.model_validate(
        {
            "version": 1,
            "name": "d",
            "title": "D",
            "parameters": {
                "period": {"type": "time_range", "default": "last_12_months"},
                "country": {"type": "dimension", "model": "sales", "dimension": "country"},
            },
            "rows": [{"widgets": [widget]}],
        }
    )


def bar(**extra) -> dict:
    query = {"model": "sales", "metrics": ["revenue"], "dimensions": ["country"]}
    query.update(extra.pop("query", {}))
    return {"id": "w", "type": "bar", "title": "W", "query": query, **extra}


def line(grain: str = "year", **extra) -> dict:
    query = {"model": "sales", "metrics": ["revenue"], "grain": grain, "time_range": "$period"}
    return {"id": "w", "type": "line", "title": "W", "query": query, **extra}


def run(widget: dict, *steps: DrillStep, values=None, filters=(), grains=GRAINS):
    return resolve(
        spec(widget),
        values or {},
        today=TODAY,
        reachable=lambda model, metric: {"country", "city", "store", "channel"},
        filters=filters,
        drills={"w": steps},
        grains=lambda model, metrics: grains,
    ).widgets["w"]


def test_a_step_keeps_one_category_and_groups_by_the_next_level():
    widget = run(bar(drill_down=["city", "store"]), DrillStep("NL"), DrillStep("Utrecht"))

    assert widget.query.dimensions == ("store",)
    assert widget.query.filters == (
        DimensionFilter(dimension="country", op="eq", values=("NL",)),
        DimensionFilter(dimension="city", op="eq", values=("Utrecht",)),
    )
    assert widget.trail == (Crumb("country", "NL"), Crumb("city", "Utrecht"))
    assert widget.error is None


def test_a_missing_category_is_drilled_into_as_missing():
    widget = run(bar(drill_down=["city"]), DrillStep(None))

    assert widget.query.filters == (DimensionFilter(dimension="country", op="is_null"),)


def test_a_viewer_can_pick_what_to_break_down_by():
    widget = run(bar(drill_down=["city"]), DrillStep("NL", by="channel"), DrillStep("web"))

    # The file's own level comes next, as it has not been used.
    assert widget.query.dimensions == ("city",)
    assert [c.on for c in widget.trail] == ["country", "channel"]


def test_a_series_stays_and_the_order_follows_the_new_level():
    widget = bar(
        query={"dimensions": ["country", "channel"], "order_by": [{"field": "country"}]},
        drill_down=["city"],
    )

    resolved = run(widget, DrillStep("NL"))

    assert resolved.query.dimensions == ("city", "channel")
    assert resolved.query.order_by == (OrderTerm(field="city"),)


def test_the_axis_title_of_the_old_level_is_dropped():
    widget = run(bar(drill_down=["city"], x_axis={"title": "Country"}), DrillStep("NL")).drilled

    assert widget.x_axis.title is None


@pytest.mark.parametrize(
    "step, reason",
    [
        (DrillStep("NL"), "nothing below"),
        (DrillStep("NL", by="planet"), "cannot be broken down"),
        (DrillStep("NL", by="country"), "already breaks down"),
    ],
)
def test_a_step_that_cannot_be_taken_fails_only_its_widget(step, reason):
    widget = run(bar(), step)

    assert reason in widget.error
    assert widget.query is None and widget.trail == ()


def test_a_widget_over_time_drills_one_grain_finer_inside_the_period():
    widget = run(line("year"), DrillStep("2026-01-01"), DrillStep("2026-04-01"))

    assert widget.query.grain == "month"
    assert widget.query.time_range == TimeRange(
        kind="absolute", start=date(2026, 4, 1), end=date(2026, 7, 1)
    )
    assert widget.trail == (Crumb("year", "2026-01-01"), Crumb("quarter", "2026-04-01"))


def test_a_period_is_cut_to_the_window_the_widget_already_read():
    # The last 12 months start on 1 December 2025.
    widget = run(line("year"), DrillStep("2025-01-01"))

    assert widget.window.start >= date(2025, 11, 1)
    assert widget.window.end == date(2026, 1, 1)


def test_a_week_drills_into_its_days_and_a_grain_the_model_lacks_is_passed_over():
    assert run(line("week"), DrillStep("2026-10-05")).query.grain == "day"
    assert run(line("year"), DrillStep("2026-01-01"), grains=("day", "year")).query.grain == "day"


@pytest.mark.parametrize(
    "widget, value, reason",
    [
        (line("day"), "2026-11-02", "no grain finer"),
        (line("month"), "last spring", "is not a month"),
        (line("month"), "2019-01-01", "outside what this widget reads"),
    ],
)
def test_a_period_that_cannot_be_drilled_into_says_why(widget, value, reason):
    assert reason in run(widget, DrillStep(value)).error


def test_filters_on_the_level_drilled_to_leave_it_alone():
    chosen = CrossFilter(model="sales", dimension="city", values=("Utrecht",))

    widget = run(bar(drill_down=["city"]), DrillStep("NL"), filters=(chosen,))

    assert [(s.parameter, s.reason) for s in widget.skipped] == [("x.sales.city", OWN_DIMENSION)]


def test_a_filter_on_the_level_left_behind_applies():
    widget = run(bar(drill_down=["city"]), DrillStep("NL"), values={"country": "DE"})

    assert "country" in widget.applied


@pytest.mark.parametrize(
    "widget, axis",
    [
        (line(), drill.TIME),
        (bar(), drill.CATEGORY),
        ({"id": "w", "type": "kpi", "title": "W", "query": {"model": "s", "metrics": ["m"]}}, None),
        (
            {
                "id": "w",
                "type": "bar",
                "title": "W",
                "sql": "SELECT 1",
                "columns": {"x": "a", "y": ["b"]},
            },
            None,
        ),
    ],
)
def test_which_widgets_drill(widget, axis):
    assert drill.axis(spec(widget).rows[0].widgets[0]) == axis


@pytest.mark.parametrize(
    "widget, message",
    [
        (bar(drill_down=["country"]), "does not use yet"),
        (bar(drill_down=["city", "city"]), "does not use yet"),
        (bar(drill_down=["a", "b", "c", "d", "e", "f"]), "at most 5"),
        (bar(interactions={"click": "drill"}), "needs drill_down"),
        (
            {
                "id": "w",
                "type": "bar",
                "title": "W",
                "sql": "SELECT 1",
                "drill_down": ["a"],
                "columns": {"x": "a", "y": ["b"]},
            },
            "query widgets",
        ),
    ],
)
def test_a_file_that_cannot_drill_as_written_is_refused(widget, message):
    with pytest.raises(ValueError, match=message):
        spec(widget)


def test_click_drill_needs_no_levels_over_time():
    spec(line(interactions={"click": "drill"}))
