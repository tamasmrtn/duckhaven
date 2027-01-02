"""Drilling into a widget on a run: what it then reads, and what it says it can do."""

from __future__ import annotations

from datetime import timedelta

import pytest

from api.services.semantic.timespec import period_of

from . import test_dashboard_run as runs
from .test_dashboard_run import ORDERS, _no_filters, _publish, _view, _widgets

# The run tests' signed-in owner, database and stand-in agent.
owner = runs.owner
as_owner = runs.as_owner
db_engine = runs.db_engine
sessions = runs.sessions
agent = runs.agent


@pytest.fixture
async def ws(as_owner, owner, db_session) -> str:
    """The run tests' workspace, with a second dimension to drill into."""
    slug = await runs.ws.__wrapped__(as_owner, owner, db_session)
    created = await as_owner.post(
        f"/workspaces/{slug}/semantic/models/sales/dimensions",
        json={"name": "status", "dataset": "orders", "display_name": "Order status"},
    )
    assert created.status_code == 201, created.text
    return slug


BY_COUNTRY = {
    "id": "by_country",
    "type": "bar",
    "title": "By country",
    "query": {
        "model": "sales",
        "metrics": ["orders"],
        "dimensions": ["country"],
        "time_range": "$period",
    },
    "drill_down": ["status"],
}
OVER_TIME = {
    "id": "over_time",
    "type": "line",
    "title": "Over time",
    "query": {"model": "sales", "metrics": ["revenue"], "grain": "month", "time_range": "$period"},
}


def drilled(widget: str, *steps: dict) -> dict:
    return {"view": {widget: {"drill": list(steps)}}}


async def answer(client, ws: str, body: dict | None = None, widget: str = "by_country") -> dict:
    return _widgets(await _view(client, ws, body))[widget]


async def test_a_widget_says_what_it_can_be_drilled_into(as_owner, ws, agent):
    await _publish(as_owner, ws, _no_filters(BY_COUNTRY))

    event = await answer(as_owner, ws)

    status = {"name": "status", "label": "Order status"}
    assert event["drill"] == {
        "kind": "category",
        "column": "country",
        "dimensions": ["country"],
        "grain": None,
        "trail": [],
        "next": status,
        "by": [status],
    }


async def test_a_step_reads_the_next_level_under_what_was_picked(as_owner, ws, agent):
    await _publish(as_owner, ws, _no_filters(BY_COUNTRY))

    event = await answer(as_owner, ws, drilled("by_country", {"value": "NL"}))

    assert event["state"] == "ok", event
    assert sorted((row[0], int(row[1])) for row in event["rows"]["data"]) == [
        ("paid", 1),
        ("test", 1),
    ]
    assert event["chart"]["x"]["field"] == "status"
    assert event["drill"]["trail"] == [{"name": "country", "label": "country", "value": "NL"}]
    assert event["drill"]["column"] == "status"
    assert event["drill"]["next"] is None


async def test_a_line_drills_into_the_days_of_a_month(as_owner, ws, agent):
    await _publish(as_owner, ws, _no_filters(OVER_TIME))
    start, end = period_of(ORDERS[0][4], "month")
    params = {"params": {"period": "last_90_days"}}

    before = await answer(as_owner, ws, params, "over_time")
    after = await answer(
        as_owner,
        ws,
        params | drilled("over_time", {"value": f"{start.isoformat()}T00:00:00"}),
        "over_time",
    )

    assert before["drill"]["next"] == {"name": "day", "label": "Day"}
    assert after["chart"]["x"]["grain"] == "day"
    paid = [o for o in ORDERS if o[3] == "paid" and start <= o[4] < end]
    # A day holding only the test order has no revenue.
    assert sum(float(row[1] or 0) for row in after["rows"]["data"]) == sum(o[2] for o in paid)
    window = after["scope"]["window"]
    assert start.isoformat() <= window["start"] < window["end"] <= end.isoformat()
    assert after["drill"]["trail"] == [
        {"name": "month", "label": "Month", "value": start.isoformat()}
    ]


async def test_a_step_that_cannot_be_taken_keeps_the_way_back(as_owner, ws, agent):
    await _publish(as_owner, ws, _no_filters(BY_COUNTRY))

    steps = drilled("by_country", {"value": "NL"}, {"value": "paid"})
    event = await answer(as_owner, ws, steps)

    assert event["state"] == "error"
    assert "nothing below" in event["error"]
    assert [c["value"] for c in event["drill"]["trail"]] == ["NL"]


@pytest.mark.parametrize(
    "value",
    ["NL') OR 1=1 --", "'; DROP TABLE warehouse.analytics.orders; --"],
)
async def test_a_value_drilled_into_is_only_ever_a_value(as_owner, ws, agent, value):
    await _publish(as_owner, ws, _no_filters(BY_COUNTRY))

    event = await answer(as_owner, ws, drilled("by_country", {"value": value}))

    assert event["state"] == "empty", event
    assert agent.db.execute("SELECT count(*) FROM warehouse.analytics.orders").fetchall() == [(4,)]


@pytest.mark.parametrize(
    "step",
    [{}, {"value": {"a": 1}}, {"value": "x", "by": ""}, {"value": "x", "op": "not_in"}],
)
async def test_a_step_that_does_not_say_one_thing_is_refused(as_owner, ws, agent, step):
    await _publish(as_owner, ws, _no_filters(BY_COUNTRY))

    resp = await as_owner.post(
        f"/workspaces/{ws}/dashboards/sales-overview/run", json=drilled("by_country", step)
    )

    assert resp.status_code == 422, resp.text


@pytest.mark.parametrize(
    "levels, message",
    [
        (["planet"], "no dimension 'planet'"),
        (["status", "order_date"], None),
    ],
)
async def test_publishing_checks_every_level(as_owner, ws, agent, levels, message):
    body = _no_filters(BY_COUNTRY | {"drill_down": levels})

    created = await as_owner.post(f"/workspaces/{ws}/dashboards", json={"spec": body})
    published = await as_owner.post(
        f"/workspaces/{ws}/dashboards/{body['name']}/publish",
        json={"base_version": created.json()["version"]},
    )

    if message is None:
        assert published.status_code == 200, published.text
    else:
        assert published.status_code == 422, published.text
        assert message in published.text


async def test_records_behind_a_drilled_mark_keep_the_steps_taken(as_owner, ws, agent):
    await _publish(as_owner, ws, _no_filters(BY_COUNTRY))
    view = {"drill": [{"value": "NL"}], "records": {"values": {"status": "paid"}}}

    event = await answer(as_owner, ws, {"view": {"by_country": view}})

    assert event["state"] == "ok", event
    assert "drill" not in event
    ids = [c["name"] for c in event["rows"]["columns"]].index("id")
    # The paid orders of Dutch customers; 64-bit integers arrive as text.
    dutch = [str(o[0]) for o in ORDERS if o[1] in (1, 3) and o[3] == "paid"]
    assert sorted(row[ids] for row in event["rows"]["data"]) == [
        i for i in dutch if ORDERS[int(i) - 1][4] >= ORDERS[0][4] - timedelta(days=29)
    ]
