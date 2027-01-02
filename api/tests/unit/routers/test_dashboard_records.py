"""The records behind a mark: they add up to it, and reading them takes the viewer's grants."""

from __future__ import annotations

import json

import pytest
import sqlalchemy as sa

from api.models.user import User
from api.services import grants as grant_service
from api.services.dashboards import run as run_service
from api.services.semantic.timespec import period_of

from . import test_dashboard_run as runs
from .test_dashboard_run import (
    BY_COUNTRY,
    ORDERS,
    ORDERS_TABLE,
    _kpi,
    _no_filters,
    _publish,
    _view,
    _widgets,
    spec,
)
from .test_dashboards import _member, _sign_in

# The run tests' signed-in owner, database, workspace and stand-in agent.
owner = runs.owner
as_owner = runs.as_owner
db_engine = runs.db_engine
sessions = runs.sessions
agent = runs.agent
ws = runs.ws

OVER_TIME = {
    "id": "over_time",
    "type": "line",
    "title": "Over time",
    "query": {"model": "sales", "metrics": ["revenue"], "grain": "month", "time_range": "$period"},
}
BOTH = {
    "id": "both",
    "type": "bar",
    "title": "Both",
    "query": {
        "model": "sales",
        "metrics": ["revenue", "orders"],
        "dimensions": ["country"],
        "time_range": "$period",
    },
}
ORDERS_OF = "SELECT id, total_amount, status FROM warehouse.analytics.orders "
BY_CUSTOMER = {
    "id": "by_customer",
    "type": "bar",
    "title": "By customer",
    "sql": "SELECT customer_id::VARCHAR AS customer, sum(total_amount) AS amount "
    "FROM warehouse.analytics.orders GROUP BY ALL ORDER BY 1",
    "columns": {"x": "customer", "y": ["amount"]},
    "drill_through": {
        "sql": ORDERS_OF + "WHERE customer_id::VARCHAR = $customer AND order_date >= $since "
        "ORDER BY id",
        "params": {"customer": "customer", "since": "$period.start"},
    },
}


async def records(
    client, ws: str, widget: str, values: dict | None = None, *, body: dict | None = None, **view
) -> dict:
    """The widget's records, asked for as the page asks: that widget alone."""
    asked = {"records": {"values": values or {}}, **view}
    body = {**(body or {}), "widgets": [widget], "list_parameters": False, "view": {widget: asked}}
    events = await _view(client, ws, body)
    return _widgets(events)[widget]


def column(event: dict, name: str) -> list:
    at = [c["name"] for c in event["rows"]["columns"]].index(name)
    return [row[at] for row in event["rows"]["data"]]


def total(event: dict) -> float:
    return sum(float(v) for v in column(event, "total_amount"))


async def test_records_add_up_to_the_mark_they_are_behind(as_owner, ws, agent):
    await _publish(as_owner, ws, _no_filters(BY_COUNTRY))
    chart = _widgets(await _view(as_owner, ws))["by_country"]
    drawn = {row[0]: float(row[1]) for row in chart["rows"]["data"]}

    event = await records(as_owner, ws, "by_country", {"country": "NL"})

    assert chart["records"] is True
    assert event["state"] == "ok", event
    assert event["records"] is True
    assert total(event) == drawn["NL"]
    # The metric leaves test orders out, so its records do too.
    assert "test" not in column(event, "status")
    assert event["table"]["matched"] == event["table"]["total"] == len(event["rows"]["data"])
    assert event["rows"]["truncated"] is False
    # The query to open and run on, without the page's limit.
    assert "LIMIT" not in event["sql"]


async def test_a_numbers_records_are_every_row_it_counts(as_owner, ws, agent):
    await _publish(as_owner, ws, _no_filters(_kpi("revenue")))
    number = _widgets(await _view(as_owner, ws))["revenue"]

    event = await records(as_owner, ws, "revenue")

    assert total(event) == float(number["rows"]["data"][0][0])


