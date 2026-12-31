"""What a file may say lies behind a widget's marks, and the query compiled for it."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from api.services.dashboards import store
from api.services.dashboards.spec import DashboardSpec, check


def spec(widget: dict, **changes) -> DashboardSpec:
    return DashboardSpec.model_validate(
        {
            "version": 1,
            "name": "sales",
            "title": "Sales",
            "parameters": {"period": {"type": "time_range", "default": "last_30_days"}},
            "rows": [{"widgets": [widget]}],
        }
        | changes
    )


def bar(through: dict, **query) -> dict:
    return {
        "id": "by_country",
        "type": "bar",
        "title": "By country",
        "query": {"model": "sales", "metrics": ["revenue"], "dimensions": ["country"], **query},
        "drill_through": through,
    }


def table(through: dict) -> dict:
    return {
        "id": "orders",
        "type": "table",
        "title": "Orders",
        "sql": "SELECT id, customer FROM sales.analytics.orders",
        "drill_through": through,
    }


LINK = {"label": "Country", "dashboard": "country", "params": {"country": "country"}}


@pytest.mark.parametrize(
    "widget",
    [
        bar({"records": False}),
        bar({"columns": ["id"], "links": [LINK]}),
        bar({"links": [{"label": "CRM", "url": "https://crm.example.com/{country}"}]}),
        bar({"links": [{"label": "Here", "url": "/analytics/catalog?q={revenue}"}]}),
        table({"sql": "SELECT 1 WHERE $id IS NOT NULL", "params": {"id": "id"}}),
        table({"links": [{"label": "Customer", "url": "https://x.test/{customer}"}]}),
    ],
)
def test_a_widget_says_what_lies_behind_its_marks(widget):
    # The unused $period is only worth a warning.
    assert [p for p in check(spec(widget)) if not p.warning] == []


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,x",
        "http://example.com",
        "//evil.example.com",
        "/\\evil.example.com",
        "{country}",
    ],
)
def test_a_link_goes_only_over_https_or_stays_inside(url):
    with pytest.raises(ValidationError, match="is refused"):
        spec(bar({"links": [{"label": "Out", "url": url}]}))


@pytest.mark.parametrize(
    "widget, message",
    [
        (bar({"links": [{"label": "Out"}]}), "a dashboard or to a url"),
        (bar({"links": [{**LINK, "url": "https://x.test"}]}), "a dashboard or to a url"),
        (
            bar({"links": [{"label": "Out", "url": "https://x.test", "params": {"a": "b"}}]}),
            "params belongs",
        ),
        (bar({"links": [{"label": "Out", "url": "https://x.test/{city}"}]}), "'city'"),
        (bar({"links": [{**LINK, "params": {"country": "city"}}]}), "'city'"),
        (bar({"sql": "SELECT 1"}), "for SQL widgets"),
        (table({"records": True}), "for query widgets"),
        (table({"columns": ["id"]}), "for query widgets"),
        (table({"params": {"id": "id"}}), "binds the placeholders"),
        (table({"sql": "SELECT $a", "params": {"a": "$1"}}), "names no parameter"),
    ],
)
def test_what_does_not_fit_the_widget_is_refused(widget, message):
    with pytest.raises(ValidationError, match=message):
        spec(widget)


@pytest.mark.parametrize(
    "through, path",
    [
        (
            {"sql": "SELECT $since", "params": {"since": "$nope"}},
            "drill_through.params.since",
        ),
        ({"sql": "SELECT $since", "params": {"since": "$period"}}, "drill_through.params.since"),
        (
            {"links": [{"label": "To", "dashboard": "other", "params": {"when": "$nope"}}]},
            "drill_through.links[0].params.when",
        ),
    ],
)
def test_a_parameter_it_names_must_fit(through, path):
    [problem] = [p for p in check(spec(table(through))) if not p.warning]
    assert problem.path == f"rows[0].widgets[0].{path}"


def test_its_sql_is_the_files_sql():
    found = spec(table({"sql": "SELECT * FROM sales.analytics.refunds"}))

    assert "SELECT * FROM sales.analytics.refunds" in found.written_sql()
    assert ("table", None, "sales.analytics.refunds") in store.refs(found)
