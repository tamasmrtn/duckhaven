"""Resolving a dashboard for one view: windows, filters, bindings and scope."""

import itertools
from datetime import date

import pytest

from api.schemas.query import TypedParameter
from api.services.dashboards.resolve import (
    IGNORED,
    NOT_BOUND,
    OTHER_MODEL,
    OWN_DIMENSION,
    SQL_ONLY,
    UNREACHABLE,
    ParameterError,
    Skipped,
    resolve,
)
from api.services.dashboards.spec import DashboardSpec
from api.services.semantic.compile import DimensionFilter, OrderTerm
from api.services.semantic.timespec import TimeRange

TODAY = date(2026, 11, 13)


def everything(model, metric):
    return {"region", "country", "channel"}


def spec(*widgets, parameters=None):
    return DashboardSpec.model_validate(
        {
            "version": 1,
            "name": "d",
            "title": "D",
            "parameters": parameters
            if parameters is not None
            else {
                "period": {"type": "time_range", "default": "last_30_days"},
                "region": {"type": "dimension", "model": "orders", "dimension": "region"},
            },
            "rows": [{"widgets": [w]} for w in widgets],
        }
    )


def kpi(id="k", **query):
    return {
        "id": id,
        "type": "kpi",
        "title": "K",
        "query": {"model": "orders", "metrics": ["revenue"], **query},
    }


def run(dashboard, values=None, reachable=everything):
    return resolve(dashboard, values or {}, today=TODAY, reachable=reachable)


# ── Time ──────────────────────────────────────────────────────────────────────


def test_a_time_parameter_applies_where_a_widget_names_it_and_nowhere_else():
    resolved = run(spec(kpi("uses", time_range="$period"), kpi("fixed")))
    uses, fixed = resolved.widgets["uses"], resolved.widgets["fixed"]

    assert uses.window.text == "Last 30 days: 15 Oct – 13 Nov 2026"
    assert (uses.window.start, uses.window.end) == (date(2026, 10, 15), date(2026, 11, 14))
    assert uses.query.time_range == TimeRange(kind="trailing", grain="day", n=30)
    assert "period" in uses.applied
    assert fixed.window is None and fixed.query.time_range is None
    assert "period" not in fixed.applied


def test_the_viewer_can_choose_a_preset_a_window_or_all_time():
    dashboard = spec(kpi(time_range="$period"))
    month = run(dashboard, {"period": "last_month"}).widgets["k"]
    assert month.window.text == "Last month: 1 – 31 Oct 2026"

    window = {"kind": "absolute", "start": "2026-01-01", "end": "2026-04-01"}
    explicit = run(dashboard, {"period": window}).widgets["k"]
    assert explicit.window.text == "1 Jan – 31 Mar 2026"

    cleared = run(dashboard, {"period": None}).widgets["k"]
    assert cleared.window is None and cleared.query.time_range is None
    assert "period" not in cleared.applied


def test_a_widget_can_fix_its_own_window():
    window = {"kind": "last_complete", "grain": "month", "n": 6}
    resolved = run(spec(kpi(time_range=window))).widgets["k"]
    assert resolved.window.text == "Last 6 complete months: 1 May – 31 Oct 2026"


@pytest.mark.parametrize(
    ("window", "label"),
    [
        ({"kind": "to_date", "grain": "day"}, "Today: 13 Nov 2026"),
        ({"kind": "to_date", "grain": "quarter"}, "Quarter to date: 1 Oct – 13 Nov 2026"),
        ({"kind": "trailing", "grain": "week", "n": 1}, "This week: 9 – 13 Nov 2026"),
        ({"kind": "last_complete", "grain": "day", "n": 1}, "Yesterday: 12 Nov 2026"),
        ({"kind": "last_complete", "grain": "year", "n": 1}, "Last year: 1 Jan – 31 Dec 2025"),
        (
            {"kind": "trailing", "grain": "month", "n": 14},
            "Last 14 months: 1 Oct 2025 – 13 Nov 2026",
        ),
    ],
)
def test_windows_are_named_in_words_and_dates(window, label):
    assert run(spec(kpi(time_range=window))).widgets["k"].window.text == label


def test_a_kpi_comparison_resolves_its_earlier_window():
    resolved = run(
        spec(kpi(time_range="$period", compare="previous_year")), {"period": "month_to_date"}
    )
    widget = resolved.widgets["k"]
    assert widget.compare.text == "Same dates a year earlier: 1 – 13 Nov 2025"
    assert widget.query.compare == "previous_year"