async def test_a_points_records_are_those_of_its_period(as_owner, ws, agent):
    await _publish(as_owner, ws, _no_filters(OVER_TIME))
    params = {"params": {"period": "last_90_days"}}
    start, end = period_of(ORDERS[0][4], "month")

    event = await records(as_owner, ws, "over_time", {"month": start.isoformat()}, body=params)

    paid = [o for o in ORDERS if o[3] == "paid" and start <= o[4] < end]
    assert total(event) == sum(o[2] for o in paid)


async def test_records_take_the_filters_and_the_drill_the_widget_has(as_owner, ws, agent):
    await _publish(as_owner, ws, spec(_kpi("revenue")))

    narrowed = await records(as_owner, ws, "revenue", body={"params": {"country": "DE"}})
    paid = [o for o in ORDERS if o[1] == 2]

    # 64-bit integers arrive as text, as query results carry them.
    assert column(narrowed, "id") == [str(o[0]) for o in paid]


async def test_a_series_reads_only_what_its_metric_counts(as_owner, ws, agent):
    await _publish(as_owner, ws, _no_filters(BOTH))

    either = await records(as_owner, ws, "both", {"country": "NL"})
    body = {
        "widgets": ["both"],
        "view": {"both": {"records": {"values": {"country": "NL"}, "metric": "revenue"}}},
    }
    one = _widgets(await _view(as_owner, ws, body))["both"]

    # orders counts every order, so a row of either metric is the test order too.
    assert "test" in column(either, "status")
    assert "test" not in column(one, "status")


async def test_records_are_sorted_searched_and_paged_over_all_of_them(
    as_owner, ws, agent, monkeypatch
):
    monkeypatch.setattr(run_service, "RECORDS_PAGE", 1)
    await _publish(as_owner, ws, _no_filters(_kpi("revenue")))
    by_amount = {"sort": {"column": "total_amount", "descending": False}}

    first = await records(as_owner, ws, "revenue", **by_amount)
    second = await records(as_owner, ws, "revenue", page=2, **by_amount)
    found = await records(as_owner, ws, "revenue", search="100.0")
    none = await records(as_owner, ws, "revenue", search="nothing")

    assert (column(first, "total_amount"), column(second, "total_amount")) == ([50.0], [100.0])
    assert (first["table"]["matched"], first["table"]["total"]) == (2, 2)
    assert first["rows"]["truncated"] is True
    assert column(found, "total_amount") == [100.0]
    assert (found["table"]["matched"], found["table"]["total"]) == (1, 2)
    assert (none["state"], none["rows"]["data"], none["table"]["matched"]) == ("ok", [], 0)


async def test_records_come_newest_first(as_owner, ws, agent):
    await _publish(as_owner, ws, _no_filters(_kpi("revenue")))

    event = await records(as_owner, ws, "revenue")

    assert column(event, "id") == ["1", "2"]
    assert "_dh_time" not in [c["name"] for c in event["rows"]["columns"]]


async def test_a_file_can_narrow_the_columns_or_turn_records_off(as_owner, ws, agent):
    narrowed = _kpi("narrowed") | {"drill_through": {"columns": ["id", "status"]}}
    off = _kpi("off") | {"drill_through": {"records": False}}
    await _publish(as_owner, ws, _no_filters(narrowed, off))

    shown = _widgets(await _view(as_owner, ws))
    event = await records(as_owner, ws, "narrowed")
    refused = await records(as_owner, ws, "off")

    assert [c["name"] for c in event["rows"]["columns"]] == ["id", "status"]
    assert "records" not in shown["off"]
    assert refused["state"] == "error"
    assert "no records" in refused["error"]


@pytest.mark.parametrize("values", [{"total_amount": 1}, {"nope": "x"}])
async def test_only_what_the_widget_breaks_down_by_picks_records(as_owner, ws, agent, values):
    await _publish(as_owner, ws, _no_filters(BY_COUNTRY))

    event = await records(as_owner, ws, "by_country", values)

    assert event["state"] == "error"
    assert "not a column this widget breaks down by" in event["error"]


