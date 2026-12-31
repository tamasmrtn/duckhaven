"""Tables and pivots as a run answers them: pages, sorting and search over every row,
totals and a pivot's grid, computed by DuckDB."""

from __future__ import annotations

from statistics import fmean

import pytest

from . import test_dashboard_run as runs
from .test_dashboard_run import _publish, _view, _widgets

# The run tests' signed-in owner, workspace, database and stand-in agent.
owner = runs.owner
as_owner = runs.as_owner
db_engine = runs.db_engine
sessions = runs.sessions
ws = runs.ws
agent = runs.agent

MANY = {
    "id": "many",
    "type": "table",
    "title": "Many",
    "sql": "SELECT range AS id, 'item ' || range AS name FROM range(2500) ORDER BY range",
    "column_options": {"id": {"bar": True}},
}


def dashboard(*widgets: dict) -> dict:
    return runs._no_filters(*widgets)


async def run(client, ws: str, widget: str, view: dict | None = None) -> dict:
    body = {"view": {widget: view}} if view is not None else {}
    return _widgets(await _view(client, ws, body))[widget]


def names(event: dict) -> list[str]:
    return [c["name"] for c in event["rows"]["columns"]]


async def test_a_long_table_says_how_many_rows_there_are(as_owner, ws, agent):
    await _publish(as_owner, ws, dashboard(MANY))

    event = await run(as_owner, ws, "many")

    assert names(event) == ["id", "name"]
    assert len(event["rows"]["data"]) == 1000
    assert event["rows"]["truncated"] is True
    table = event["table"]
    assert (table["matched"], table["total"], table["viewed"]) == (2500, 2500, False)
    assert [int(v) for v in table["stats"]["id"]] == [0, 2499]


async def test_sorting_and_paging_reach_every_row(as_owner, ws, agent):
    await _publish(as_owner, ws, dashboard({**MANY, "page_size": 10}))

    view = {"sort": {"column": "id", "descending": True}, "page": 101}
    event = await run(as_owner, ws, "many", view)

    assert [int(row[0]) for row in event["rows"]["data"]] == list(range(1499, 1489, -1))
    assert event["table"]["page"] == 101
    assert event["table"]["matched"] == 2500


async def test_search_reaches_every_row_and_keeps_the_ranges_of_all(as_owner, ws, agent):
    await _publish(as_owner, ws, dashboard(MANY))

    event = await run(as_owner, ws, "many", {"search": "ITEM 24"})

    # 24, 240 to 249, and 2400 to 2499.
    assert event["table"]["matched"] == 111
    assert event["table"]["total"] == 2500
    assert int(event["rows"]["data"][-1][0]) == 2499
    assert [int(v) for v in event["table"]["stats"]["id"]] == [0, 2499]
    assert event["rows"]["truncated"] is False


async def test_a_search_that_matches_nothing_keeps_the_table(as_owner, ws, agent):
    await _publish(as_owner, ws, dashboard(MANY))

    event = await run(as_owner, ws, "many", {"search": "no such row"})

    assert (event["state"], event["rows"]["data"], event["table"]["matched"]) == ("ok", [], 0)


HOSTILE = 'x" DESC; DROP TABLE warehouse.analytics.orders; --'


@pytest.mark.parametrize("search", ["' OR 1=1 --", "%", "$_dh_search", "\\"])
async def test_search_text_is_only_ever_text(as_owner, ws, agent, search):
    await _publish(as_owner, ws, dashboard(MANY))

    event = await run(as_owner, ws, "many", {"search": search})

    assert event["table"]["matched"] == 0, event


async def test_a_hostile_column_name_sorts_as_a_name(as_owner, ws, agent):
    quoted = HOSTILE.replace('"', '""')
    sql = f'SELECT range AS "{quoted}" FROM range(3)'
    await _publish(as_owner, ws, dashboard({"id": "h", "type": "table", "title": "H", "sql": sql}))

    event = await run(as_owner, ws, "h", {"sort": {"column": HOSTILE, "descending": True}})

    assert [int(row[0]) for row in event["rows"]["data"]] == [2, 1, 0]


async def test_a_sort_by_a_column_that_is_not_there_fails_and_runs_nothing(as_owner, ws, agent):
    await _publish(as_owner, ws, dashboard(MANY))

    event = await run(as_owner, ws, "many", {"sort": {"column": HOSTILE}})

    assert event["state"] == "error"
    assert agent.db.execute("SELECT count(*) FROM warehouse.analytics.orders").fetchall() == [(4,)]


async def test_a_sql_tables_totals_add_up_as_the_file_says(as_owner, ws, agent):
    widget = {
        "id": "o",
        "type": "table",
        "title": "O",
        "sql": "SELECT id, total_amount FROM warehouse.analytics.orders;",
        "totals": {"total_amount": "sum", "id": "count"},
    }
    await _publish(as_owner, ws, dashboard(widget))

    event = await run(as_owner, ws, "o", {"search": "100"})

    totals = event["table"]["totals"]
    # The totals are of every row, whatever the search shows.
    assert (float(totals["total_amount"]), int(totals["id"])) == (215.0, 4)
    assert len(event["rows"]["data"]) == 1


async def _average(client, ws: str) -> None:
    """A metric that does not add up, and the order's status as a dimension."""
    base = f"/workspaces/{ws}/semantic/models/sales"
    created = await client.post(
        f"{base}/metrics",
        json={"name": "average", "dataset": "orders", "agg": "avg", "expr": "total_amount"},
    )
    assert created.status_code == 201, created.text
    created = await client.post(f"{base}/dimensions", json={"name": "status", "dataset": "orders"})
    assert created.status_code == 201, created.text
    assert (await client.post(f"{base}/publish")).status_code == 200
    published = await client.patch(f"{base}/metrics/average", json={"status": "published"})
    assert published.status_code == 200, published.text