def test_a_view_can_ask_every_kpi_for_another_comparison():
    bars = {
        "id": "b",
        "type": "bar",
        "title": "B",
        "query": {
            "model": "orders",
            "metrics": ["revenue"],
            "dimensions": ["country"],
            "time_range": "$period",
        },
    }
    dashboard = spec(kpi("a", time_range="$period", compare="previous_year"), kpi("n"), bars)
    resolved = resolve(
        dashboard,
        {"period": "month_to_date"},
        today=TODAY,
        reachable=everything,
        compare="previous_period",
    )
    widget = resolved.widgets["a"]
    assert widget.compare.text == "Previous period: 1 – 13 Oct 2026"
    assert widget.query.compare == "previous_period"
    # A kpi without a window has nothing to compare; a bar never compares.
    assert resolved.widgets["n"].compare is None
    assert resolved.widgets["b"].compare is None and resolved.widgets["b"].query.compare is None


def test_a_comparison_that_cannot_be_made_fails_that_widget_only():
    dashboard = spec(kpi("a", time_range="$period", compare="previous_year"), kpi("b"))
    resolved = run(dashboard, {"period": {"kind": "trailing", "grain": "month", "n": 24}})
    assert resolved.widgets["a"].query is None
    assert "longer than a year" in resolved.widgets["a"].error
    assert resolved.widgets["b"].error is None


def test_with_the_window_cleared_a_kpi_compares_nothing():
    widget = run(
        spec(kpi(time_range="$period", compare="previous_period")), {"period": None}
    ).widgets["k"]
    assert widget.compare is None and widget.query.compare is None and widget.error is None


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"when": "last_month"}, "no parameter 'when'"),
        ({"period": "last_31_days"}, "is not a window"),
        ({"period": {"kind": "trailing"}}, "is not a valid window"),
        (
            {"period": {"kind": "absolute", "start": "2026-02-01", "end": "2026-01-01"}},
            "on or before",
        ),
        ({"region": ["EU", "US"]}, "holds one value"),
    ],
)
def test_values_that_do_not_fit_their_parameter_are_refused(values, message):
    with pytest.raises(ParameterError) as caught:
        run(spec(kpi(time_range="$period")), values)
    assert message in str(caught.value)


# ── Dimension filters ─────────────────────────────────────────────────────────


def test_a_dimension_parameter_filters_matching_widgets_with_no_yaml():
    widget = run(spec(kpi()), {"region": "EU"}).widgets["k"]
    assert widget.query.filters == (DimensionFilter(dimension="region", op="eq", values=("EU",)),)
    assert widget.applied == ("region",)


REGIONS = {
    "region": {"type": "dimension", "model": "orders", "dimension": "region", "multiple": True}
}


def test_a_list_parameter_keeps_the_rows_matching_any_of_its_values():
    widget = run(spec(kpi(), parameters=REGIONS), {"region": ["US", "EU", "US"]}).widgets["k"]
    # Each value once, in one order, so equal choices share a statement.
    assert widget.query.filters == (
        DimensionFilter(dimension="region", op="in", values=("EU", "US")),
    )
    assert widget.applied == ("region",)


def test_a_list_parameter_takes_one_value_as_a_list_of_one_and_none_as_every_value():
    dashboard = spec(kpi(), parameters=REGIONS)
    one = run(dashboard, {"region": "EU"}).widgets["k"]
    assert one.query.filters == (DimensionFilter(dimension="region", op="in", values=("EU",)),)
    for every in ([], None):
        widget = run(dashboard, {"region": every}).widgets["k"]
        assert (widget.query.filters, widget.applied) == ((), ())


def test_a_list_parameter_binds_sql_as_a_list_of_text():
    widget = {
        "id": "s",
        "type": "table",
        "title": "S",
        "sql": "SELECT region FROM r WHERE $r IS NULL OR list_contains($r, region)",
        "params": {"r": "$region"},
    }
    dashboard = spec(widget, parameters=REGIONS)
    chosen = run(dashboard, {"region": [2, "EU"]}).widgets["s"]
    assert chosen.sql_params == {"r": TypedParameter(type="VARCHAR[]", value=["2", "EU"])}
    assert run(dashboard).widgets["s"].sql_params == {
        "r": TypedParameter(type="VARCHAR[]", value=None)
    }


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (["x"] * 101, "holds at most 100 values; this has 101"),
        (["EU", None], "not None"),
        (["EU", ["US"]], "not ['US']"),
        (["x" * 201], "at most 200 characters"),
    ],
)
def test_list_values_that_do_not_fit_are_refused(value, message):
    with pytest.raises(ParameterError) as caught:
        run(spec(kpi(), parameters=REGIONS), {"region": value})
    assert message in str(caught.value)


