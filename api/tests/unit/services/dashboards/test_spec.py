"""The dashboard format's shape and reference rules, on parsed documents."""

import copy

import pytest
from pydantic import ValidationError

from api.services.dashboards.spec import (
    MAX_FILE_WIDGETS,
    MAX_WIDGETS,
    WIDGET_WARNING,
    DashboardSpec,
    check,
    markdown_problem,
    text_parameters,
)

BASE = {
    "version": 1,
    "name": "sales-overview",
    "title": "Sales",
    "parameters": {
        "period": {"type": "time_range", "default": "last_30_days"},
        "region": {"type": "dimension", "model": "orders", "dimension": "region"},
    },
    "rows": [
        {
            "widgets": [
                {
                    "id": "revenue",
                    "type": "kpi",
                    "title": "Revenue",
                    "query": {
                        "model": "orders",
                        "metrics": ["revenue"],
                        "time_range": "$period",
                        "compare": "previous_period",
                    },
                }
            ]
        }
    ],
}


def doc(widget=None, **top):
    out = copy.deepcopy(BASE)
    if widget is not None:
        out["rows"] = [{"widgets": [widget]}]
    out.update(top)
    return out


def errors(data) -> list[str]:
    with pytest.raises(ValidationError) as caught:
        DashboardSpec.model_validate(data)
    return [e["msg"] for e in caught.value.errors()]


def kpi(**query):
    return {
        "id": "w",
        "type": "kpi",
        "title": "W",
        "query": {"model": "orders", "metrics": ["revenue"], **query},
    }


def test_the_example_is_valid_and_clean():
    spec = DashboardSpec.model_validate(BASE)
    assert check(spec) == []


@pytest.mark.parametrize(
    ("where", "value"),
    [
        ("top", {"colour": "red"}),
        ("widget", {"colour": "red"}),
        ("query", {"metric": ["revenue"]}),
        ("time_range", {"grains": "day"}),
        ("filter", {"value": "x"}),
    ],
)
def test_an_unknown_key_anywhere_is_refused_not_ignored(where, value):
    data = copy.deepcopy(BASE)
    widget = data["rows"][0]["widgets"][0]
    target = {
        "top": data,
        "widget": widget,
        "query": widget["query"],
    }.get(where)
    if where == "time_range":
        widget["query"]["time_range"] = {"kind": "trailing", "grain": "day", "n": 7, **value}
    elif where == "filter":
        widget["query"]["filters"] = [
            {"dimension": "region", "op": "eq", "values": ["EU"], **value}
        ]
    else:
        target.update(value)
    assert any("Extra inputs" in m for m in errors(data))


@pytest.mark.parametrize(
    ("field", "value"),
    [("width", "6"), ("width", 6.0), ("width", True), ("title", 5)],
)
def test_types_are_strict(field, value):
    assert errors(doc({**kpi(), field: value}))


def test_dates_are_read_from_text_so_json_bodies_work():
    window = {"kind": "absolute", "start": "2026-01-01", "end": "2026-02-01"}
    DashboardSpec.model_validate(doc(kpi(time_range=window)))


def test_an_absolute_window_must_end_after_it_starts():
    window = {"kind": "absolute", "start": "2026-02-01", "end": "2026-02-01"}
    assert any("on or before it starts" in m for m in errors(doc(kpi(time_range=window))))


@pytest.mark.parametrize(
    ("widget", "message"),
    [
        (kpi(metrics=["a", "b"]), "one metric"),
        (kpi(dimensions=["region"]), "no dimensions"),
        (kpi(grain="month"), "no grain"),
        (kpi(compare="previous_year"), "compare needs a time_range"),
        (
            {"id": "w", "type": "line", "title": "W", "query": {"model": "o", "metrics": ["a"]}},
            "needs a grain",
        ),
        (
            {
                "id": "w",
                "type": "line",
                "title": "W",
                "query": {"model": "o", "metrics": ["a", "b"], "grain": "day", "dimensions": ["r"]},
            },
            "only when it plots one metric",
        ),
        (
            {
                "id": "w",
                "type": "line",
                "title": "W",
                "query": {
                    "model": "o",
                    "metrics": ["a"],
                    "grain": "day",
                    "time_range": "$period",
                    "compare": "previous_period",
                },
            },
            "kpi widgets only",
        ),
        (
            {
                "id": "w",
                "type": "bar",
                "title": "W",
                "query": {"model": "o", "metrics": ["a"], "dimensions": ["r"], "grain": "day"},
            },
            "takes no grain",
        ),
        (
            {"id": "w", "type": "bar", "title": "W", "query": {"model": "o", "metrics": ["a"]}},
            "split by a second at most",
        ),
        (
            {
                "id": "w",
                "type": "bar",
                "title": "W",
                "query": {"model": "o", "metrics": ["a"], "dimensions": ["r"], "limit": 51},
            },
            "at most 50 bars",
        ),
        (
            {
                "id": "w",
                "type": "table",
                "title": "W",
                "query": {"model": "o", "metrics": ["a"], "limit": 1001},
            },
            "at most 1000 rows",
        ),
    ],
)
def test_each_widget_type_takes_only_the_query_shapes_it_can_draw(widget, message):
    assert any(message in m for m in errors(doc(widget)))


