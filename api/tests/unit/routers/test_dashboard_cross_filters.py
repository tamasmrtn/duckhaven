"""Filters a viewer makes by clicking or brushing, and windows picked by their dates."""

from __future__ import annotations

from datetime import timedelta

import pytest

from . import test_dashboard_run as runs
from .test_dashboard_run import (
    BY_COUNTRY,
    ORDERS_TABLE,
    TODAY,
    _kpi,
    _publish,
    _view,
    _widgets,
)

# The run tests' signed-in owner, workspace, database and stand-in agent.
owner = runs.owner
as_owner = runs.as_owner
db_engine = runs.db_engine
sessions = runs.sessions
ws = runs.ws
agent = runs.agent


def board(*widgets: dict) -> dict:
    return runs._no_filters(*(widgets or (_kpi("revenue"), BY_COUNTRY, ORDERS_TABLE)))


def chosen(*values, dimension: str = "country", model: str = "sales") -> dict:
    return {"model": model, "dimension": dimension, "values": list(values)}


def figures(widget: dict) -> list:
    return [[float(v) if i else v for i, v in enumerate(row)] for row in widget["rows"]["data"]]


async def test_a_filter_narrows_the_widgets_of_its_model(as_owner, ws, agent):
    await _publish(as_owner, ws, board())

    widgets = _widgets(await _view(as_owner, ws, {"filters": [chosen("DE")]}))

    assert [float(v) for v in widgets["revenue"]["rows"]["data"][0]] == [50.0]
    assert widgets["revenue"]["scope"]["applied"] == ["period", "x.sales.country"]
    # The chart that draws countries keeps them all, to choose among.
    assert sorted(row[0] for row in widgets["by_country"]["rows"]["data"]) == ["DE", "NL"]
    assert widgets["by_country"]["scope"]["skipped"] == [
        {"parameter": "x.sales.country", "reason": "own_dimension"}
    ]
    # SQL takes only what its params bind.
    assert len(widgets["orders"]["rows"]["data"]) == 3
    assert widgets["orders"]["scope"]["applied"] == ["period"]


async def test_several_values_keep_the_rows_holding_any_of_them(as_owner, ws, agent):
    await _publish(as_owner, ws, board(_kpi("revenue")))

    widgets = _widgets(await _view(as_owner, ws, {"filters": [chosen("NL", "DE", "NL")]}))

    assert float(widgets["revenue"]["rows"]["data"][0][0]) == 150.0


async def test_a_filter_of_another_model_or_dimension_changes_nothing(as_owner, ws, agent):
    await _publish(as_owner, ws, board(_kpi("revenue")))

    body = {"filters": [chosen("DE", model="refunds"), chosen("x", dimension="planet")]}
    widget = _widgets(await _view(as_owner, ws, body))["revenue"]

    assert float(widget["rows"]["data"][0][0]) == 150.0
    assert widget["scope"]["skipped"] == [{"parameter": "x.sales.planet", "reason": "unreachable"}]


@pytest.mark.parametrize(
    "value",
    ["DE') OR 1=1 --", "'; DROP TABLE warehouse.analytics.orders; --", "%", "$since"],
)
async def test_a_value_is_only_ever_a_value(as_owner, ws, agent, value):
    await _publish(as_owner, ws, board(_kpi("orders", "orders")))

    widget = _widgets(await _view(as_owner, ws, {"filters": [chosen(value)]}))["orders"]

    assert widget["rows"]["data"] == [["0"]], widget
    assert agent.db.execute("SELECT count(*) FROM warehouse.analytics.orders").fetchall() == [(4,)]


@pytest.mark.parametrize(
    "filters",
    [
        [chosen()],
        [chosen(None)],
        [chosen({"a": 1})],
        [chosen("x" * 2_000)],
        [chosen("NL"), chosen("DE")],
        [chosen("NL") | {"op": "not_in"}],
    ],
)
async def test_a_filter_that_does_not_say_one_thing_is_refused(as_owner, ws, agent, filters):
    await _publish(as_owner, ws, board(_kpi("revenue")))

    resp = await as_owner.post(
        f"/workspaces/{ws}/dashboards/sales-overview/run", json={"filters": filters}
    )

    assert resp.status_code == 422, resp.text


async def test_a_window_is_two_dates_both_in_it(as_owner, ws, agent):
    await _publish(as_owner, ws, board(_kpi("revenue")))
    first, last = TODAY - timedelta(days=2), TODAY - timedelta(days=1)

    widget = _widgets(await _view(as_owner, ws, {"params": {"period": f"{first}..{last}"}}))[
        "revenue"
    ]

    assert float(widget["rows"]["data"][0][0]) == 150.0
    assert widget["scope"]["window"]["start"] == first.isoformat()
    assert widget["scope"]["window"]["end"] == TODAY.isoformat()


@pytest.mark.parametrize(
    "window", ["2026-02-30..2026-03-01", "2026-03-02..2026-03-01", "2026-03-01..9999-12-31"]
)
async def test_dates_that_make_no_window_are_refused(as_owner, ws, agent, window):
    await _publish(as_owner, ws, board(_kpi("revenue")))

    resp = await as_owner.post(
        f"/workspaces/{ws}/dashboards/sales-overview/run", json={"params": {"period": window}}
    )

    assert resp.status_code == 422, resp.text