WEEKS = {
    "weeks": {"type": "range", "label": "Weeks", "min": 1, "max": 71},
    "smooth": {"type": "boolean"},
}
BY_WEEK = {
    "id": "s",
    "type": "table",
    "title": "S",
    "sql": "SELECT * FROM weeks WHERE week BETWEEN $lo AND $hi AND smooth = $smooth",
    "params": {"lo": "$weeks.min", "hi": "$weeks.max", "smooth": "$smooth"},
}


def ends(widget) -> tuple:
    return widget.sql_params["lo"], widget.sql_params["hi"]


def test_a_range_binds_its_inclusive_ends_and_a_switch_its_state():
    dashboard = spec(BY_WEEK, parameters=WEEKS)
    every = run(dashboard).widgets["s"]
    assert ends(every) == (
        TypedParameter(type="BIGINT", value=1),
        TypedParameter(type="BIGINT", value=71),
    )
    assert every.sql_params["smooth"] is False
    # The whole range and a switch left off filter nothing worth saying.
    assert every.applied == ()

    chosen = run(dashboard, {"weeks": [20, 40], "smooth": True}).widgets["s"]
    assert [p.value for p in ends(chosen)] == [20, 40]
    assert chosen.sql_params["smooth"] is True
    assert chosen.applied == ("weeks", "smooth")


def test_a_range_past_its_ends_is_clamped_and_says_so():
    resolved = run(spec(BY_WEEK, parameters=WEEKS), {"weeks": [0, 90]})
    assert resolved.parameters["weeks"].value == [1, 71]
    assert resolved.parameters["weeks"].note == (
        "Weeks runs from 1 to 71, so its low end 0 became 1 and its high end 90 became 71."
    )


def test_a_whole_number_range_moves_a_fractional_end_inward():
    widget = run(spec(BY_WEEK, parameters=WEEKS), {"weeks": [20.5, 40.5]}).widgets["s"]
    assert [p.value for p in ends(widget)] == [21, 40]


def test_a_fractional_range_binds_doubles():
    share = {
        "weeks": {"type": "range", "min": 0, "max": 1, "step": 0.05},
        "smooth": WEEKS["smooth"],
    }
    widget = run(spec(BY_WEEK, parameters=share), {"weeks": [0.25, 0.5]}).widgets["s"]
    assert ends(widget) == (
        TypedParameter(type="DOUBLE", value=0.25),
        TypedParameter(type="DOUBLE", value=0.5),
    )


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"weeks": [40, 20]}, "'weeks' runs low to high; [40, 20] runs backwards"),
        ({"weeks": "20-40"}, "'weeks' is a range: two numbers, [low, high]"),
        ({"weeks": [1, True]}, "is a range"),
        ({"smooth": "yes"}, "'smooth' is true or false, not 'yes'"),
    ],
)
def test_range_and_switch_values_that_do_not_fit_are_refused(values, message):
    with pytest.raises(ParameterError) as caught:
        run(spec(BY_WEEK, parameters=WEEKS), values)
    assert message in str(caught.value)


def test_a_widget_that_cannot_bind_a_range_says_so_only_once_it_is_set():
    other_sql = {**BY_WEEK, "id": "o", "params": {}}
    dashboard = spec(kpi(), other_sql, parameters=WEEKS)
    assert run(dashboard).widgets["k"].skipped == ()
    assert run(dashboard).widgets["o"].skipped == ()

    narrowed = run(dashboard, {"weeks": [20, 40], "smooth": True})
    assert narrowed.widgets["k"].skipped == (
        Skipped(parameter="weeks", reason=SQL_ONLY),
        Skipped(parameter="smooth", reason=SQL_ONLY),
    )
    assert narrowed.widgets["o"].skipped == (
        Skipped(parameter="weeks", reason=NOT_BOUND),
        Skipped(parameter="smooth", reason=NOT_BOUND),
    )