def test_a_widget_reads_from_exactly_one_source():
    both = {**kpi(), "sql": "select 1 as n", "columns": {"value": "n"}}
    neither = {"id": "w", "type": "kpi", "title": "W"}
    for widget in (both, neither):
        assert any("exactly one of query" in m for m in errors(doc(widget)))


@pytest.mark.parametrize(
    ("widget", "message"),
    [
        ({**kpi(), "columns": {"value": "n"}}, "columns is for SQL widgets"),
        ({**kpi(), "params": {"s": "$period.start"}}, "params binds SQL placeholders"),
        (
            {"id": "w", "type": "table", "title": "W", "sql": "select 1", "ignore": ["region"]},
            "ignore is for query widgets",
        ),
        ({"id": "w", "type": "kpi", "title": "W", "sql": "select 1"}, "names its number"),
        ({"id": "w", "type": "line", "title": "W", "sql": "select 1"}, "names its columns"),
        ({"id": "w", "type": "bar", "title": "W", "sql": "select 1"}, "names its columns"),
        (
            {
                "id": "w",
                "type": "line",
                "title": "W",
                "sql": "select 1",
                "columns": {"x": "d", "y": ["a", "b"], "series": "r"},
            },
            "only when it plots one y column",
        ),
    ],
)
def test_sql_and_query_widgets_keep_to_their_own_keys(widget, message):
    assert any(message in m for m in errors(doc(widget)))


def _stores(**changes):
    return {
        "id": "w",
        "type": "line",
        "title": "W",
        "sql": "select 1",
        "columns": {"x": "week", "y": ["seconds"], "series": "store"},
        **changes,
    }


def test_an_sql_line_splits_into_panels_of_up_to_six_a_row():
    assert DashboardSpec.model_validate(doc(_stores(facet={"by": "region", "per_row": 6})))
    assert any(
        "less than or equal to 6" in m
        for m in errors(doc(_stores(facet={"by": "t", "per_row": 7})))
    )
    assert any(
        "greater than or equal to 1" in m
        for m in errors(doc(_stores(facet={"by": "t", "per_row": 0})))
    )
    query_line = {
        "id": "w",
        "type": "line",
        "title": "W",
        "facet": {"by": "region"},
        "query": {"model": "o", "metrics": ["a"], "grain": "day"},
    }
    assert any(
        "a query widget facets by one of its dimensions" in m for m in errors(doc(query_line))
    )
    query_line["query"]["dimensions"] = ["customers.region", "channel"]
    assert DashboardSpec.model_validate(doc(query_line))


def test_a_line_draws_up_to_twenty_four_series():
    assert DashboardSpec.model_validate(doc(_stores(series_limit=24)))
    assert any("less than or equal to 24" in m for m in errors(doc(_stores(series_limit=25))))
    assert any("greater than or equal to 1" in m for m in errors(doc(_stores(series_limit=0))))


@pytest.mark.parametrize(
    ("widget", "message"),
    [
        (
            _stores(series_limit=12, columns={"x": "week", "y": ["seconds"]}),
            "so the line needs columns.series",
        ),
        (
            {
                "id": "w",
                "type": "line",
                "title": "W",
                "series_limit": 12,
                "query": {"model": "o", "metrics": ["a"], "grain": "day"},
            },
            "so the line needs a dimension",
        ),
    ],
)
def test_a_series_limit_needs_series_to_limit(widget, message):
    assert any(message in m for m in errors(doc(widget)))


WAIT_TIME = {"label": "Wait time", "format": "duration", "style": "clock", "decimals": 3}