@pytest.mark.parametrize("value", ["NL') OR 1=1 --", "'; DROP TABLE orders; --"])
async def test_a_picked_value_is_only_ever_a_value(as_owner, ws, agent, value):
    await _publish(as_owner, ws, _no_filters(BY_COUNTRY, BY_CUSTOMER))

    by_model = await records(as_owner, ws, "by_country", {"country": value})
    by_sql = await records(as_owner, ws, "by_customer", {"customer": value})

    assert (by_model["state"], by_model["rows"]["data"]) == ("ok", [])
    assert (by_sql["state"], by_sql["rows"]["data"]) == ("ok", [])
    assert agent.db.execute("SELECT count(*) FROM warehouse.analytics.orders").fetchall() == [(4,)]


async def test_an_sql_widgets_records_bind_the_mark_and_a_parameter(as_owner, ws, agent):
    await _publish(as_owner, ws, _no_filters(BY_CUSTOMER, ORDERS_TABLE))

    shown = _widgets(await _view(as_owner, ws))
    event = await records(as_owner, ws, "by_customer", {"customer": "1"})
    unpicked = await records(as_owner, ws, "by_customer")
    none = await records(as_owner, ws, "orders", {"id": 1})

    assert shown["by_customer"]["records"] is True
    assert "records" not in shown["orders"]
    assert column(event, "id") == ["1", "3"]
    assert unpicked["state"] == "error"
    assert "'customer'" in unpicked["error"]
    assert none["state"] == "error"
    assert "no records" in none["error"]


async def test_records_take_the_viewers_own_grants(
    as_owner, ws, agent, monkeypatch, db_session, client
):
    detail = {"sql": "SELECT * FROM warehouse.analytics.customers"}
    widget = _kpi("revenue") | {"query": {"model": "sales", "metrics": ["revenue"]}}
    sql = ORDERS_TABLE | {"drill_through": detail}
    await _publish(as_owner, ws, _no_filters(widget, sql))
    await _member(db_session, ws, "reader")
    reader = (
        await db_session.execute(sa.select(User).where(User.email == "reader@d.local"))
    ).scalar_one()
    real_check = grant_service.assert_query_access

    async def check(db, workspace_id, principal_id, statement, *args, **kwargs):
        if principal_id == reader.id and "customers" in statement:
            raise grant_service.GrantDenied("Not authorized on warehouse.analytics.customers")
        return await real_check(db, workspace_id, principal_id, statement, *args, **kwargs)

    monkeypatch.setattr(grant_service, "assert_query_access", check)
    await _sign_in(client, "reader")

    denied = await records(client, ws, "orders")

    assert denied["state"] == "no_access"
    assert "customers" not in json.dumps(denied)
    assert "sql" not in denied and "rows" not in denied
    # A widget whose own table the reader may read gives its records.
    assert (await records(client, ws, "revenue"))["state"] == "ok"


async def test_a_drafts_records_query_must_be_one_select(as_owner, ws, agent):
    widget = ORDERS_TABLE | {"drill_through": {"sql": "ATTACH 'x.db' AS x"}}
    body = _no_filters(widget)
    created = await as_owner.post(f"/workspaces/{ws}/dashboards", json={"spec": body})
    assert created.status_code == 201, created.text

    event = await records(as_owner, ws, "orders", body={"draft": True})
    published = await as_owner.post(
        f"/workspaces/{ws}/dashboards/sales-overview/publish",
        json={"base_version": created.json()["version"]},
    )

    assert event["state"] == "error"
    assert published.status_code == 422, published.text
    assert "drill_through.sql" in published.text


async def test_a_records_query_waits_for_a_required_selects_first_option(as_owner, ws, agent):
    widget = ORDERS_TABLE | {
        "drill_through": {
            "sql": ORDERS_OF + "WHERE status = $state ORDER BY id",
            "params": {"state": "$state"},
        }
    }
    options = "SELECT DISTINCT status AS value FROM warehouse.analytics.orders ORDER BY 1"
    parameters = {
        "period": {"type": "time_range", "default": "last_30_days"},
        "state": {"type": "select", "required": True, "options": {"sql": options}},
    }
    await _publish(as_owner, ws, spec(widget, parameters=parameters))

    event = await records(as_owner, ws, "orders")

    # "paid" sorts before "test", so it is the first option.
    assert event["state"] == "ok", event
    assert set(column(event, "status")) == {"paid"}