SEASONS = {
    "season": {
        "type": "select",
        "required": True,
        "options": {"sql": "SELECT key AS value FROM seasons"},
    },
    "stores": {
        "type": "select",
        "multiple": True,
        "options": {"sql": "SELECT store AS value FROM weeks"},
    },
}
BY_SEASON = {
    "id": "s",
    "type": "table",
    "title": "S",
    "sql": "SELECT * FROM weeks WHERE key = $r AND ($d IS NULL OR list_contains($d, store))",
    "params": {"r": "$season", "d": "$stores"},
}


def test_a_select_binds_its_value_and_a_list_select_a_list_of_text():
    resolved = run(
        spec(BY_SEASON, kpi(), parameters=SEASONS), {"season": 9158, "stores": [44, "1"]}
    )
    assert resolved.widgets["s"].sql_params == {
        "r": 9158,
        "d": TypedParameter(type="VARCHAR[]", value=["1", "44"]),
    }
    assert resolved.widgets["s"].applied == ("season", "stores")
    # A metric widget cannot use either, and says so.
    assert resolved.widgets["k"].skipped == (
        Skipped(parameter="season", reason=SQL_ONLY),
        Skipped(parameter="stores", reason=SQL_ONLY),
    )


def test_a_required_select_with_no_value_waits_for_its_first_option():
    resolved = run(spec(BY_SEASON, kpi(), parameters=SEASONS))
    assert resolved.parameters["season"].pending is True
    # It will hold a value when what binds it runs, so a metric says it cannot use it.
    assert resolved.parameters["season"].active is True
    assert resolved.widgets["k"].skipped == (Skipped(parameter="season", reason=SQL_ONLY),)
    assert resolved.parameters["stores"].pending is False
    assert (
        run(spec(BY_SEASON, parameters=SEASONS), {"season": 1}).parameters["season"].pending
        is False
    )


def test_a_single_select_refuses_a_list():
    with pytest.raises(ParameterError) as caught:
        run(spec(BY_SEASON, parameters=SEASONS), {"season": [1, 2]})
    assert "'season' holds one value." in str(caught.value)


def test_the_default_value_applies_until_the_viewer_changes_it():
    params = {
        "region": {"type": "dimension", "model": "orders", "dimension": "region", "default": "EU"}
    }
    dashboard = spec(kpi(), parameters=params)
    assert run(dashboard).widgets["k"].applied == ("region",)
    assert run(dashboard, {"region": None}).widgets["k"].applied == ()


def test_a_widgets_own_filters_are_kept_alongside_the_parameters():
    own = {"dimension": "channel", "op": "in", "values": ["web", "shop"]}
    widget = run(spec(kpi(filters=[own])), {"region": "EU"}).widgets["k"]
    assert widget.query.filters == (
        DimensionFilter(dimension="channel", op="in", values=("web", "shop")),
        DimensionFilter(dimension="region", op="eq", values=("EU",)),
    )


@pytest.mark.parametrize(
    ("set_", "ignored", "same_model", "own", "reachable"),
    list(itertools.product([True, False], repeat=5)),
)
def test_each_dimension_parameter_is_applied_or_skipped_for_exactly_one_reason(
    set_, ignored, same_model, own, reachable
):
    """The whole rule space: set or unset, ignored, model, own dimension, reach."""
    widget = {
        "id": "b",
        "type": "bar",
        "title": "B",
        "query": {
            "model": "orders" if same_model else "web",
            "metrics": ["revenue"],
            "dimensions": ["region" if own else "channel"],
        },
        "ignore": ["region"] if ignored else [],
    }
    reach = everything if reachable else (lambda model, metric: {"channel"})
    resolved = run(spec(widget), {"region": "EU" if set_ else None}, reachable=reach).widgets["b"]

    if not set_:
        expected = None
    elif ignored:
        expected = IGNORED
    elif not same_model:
        expected = OTHER_MODEL
    elif own:
        expected = OWN_DIMENSION
    elif not reachable:
        expected = UNREACHABLE
    else:
        expected = "applied"

    filtered = any(f.dimension == "region" for f in resolved.query.filters)
    assert filtered == (expected == "applied")
    assert ("region" in resolved.applied) == (expected == "applied")
    assert resolved.skipped == (
        (Skipped("region", expected),) if expected not in (None, "applied") else ()
    )