def test_an_sql_widget_says_how_its_columns_read():
    spec = DashboardSpec.model_validate(doc(_stores(formats={"seconds": WAIT_TIME})))
    fmt = spec.rows[0].widgets[0].formats["seconds"]
    assert (fmt.label, fmt.format, fmt.style, fmt.decimals) == ("Wait time", "duration", "clock", 3)


@pytest.mark.parametrize(
    ("fmt", "message"),
    [
        (
            {"style": "clock"},
            "style says how a duration reads, so the column needs format: duration",
        ),
        ({"format": "duration", "decimals": 3}, "add style: clock, or leave decimals out"),
        ({"format": "bytes", "decimals": 1}, "Bytes pick their own unit and decimals"),
        ({"format": "number", "decimals": 7}, "less than or equal to 6"),
        ({"format": "currency"}, "A currency column needs a currency"),
        ({"format": "percent", "unit": "pts"}, "a percent column shows its own"),
        ({"format": "money"}, "Input should be 'number'"),
        ({"label": "x" * 61}, "at most 60 characters"),
        ({"colour": "red"}, "Extra inputs are not permitted"),
    ],
)
def test_column_formats_are_checked(fmt, message):
    assert any(message in m for m in errors(doc(_stores(formats={"seconds": fmt}))))


def test_a_query_widget_may_read_a_metric_its_own_way():
    widget = {**kpi(), "formats": {"revenue": {"decimals": 1}}}
    assert DashboardSpec.model_validate(doc(widget))


def _bar(**changes):
    return {
        "id": "w",
        "type": "bar",
        "title": "W",
        "sql": "select 1",
        "columns": {"x": "region", "y": ["points"]},
        **changes,
    }


def test_a_line_titles_its_axes_and_pins_its_y_range():
    widget = _stores(
        x_axis={"title": "Week", "tick_interval": 5},
        y_axis={"title": "Wait time", "min": 75, "max": 110, "tick_interval": 5},
    )
    line = DashboardSpec.model_validate(doc(widget)).rows[0].widgets[0]
    assert (line.x_axis.title, line.y_axis.min, line.y_axis.max) == ("Week", 75, 110)


@pytest.mark.parametrize(
    ("widget", "message"),
    [
        (_stores(y_axis={"min": 100, "max": 80}), "y_axis min (100) must be below its max (80)"),
        (_stores(y_axis={"min": 80, "max": 80}), "must be below its max"),
        (_stores(x_axis={"tick_interval": 0}), "greater than 0"),
        (_stores(x_axis={"title": ""}), "at least 1 character"),
        (_bar(y_axis={"min": 0, "max": 100}), "A bar starts at zero"),
        (_bar(y_axis={"max": 0}), "greater than 0"),
        (_bar(x_axis={"tick_interval": 5}), "Extra inputs are not permitted"),
        (
            {
                "id": "w",
                "type": "line",
                "title": "W",
                "x_axis": {"tick_interval": 5},
                "query": {"model": "o", "metrics": ["a"], "grain": "day"},
            },
            "a query line's x is time",
        ),
    ],
)
def test_axes_are_checked(widget, message):
    assert any(message in m for m in errors(doc(widget)))


PROMO = {"when": "on_promotion", "size": "discount", "tooltip": ["discount"]}
END = {"at": "last", "label": "code"}


def test_a_line_marks_points_and_labels_its_ends():
    spec = DashboardSpec.model_validate(doc(_stores(markers=[PROMO, END])))
    [promo, end] = spec.rows[0].widgets[0].markers
    assert (promo.when, promo.size, end.label) == ("on_promotion", "discount", "code")


@pytest.mark.parametrize(
    ("widget", "message"),
    [
        (_stores(markers=[PROMO] * 5), "at most 4 items"),
        (_stores(markers=[END, END]), "one at: last label"),
        (
            _stores(markers=[END], columns={"x": "week", "y": ["seconds"]}),
            "at: last labels each series, so the line needs a series column",
        ),
        (
            {
                "id": "w",
                "type": "line",
                "title": "W",
                "markers": [PROMO],
                "query": {"model": "o", "metrics": ["a"], "grain": "day"},
            },
            "markers name result columns, so they are for SQL lines",
        ),
        (_stores(markers=[{**PROMO, "colour": "red"}]), "Extra inputs are not permitted"),
        (_stores(markers=[{"at": "first", "label": "code"}]), "'last'"),
    ],
)
def test_markers_are_checked(widget, message):
    assert any(message in m for m in errors(doc(widget)))


