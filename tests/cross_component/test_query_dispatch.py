"""Query dispatch → execution → result retrieval across API + agent.

The full keystone path: the API dispatches over the WS control channel, the
real agent executes against Polaris/object storage, reports QUERY_DONE, and the API
proxies the Parquet result back through ``/queries/{id}/rows``.
"""

from __future__ import annotations

import asyncio

import pytest

pytestmark = pytest.mark.cross_component


async def _run(api_client, workspace: str, agent_id: str, sql: str) -> dict:
    """Submit a query and poll until it reaches a terminal state."""
    created = await api_client.post(
        f"/api/workspaces/{workspace}/queries", json={"sql": sql, "agent_id": agent_id}
    )
    assert created.status_code == 202, created.text
    query_id = created.json()["id"]

    deadline = asyncio.get_event_loop().time() + 60.0
    while asyncio.get_event_loop().time() < deadline:
        body = (await api_client.get(f"/api/queries/{query_id}")).json()
        if body["status"] in ("done", "failed", "cancelled"):
            return body
        await asyncio.sleep(0.5)
    raise AssertionError(f"query {query_id} did not finish in time")


async def test_select_one_roundtrip(api_client, workspace, healthy_agent) -> None:
    body = await _run(api_client, workspace, healthy_agent["id"], "SELECT 1 AS n")
    assert body["status"] == "done", body
    assert body["row_count"] == 1

    rows = (await api_client.get(f"/api/queries/{body['id']}/rows")).json()
    assert rows["columns"] == ["n"]
    assert rows["rows"] == [{"n": 1}]
    assert rows["total"] == 1


async def test_result_schema_crosses_the_agent_boundary(
    api_client, workspace, healthy_agent
) -> None:
    """The `result_schema` field on QUERY_DONE survives a real api↔agent round
    trip, and carries the *query's* types rather than the Parquet file's.

    HUGEINT, ENUM and fixed-size ARRAY are degraded by DuckDB's Parquet writer
    (to DOUBLE, VARCHAR and INTEGER[]), so their surviving here proves the agent
    captured the schema off the relation before materializing it.
    """
    body = await _run(
        api_client,
        workspace,
        healthy_agent["id"],
        "SELECT TIMESTAMPTZ '2026-01-02 03:04:05+00' AS ts, "
        "1.5::DECIMAL(38,10) AS amt, "
        "123456789012345678901::HUGEINT AS h, "
        "'e'::ENUM('e', 'f') AS en, "
        "[1, 2]::INT[2] AS arr, "
        "{'a': 1, 'b': 'x'} AS st",
    )
    assert body["status"] == "done", body
    expected = [
        {"name": "ts", "type": "TIMESTAMP WITH TIME ZONE"},
        {"name": "amt", "type": "DECIMAL(38,10)"},
        {"name": "h", "type": "HUGEINT"},
        {"name": "en", "type": "ENUM('e', 'f')"},
        {"name": "arr", "type": "INTEGER[2]"},
        {"name": "st", "type": "STRUCT(a INTEGER, b VARCHAR)"},
    ]
    # Available from the status response, before any page is fetched.
    assert body["column_schema"] == expected

    rows = (await api_client.get(f"/api/queries/{body['id']}/rows")).json()
    assert rows["column_schema"] == expected
    assert rows["columns"] == [c["name"] for c in expected]


async def test_ddl_reports_no_result_schema(api_client, workspace, healthy_agent) -> None:
    """A statement with no result grid reports no types."""
    body = await _run(
        api_client, workspace, healthy_agent["id"], "CREATE OR REPLACE TEMP TABLE t (x INT)"
    )
    assert body["status"] == "done", body
    assert body["column_schema"] is None
    rows = (await api_client.get(f"/api/queries/{body['id']}/rows")).json()
    assert rows["column_schema"] is None
    assert rows["rows"] == []


async def test_paginate_thousand_rows(api_client, workspace, healthy_agent) -> None:
    """A 1000-row result pages 100 at a time into exactly 10 pages.

    Exercises the real keystone path end to end: the agent materializes 1000 rows
    to Parquet, and each page is fetched as its own row window (row_offset/
    row_limit) the control plane proxies from the agent — never the whole file.
    The concatenated pages must reproduce 0..999 in order, proving correct
    windowing across the cursor boundaries.
    """
    body = await _run(
        api_client,
        workspace,
        healthy_agent["id"],
        "SELECT n FROM range(1000) t(n) ORDER BY n",
    )
    assert body["status"] == "done", body
    assert body["row_count"] == 1000

    query_id = body["id"]
    pages: list[dict] = []
    collected: list[int] = []
    cursor: str | None = None
    while True:
        url = f"/api/queries/{query_id}/rows?limit=100"
        if cursor is not None:
            url += f"&cursor={cursor}"
        page = (await api_client.get(url)).json()
        assert page["columns"] == ["n"]
        assert page["total"] == 1000
        pages.append(page)
        collected.extend(r["n"] for r in page["rows"])
        cursor = page["cursor"]
        if cursor is None:
            break
        assert len(pages) < 20, "cursor never terminated"

    assert len(pages) == 10, f"expected 10 pages, got {len(pages)}"
    assert all(len(p["rows"]) == 100 for p in pages)
    assert pages[-1]["cursor"] is None
    # range() is BIGINT, sent as exact strings (api_version 3).
    assert collected == [str(i) for i in range(1000)]