def test_a_parameter_applies_only_if_every_metric_can_reach_it():
    widget = kpi(metrics=["revenue"])
    widget["type"] = "table"
    widget["query"]["metrics"] = ["revenue", "visits"]
    reach = lambda model, metric: {"region"} if metric == "revenue" else set()  # noqa: E731
    resolved = run(spec(widget), {"region": "EU"}, reachable=reach).widgets["k"]
    assert resolved.skipped == (Skipped("region", UNREACHABLE),)


def test_resolution_is_deterministic():
    dashboard = spec(kpi(time_range="$period"), kpi("b"))
    assert run(dashboard, {"region": "EU"}) == run(dashboard, {"region": "EU"})


# ── Defaults by widget type ───────────────────────────────────────────────────


def test_a_bar_reads_its_top_fifty_largest_first_unless_told_otherwise():
    bar = {
        "id": "b",
        "type": "bar",
        "title": "B",
        "query": {"model": "orders", "metrics": ["revenue", "cost"], "dimensions": ["country"]},
    }
    query = run(spec(bar)).widgets["b"].query
    assert (query.limit, query.order_by) == (50, (OrderTerm(field="revenue", descending=True),))

    bar["query"] |= {"limit": 5, "order_by": [{"field": "country"}]}
    query = run(spec(bar)).widgets["b"].query
    assert (query.limit, query.order_by) == (5, (OrderTerm(field="country"),))


def test_a_table_reads_up_to_a_thousand_rows():
    table = {
        "id": "t",
        "type": "table",
        "title": "T",
        "query": {"model": "orders", "metrics": ["revenue"]},
    }
    assert run(spec(table)).widgets["t"].query.limit == 1000


def test_a_line_reads_up_to_five_thousand_rows_newest_first():
    """Without an order a limit keeps any rows at all. Newest first, a cut drops
    the oldest periods; the run draws them oldest first either way."""
    line = {
        "id": "l",
        "type": "line",
        "title": "L",
        "query": {"model": "orders", "metrics": ["revenue"], "grain": "week"},
    }
    query = run(spec(line)).widgets["l"].query
    assert (query.limit, query.order_by) == (5000, (OrderTerm(field="week", descending=True),))

    line["query"] |= {"limit": 52, "order_by": [{"field": "revenue"}]}
    query = run(spec(line)).widgets["l"].query
    assert (query.limit, query.order_by) == (52, (OrderTerm(field="revenue"),))


def test_a_line_reads_no_more_than_a_query_may_ask_for():
    from api.services.dashboards.spec import LINE_LIMIT
    from api.services.semantic.compile import MAX_LIMIT

    assert LINE_LIMIT <= MAX_LIMIT


def test_text_widgets_run_nothing():
    text = {"id": "note", "type": "text", "markdown": "Hello"}
    assert "note" not in run(spec(kpi(), text)).widgets


# ── SQL widgets ───────────────────────────────────────────────────────────────


def test_an_sql_widget_takes_exactly_what_its_params_binds():
    sql = {
        "id": "s",
        "type": "table",
        "title": "S",
        "sql": "select * from t where d >= $from and d < $to and ($r is null or r = $r)",
        "params": {"from": "$period.start", "to": "$period.end", "r": "$region"},
    }
    other = {**sql, "id": "unbound", "params": {}}
    resolved = run(spec(sql, other), {"region": "EU"})

    widget = resolved.widgets["s"]
    assert widget.sql == sql["sql"]
    assert widget.sql_params == {
        "from": TypedParameter(type="DATE", value="2026-10-15"),
        "to": TypedParameter(type="DATE", value="2026-11-14"),
        "r": "EU",
    }
    assert widget.applied == ("period", "region")
    assert widget.window.text == "Last 30 days: 15 Oct – 13 Nov 2026"

    assert resolved.widgets["unbound"].skipped == (
        Skipped("period", NOT_BOUND),
        Skipped("region", NOT_BOUND),
    )


def test_an_unset_parameter_binds_null_so_the_sql_can_skip_its_filter():
    sql = {
        "id": "s",
        "type": "table",
        "title": "S",
        "sql": "select 1",
        "params": {"from": "$period.start", "r": "$region"},
    }
    widget = run(spec(sql), {"period": None}).widgets["s"]
    assert widget.sql_params == {"from": TypedParameter(type="DATE", value=None), "r": None}
    assert widget.applied == ()