@pytest.mark.parametrize(("key", "message"), [("color", "colour"), ("dash", "line style")])
def test_a_style_column_needs_series_to_style(key, message):
    widget = _stores(columns={"x": "week", "y": ["seconds"], key: "c"})
    assert any(
        f"{key} names each series' {message}, so the line needs a series column" in m
        for m in errors(doc(widget))
    )


def test_a_row_fits_twelve_columns_counting_one_for_each_unsized_widget():
    def row(*widths):
        return [
            {**kpi(), "id": f"w{i}", **({"width": w} if w else {})} for i, w in enumerate(widths)
        ]

    DashboardSpec.model_validate({**BASE, "rows": [{"widgets": row(6, 6)}]})
    DashboardSpec.model_validate({**BASE, "rows": [{"widgets": row(10, None, None)}]})
    assert any(
        "add up to 12 of 12" in m for m in errors({**BASE, "rows": [{"widgets": row(6, 6, None)}]})
    )
    assert errors({**BASE, "rows": [{"widgets": row(*[None] * 9)}]})  # nine widgets in one row


def test_a_dimension_parameter_can_hold_several_values():
    region = {**BASE["parameters"]["region"], "multiple": True, "default": ["EU", "US"]}
    dashboard = DashboardSpec.model_validate(
        doc(parameters={**BASE["parameters"], "region": region})
    )
    assert dashboard.parameters["region"].default == ["EU", "US"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"default": ["EU"]}, "A list default needs multiple: true"),
        ({"multiple": True, "default": ["x"] * 101}, "at most 100 values; this one has 101"),
        ({"multiple": True, "default": ["EU", None]}, "holds values, not null"),
    ],
)
def test_a_list_default_is_checked(changes, message):
    region = {**BASE["parameters"]["region"], **changes}
    assert any(
        message in m for m in errors(doc(parameters={**BASE["parameters"], "region": region}))
    )


def test_a_time_parameter_defaults_to_a_preset_or_a_window():
    for default in ("year_to_date", {"kind": "last_complete", "grain": "month", "n": 3}):
        DashboardSpec.model_validate(
            doc(parameters={"period": {"type": "time_range", "default": default}})
        )
    bad = {"period": {"type": "time_range", "default": "last_31_days"}}
    assert errors(doc(parameters=bad))


def _problems(data):
    return [(p.path, p.message, p.warning) for p in check(DashboardSpec.model_validate(data))]


def test_a_reference_must_name_a_declared_parameter_of_the_right_kind():
    wrong_kind = doc(kpi(time_range="$region"))
    missing = doc(kpi(time_range="$when"))
    ignore = doc({**kpi(), "ignore": ["period"]})
    sql = doc(
        {
            "id": "w",
            "type": "table",
            "title": "W",
            "sql": "select 1",
            "params": {"a": "$period", "b": "$region.start", "c": "$nope"},
        }
    )
    assert (
        "rows[0].widgets[0].query.time_range",
        "$region is a dimension parameter; this needs a time_range parameter.",
        False,
    ) in _problems(wrong_kind)
    assert any("declared: $period, $region" in m for _, m, _ in _problems(missing))
    assert any(p == "rows[0].widgets[0].ignore[0]" for p, _, _ in _problems(ignore))
    found = {p: m for p, m, _ in _problems(sql)}
    assert "bind $period.start or $period.end" in found["rows[0].widgets[0].params.a"]
    assert "without .start" in found["rows[0].widgets[0].params.b"]
    assert "not a parameter" in found["rows[0].widgets[0].params.c"]


WEEKS = {"type": "range", "label": "Weeks", "min": 1, "max": 71}


def test_a_range_and_a_switch_are_parameters():
    params = {
        **BASE["parameters"],
        "weeks": {**WEEKS, "default": [20, 40]},
        "smooth": {"type": "boolean"},
    }
    dashboard = DashboardSpec.model_validate(doc(parameters=params))
    assert dashboard.parameters["weeks"].default == [20, 40]
    assert dashboard.parameters["weeks"].whole is True
    assert dashboard.parameters["smooth"].default is False