def _amounts(country: str | None = None, status: str | None = None) -> list[float]:
    countries = dict(runs.CUSTOMERS)
    return [
        amount
        for _, customer, amount, state, _ in runs.ORDERS
        if (country is None or countries[customer] == country)
        and (status is None or state == status)
    ]


async def test_a_query_tables_total_is_each_metric_over_everything(as_owner, ws, agent):
    await _average(as_owner, ws)
    widget = {
        "id": "c",
        "type": "table",
        "title": "C",
        "query": {"model": "sales", "metrics": ["average"], "dimensions": ["country"]},
        "totals": True,
    }
    await _publish(as_owner, ws, dashboard(widget))

    event = await run(as_owner, ws, "c")

    # The average of all orders, not of the countries' averages.
    assert float(event["table"]["totals"]["average"]) == pytest.approx(fmean(_amounts()))
    assert "country" not in event["table"]["totals"]


def pivot(**more) -> dict:
    return {
        "id": "p",
        "type": "pivot",
        "title": "P",
        "query": {
            "model": "sales",
            "metrics": ["average"],
            "dimensions": ["country", "status"],
        },
        "across": ["status"],
        **more,
    }


async def test_a_pivot_lays_out_its_cells_and_totals(as_owner, ws, agent):
    await _average(as_owner, ws)
    await _publish(as_owner, ws, dashboard(pivot(row_totals=True, column_totals=True)))

    event = await run(as_owner, ws, "p")

    grid = event["pivot"]
    assert event["chart"]["type"] == "pivot"
    assert (grid["rows"], grid["across"], grid["values"]) == (["country"], ["status"], ["average"])
    assert grid["columns"] == [["paid"], ["test"]]
    assert [line["keys"] for line in grid["lines"]] == [["DE"], ["NL"]]
    for line in grid["lines"]:
        [country] = line["keys"]
        for [status], cell in zip(grid["columns"], line["cells"], strict=True):
            amounts = _amounts(country, status)
            assert (cell is None) == (not amounts)
            if amounts:
                assert float(cell[0]) == pytest.approx(fmean(amounts))
        assert float(line["total"][0]) == pytest.approx(fmean(_amounts(country)))
    for [status], cell in zip(grid["columns"], grid["totals"]["cells"], strict=True):
        assert float(cell[0]) == pytest.approx(fmean(_amounts(status=status)))
    assert float(grid["totals"]["total"][0]) == pytest.approx(fmean(_amounts()))
    # The rows are the cells alone, for a table of them and a download.
    assert names(event) == ["country", "status", "average"]
    assert len(event["rows"]["data"]) == 3


async def test_a_pivot_totals_each_group_of_its_rows(as_owner, ws, agent):
    widget = {
        "id": "p",
        "type": "pivot",
        "title": "P",
        "sql": "SELECT * FROM (VALUES ('n', 'a', 'jan', 1), ('n', 'b', 'feb', 2), "
        "('s', 'c', 'jan', 4), (NULL, 'd', 'jan', 8)) t(\"re gion\", store, m, q)",
        "columns": {"rows": ["re gion", "store"], "across": ["m"], "values": {"q": "sum"}},
        "row_totals": True,
        "subtotals": True,
    }
    await _publish(as_owner, ws, dashboard(widget))

    grid = (await run(as_owner, ws, "p"))["pivot"]

    assert grid["columns"] == [["feb"], ["jan"]]
    assert [(line["keys"], int(line["total"][0])) for line in grid["lines"]] == [
        (["n", "a"], 1),
        (["n", "b"], 2),
        (["n"], 3),
        (["s", "c"], 4),
        (["s"], 4),
        ([None, "d"], 8),
        ([None], 8),
    ]
    assert grid["totals"] is None


async def test_a_pivot_cuts_its_columns_and_rows_and_totals_everything(as_owner, ws, agent):
    widget = {
        "id": "p",
        "type": "pivot",
        "title": "P",
        "sql": "SELECT r, c, 1 AS n FROM range(300) a(r), range(250) b(c)",
        "columns": {"rows": ["r"], "across": ["c"], "values": {"n": "sum"}},
        "row_totals": True,
        "column_totals": True,
    }
    await _publish(as_owner, ws, dashboard(widget))

    event = await run(as_owner, ws, "p")

    grid = event["pivot"]
    # 200 columns at most, and 20,000 cells: 100 rows of 200.
    assert (len(grid["columns"]), len(grid["lines"])) == (200, 100)
    assert int(grid["lines"][0]["total"][0]) == 250
    assert int(grid["totals"]["total"][0]) == 75_000
    assert event["rows"]["truncated"] is True
    assert event["warnings"] == [
        "Showing the first 200 of 250 columns across; a pivot draws at most 200 cells to a row.",
        "Showing the first 100 of 300 rows.",
    ]


async def test_a_pivot_with_no_rows_is_empty(as_owner, ws, agent):
    widget = {
        "id": "p",
        "type": "pivot",
        "title": "P",
        "sql": "SELECT 1 AS r, 2 AS c, 3 AS n WHERE false",
        "columns": {"rows": ["r"], "across": ["c"], "values": {"n": "sum"}},
        "row_totals": True,
        "column_totals": True,
    }
    await _publish(as_owner, ws, dashboard(widget))

    assert (await run(as_owner, ws, "p"))["state"] == "empty"