async def test_sql_metadata_from_live_agent(api_client, workspace, healthy_agent) -> None:
    """The editor's autocomplete dictionary is sourced from the real agent.

    Runs duckdb_functions()/duckdb_keywords()/duckdb_types() end to end and
    asserts the shaped response is non-empty and well-formed.
    """
    resp = await api_client.get(f"/api/workspaces/{workspace}/sql-metadata")
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["functions"], "expected DuckDB functions"
    assert body["keywords"], "expected DuckDB keywords"
    assert body["types"], "expected DuckDB types"

    names = {f["name"] for f in body["functions"]}
    assert {"count", "abs"} <= names
    count = next(f for f in body["functions"] if f["name"] == "count")
    assert count["signature"].startswith("count(")
    assert {k["name"] for k in body["keywords"]} & {"select", "from", "where"}


async def test_table_write_then_read(api_client, workspace, catalog, healthy_agent) -> None:
    agent_id = healthy_agent["id"]
    # Create the table through the control plane (real Polaris DDL).
    created = await api_client.post(
        f"/api/workspaces/{workspace}/catalogs/{catalog}/schemas/analytics/tables",
        json={
            "name": "kv",
            "columns": [
                {"name": "k", "type": "VARCHAR", "nullable": False},
                {"name": "v", "type": "BIGINT", "nullable": True},
            ],
        },
    )
    assert created.status_code == 201, created.text

    # Insert via the agent (a DML query produces no result file).
    insert = await _run(api_client, workspace, agent_id, "INSERT INTO kv VALUES ('a', 1), ('b', 2)")
    assert insert["status"] == "done", insert
    empty = (await api_client.get(f"/api/queries/{insert['id']}/rows")).json()
    assert empty["rows"] == []

    # Read it back through the agent + result proxy.
    select = await _run(api_client, workspace, agent_id, "SELECT k, v FROM kv ORDER BY k")
    assert select["status"] == "done", select
    rows = (await api_client.get(f"/api/queries/{select['id']}/rows")).json()
    assert rows["rows"] == [{"k": "a", "v": "1"}, {"k": "b", "v": "2"}]


async def test_an_agent_without_polaris_settings_reads_a_table(
    api_client, workspace, catalog, healthy_agent, spawn_agent
) -> None:
    """A static agent from the bootstrap snippet has no Polaris settings of its own,
    so it must attach with the block the control plane puts in the dispatch frame.

    The other cross-component agents get the real Polaris address from their
    environment, which is why this went unseen. This one is pointed at a dead
    address, so a read can only succeed through the frame. It reads a *table*: a
    failed attach is only logged, so `SELECT 1` passes either way."""
    created = await api_client.post(
        f"/api/workspaces/{workspace}/catalogs/{catalog}/schemas/analytics/tables",
        json={"name": "vended", "columns": [{"name": "k", "type": "VARCHAR", "nullable": False}]},
    )
    assert created.status_code == 201, created.text
    insert = await _run(
        api_client, workspace, healthy_agent["id"], "INSERT INTO vended VALUES ('a'), ('b')"
    )
    assert insert["status"] == "done", insert

    known = {a["id"] for a in (await api_client.get("/api/agents")).json()}
    spawn_agent({"POLARIS_BASE_URL": "http://127.0.0.1:1"})
    bare_id = None
    deadline = asyncio.get_event_loop().time() + 90.0
    while bare_id is None and asyncio.get_event_loop().time() < deadline:
        for a in (await api_client.get("/api/agents")).json():
            if a["id"] not in known and a["status"] == "healthy" and a.get("capabilities"):
                bare_id = a["id"]
        await asyncio.sleep(0.5)
    assert bare_id is not None, "spawned agent never registered healthy"

    select = await _run(api_client, workspace, bare_id, "SELECT count(*) AS n FROM vended")
    assert select["status"] == "done", select
    rows = (await api_client.get(f"/api/queries/{select['id']}/rows")).json()
    assert rows["rows"] == [{"n": "2"}]