@pytest.mark.parametrize(
    ("weeks", "message"),
    [
        ({**WEEKS, "min": 71, "max": 1}, "A range's min (71) must be below its max (1)"),
        ({**WEEKS, "default": [40, 20]}, "[40, 20] runs backwards"),
        ({**WEEKS, "default": [0, 20]}, "lies between its min (1) and max (71); [0, 20] does not"),
        ({**WEEKS, "default": [20]}, "at least 2 items"),
        ({**WEEKS, "step": 0}, "greater than 0"),
    ],
)
def test_a_range_is_checked(weeks, message):
    params = {**BASE["parameters"], "weeks": weeks}
    assert any(message in m for m in errors(doc(parameters=params)))


def test_a_range_and_a_switch_are_bound_by_their_parts():
    params = {**BASE["parameters"], "weeks": WEEKS, "smooth": {"type": "boolean"}}
    sql = {
        "id": "w",
        "type": "table",
        "title": "W",
        "sql": "select 1",
        "params": {"a": "$weeks", "b": "$smooth.start", "c": "$period.min", "d": "$weeks.max"},
    }
    found = {p: m for p, m, _ in _problems(doc(sql, parameters=params))}
    at = "rows[0].widgets[0].params."
    assert found[at + "a"] == "$weeks is a range; bind $weeks.min or $weeks.max, both inclusive."
    assert found[at + "b"] == "$smooth is true or false; bind $smooth, without .start."
    assert found[at + "c"] == "$period is a window; bind $period.start or $period.end."
    assert at + "d" not in found
    unused = _problems(doc(kpi(time_range="$period"), parameters=params))
    assert (
        "parameters.smooth",
        "No widget binds $smooth; bind it in an SQL widget's params.",
        True,
    ) in unused


def test_in_with_a_list_parameter_is_refused_with_the_idiom_that_works():
    params = {**BASE["parameters"], "region": {**BASE["parameters"]["region"], "multiple": True}}
    sql = {
        "id": "w",
        "type": "table",
        "title": "W",
        "sql": "SELECT * FROM t WHERE region NOT IN ($r) AND 'IN $r' <> ''",
        "params": {"r": "$region"},
    }
    assert _problems(doc(sql, parameters=params)) == [
        (
            "rows[0].widgets[0].sql",
            "IN $r compares with a list, which DuckDB refuses; write "
            "($r IS NULL OR list_contains($r, <column>)).",
            False,
        ),
        (
            "parameters.period",
            "No widget uses $period; write time_range: $period in a widget's query.",
            True,
        ),
    ]
    # One value compares with IN as it always has.
    single = doc(sql, parameters=BASE["parameters"])
    assert not any(p.endswith(".sql") for p, _, _ in _problems(single))


SEASON = {
    "type": "select",
    "label": "Season",
    "required": True,
    "options": {
        "sql": "SELECT campaign_key AS value, name AS label FROM seasons ORDER BY day DESC"
    },
}
STORES = {
    "type": "select",
    "multiple": True,
    "options": {
        "sql": "SELECT DISTINCT store AS value FROM weeks WHERE campaign_key = $season",
        "params": {"season": "$season"},
    },
}


def test_a_select_lists_the_rows_of_a_query_and_can_bind_one_above_it():
    params = {**BASE["parameters"], "season": SEASON, "stores": STORES}
    sql = {
        "id": "w",
        "type": "table",
        "title": "W",
        "sql": "select 1",
        "params": {"r": "$season", "d": "$stores"},
    }
    data = doc(sql, parameters=params)
    dashboard = DashboardSpec.model_validate(data)
    assert dashboard.parameters["season"].required is True
    assert not [p for p in _problems(data) if not p[2]]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"multiple": True}, "can hold none, so it cannot be required"),
        ({"required": False, "default": [1, 2]}, "A list default needs multiple: true"),
        ({"options": {"sql": ""}}, "at least 1 character"),
    ],
)
def test_a_select_is_checked(changes, message):
    params = {**BASE["parameters"], "season": {**SEASON, **changes}}
    assert any(message in m for m in errors(doc(parameters=params)))


def test_a_parameter_query_binds_others_in_any_order_but_never_itself():
    # Declared before the season it follows: a stored file does not keep key order.
    before = {**BASE["parameters"], "stores": STORES, "season": SEASON}
    assert not [p for p in _problems(doc(parameters=before)) if not p[2]]

    itself = {**BASE["parameters"], "season": {**SEASON, "options": STORES["options"]}}
    found = {p: m for p, m, _ in _problems(doc(parameters=itself))}
    assert found["parameters.season.options.params"] == (
        "$season's query binds $season itself, a value it is there to fill."
    )

    looped = {
        **BASE["parameters"],
        "season": {
            **SEASON,
            "options": {"sql": "SELECT 1 AS value WHERE $d IS NULL", "params": {"d": "$stores"}},
        },
        "stores": STORES,
    }
    found = {p: m for p, m, _ in _problems(doc(parameters=looped))}
    assert found["parameters.season.options.params"] == (
        "$season's query binds $stores, which binds $season: a query cannot wait on its own value."
    )
    assert "parameters.stores.options.params" in found


def test_a_list_in_a_parameter_query_is_refused_with_in():
    listed = {
        **BASE["parameters"],
        "regions": {**STORES, "options": {"sql": "SELECT 1 AS value"}},
        "stores": {
            **STORES,
            "options": {
                "sql": "SELECT store AS value FROM weeks WHERE region IN $t",
                "params": {"t": "$regions"},
            },
        },
    }
    found = {p: m for p, m, _ in _problems(doc(parameters=listed))}
    assert "IN $t compares with a list" in found["parameters.stores.options.sql"]


def test_a_range_can_narrow_to_a_query():
    weeks = {
        "type": "range",
        "min": 1,
        "max": 80,
        "bounds": {
            "sql": "SELECT min(week) AS min, max(week) AS max FROM weeks WHERE campaign_key = $r",
            "params": {"r": "$season"},
        },
    }
    params = {**BASE["parameters"], "season": SEASON, "weeks": weeks}
    dashboard = DashboardSpec.model_validate(doc(parameters=params))
    assert dashboard.parameters["weeks"].bounds.params == {"r": "$season"}


def test_widget_ids_are_unique():
    data = {**BASE, "rows": [{"widgets": [kpi(), kpi()]}]}
    assert (
        "rows[0].widgets[1].id",
        "Widget id 'w' is already used at rows[0].widgets[0].",
        False,
    ) in _problems(data)


def test_unused_parameters_are_warnings_not_errors():
    data = doc(
        kpi(),
        parameters={
            **BASE["parameters"],
            "shop": {"type": "dimension", "model": "web", "dimension": "shop"},
        },
    )
    problems = _problems(data)
    assert (
        "parameters.period",
        "No widget uses $period; write time_range: $period in a widget's query.",
        True,
    ) in problems
    assert (
        "parameters.shop",
        "No widget reads model 'web', so $shop filters nothing.",
        True,
    ) in problems
    # region is used implicitly by every query widget over orders.
    assert not any(p == "parameters.region" for p, _, _ in problems)


@pytest.mark.parametrize(
    ("text", "markdown", "names"),
    [
        ("Revenue in $region, $period", False, ["region", "period"]),
        ("$region and $region again", False, ["region"]),
        ("$$region costs $$5; $Region and $5 are text", False, []),
        ("`$region` in code", True, []),
        ("```sql\nSELECT $region\n```\nby $period", True, ["period"]),
        ("[$region](https://x.test/$period) and <https://x.test/$shop>", True, ["region"]),
        ("`$region` outside Markdown", False, ["region"]),
    ],
)
def test_text_names_parameters_outside_code_and_links(text, markdown, names):
    assert text_parameters(text, markdown=markdown) == names


def test_text_naming_an_undeclared_parameter_warns():
    note = {"id": "note", "type": "text", "markdown": "Sales in $region, not `$shop`, nor $shop."}
    data = doc(
        title="Sales in $region",
        description="Through $when",
        rows=[{"widgets": [{**kpi(time_range="$period"), "title": "Revenue, $regoin"}, note]}],
    )
    problems = {path: (message, warning) for path, message, warning in _problems(data)}
    assert problems["description"] == (
        "$when is not a parameter of this dashboard (declared: $period, $region). It shows as "
        "written; write $$ for a dollar sign.",
        True,
    )
    assert problems["rows[0].widgets[0].title"][0].startswith("$regoin is not a parameter")
    assert problems["rows[0].widgets[1].markdown"][0].startswith("$shop is not a parameter")
    assert "title" not in problems


def test_widget_count_warns_past_sixteen_and_stops_at_forty():
    def rows(n):
        widgets = [{**kpi(time_range="$period"), "id": f"w{i}", "width": 1} for i in range(n)]
        return [{"widgets": widgets[i : i + 8]} for i in range(0, n, 8)]

    assert _problems({**BASE, "rows": rows(WIDGET_WARNING)}) == []
    assert [w for _, _, w in _problems({**BASE, "rows": rows(WIDGET_WARNING + 1)})] == [True]
    assert [w for _, _, w in _problems({**BASE, "rows": rows(MAX_WIDGETS + 1)})] == [False]


@pytest.mark.parametrize(
    "text",
    [
        "# Notes\nSee [the guide](https://example.com/guide) and [catalog](/acme/catalog).",
        "Visit <https://example.com>.",
        "[ref]: https://example.com\nUse [ref].",
        "Code `![not an image](x)` and ```\n<div>html in a fence</div>\n``` are fine.",
        "Bare https://example.com links are fine.",
    ],
)
def test_markdown_allows_https_and_duckhaven_links(text):
    assert markdown_problem(text) is None


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("![chart](https://example.com/c.png)", "no images"),
        ("<img src=x>", "not HTML"),
        ("<script>alert(1)</script>", "not HTML"),
        ("[x](http://example.com)", "refused"),
        ("[x](javascript:alert(1))", "refused"),
        ("[x](//evil.example)", "refused"),
        ("<mailto:a@b.c>", "refused"),
        ("[ref]: data:text/html,hi", "refused"),
        ("go to www.example.com", "https://"),
        ("plain http://example.com", "https://"),
    ],
)
def test_markdown_refuses_images_html_and_other_links(text, message):
    assert message in markdown_problem(text)


def tabbed(*counts: int, **top) -> dict:
    """``BASE`` with a tab holding each count of widgets."""
    out = doc(**top)
    del out["rows"]
    out["tabs"] = []
    for t, count in enumerate(counts):
        widgets = [
            {**kpi(time_range="$period"), "id": f"w{t}_{i}", "width": 1} for i in range(count)
        ]
        rows = [{"widgets": widgets[i : i + 8]} for i in range(0, count, 8)]
        out["tabs"].append({"id": f"t{t}", "title": f"Tab {t}", "rows": rows})
    return out


def test_tabs_stand_in_for_rows():
    spec = DashboardSpec.model_validate(tabbed(1, 2))

    assert check(spec) == []
    assert [path for path, _ in spec.widgets()] == [
        "tabs[0].rows[0].widgets[0]",
        "tabs[1].rows[0].widgets[0]",
        "tabs[1].rows[0].widgets[1]",
    ]


@pytest.mark.parametrize("data", [{**tabbed(1), "rows": BASE["rows"]}, {**tabbed(), "rows": []}])
def test_a_dashboard_writes_rows_or_tabs_and_not_both(data):
    assert any("rows, or tabs that hold rows" in m for m in errors(data))


def test_a_tab_needs_a_row_and_an_id_of_its_own():
    empty = tabbed(1, 1)
    empty["tabs"][1]["rows"] = []
    again = tabbed(1, 1)
    again["tabs"][1]["id"] = "t0"

    assert errors(empty)
    assert ("tabs[1].id", "Tab id 't0' is already used at tabs[0].", False) in _problems(again)


def test_the_widget_limits_count_each_tab_and_the_file():
    # Sixteen on each of two tabs open quickly, though the file holds 32.
    assert _problems(tabbed(WIDGET_WARNING, WIDGET_WARNING)) == []

    [(path, message, warning)] = _problems(tabbed(1, WIDGET_WARNING + 1))
    assert (path, warning) == ("tabs[1].rows", True)
    assert "when its tab opens" in message

    over = _problems(tabbed(MAX_WIDGETS + 1))
    assert [(p, w) for p, _, w in over] == [("tabs[0].rows", False)]
    assert over[0][1].startswith("A tab holds at most 40 widgets")

    full = _problems(tabbed(MAX_WIDGETS, MAX_WIDGETS, MAX_FILE_WIDGETS - 2 * MAX_WIDGETS + 1))
    assert ("tabs", "A dashboard holds at most 100 widgets; this one has 101.", False) in full


def test_a_tab_title_naming_no_parameter_warns():
    data = tabbed(1)
    data["tabs"][0]["title"] = "Stores $regoin"

    [(path, message, warning)] = [p for p in _problems(data) if p[0].startswith("tabs")]
    assert (path, warning) == ("tabs[0].title", True)
    assert message.startswith("$regoin is not a parameter")
