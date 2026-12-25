---
type: concept
---

# Query execution

A query is checked by the API, sent to an agent, waits until the agent has memory to start it, runs, and is kept as a
result file read a page at a time.

!!! info "Availability"
    Every deployment and catalog kind, with nothing to turn on.

This page follows that path through the control plane and an [agent](../compute/agents.md), and what decides how long
each step takes.

## Lifecycle

1. The browser submits SQL plus a chosen agent to the control plane.
2. The API checks workspace membership, checks the SQL against the [allowlist](../reference/sql-support.md) by parsing
   it, checks [grants](../access/scoped-access.md) where a catalog is scoped, and confirms the agent is connected and
   can serve the workspace's catalogs.
3. The API dispatches the query over the agent's WebSocket.
4. The agent **admits** the query (sizing memory, queueing if needed), executes it, materializes the result to Parquet,
   and reports back.
5. The browser polls for status, then pages result rows on demand.

## Which catalogs a query attaches

A workspace can bind many [catalogs](../data/catalogs.md), but a query only attaches the ones it can use: the catalogs
its SQL names, plus the active catalog for unqualified names. Attaching is not free: each DuckLake catalog costs about
60 ms and holds a Postgres connection open while the query runs, so attaching all 32 DuckLake catalogs of a workspace
would take two seconds before `SELECT 1` could start. Because a query attaches only what it uses, its cost depends on
the catalogs it reads, not on how many the workspace has.

How the control plane decides:

- **Any catalog name in the SQL counts.** The control plane looks for each catalog's name anywhere in the statement,
  including inside strings and quoted identifiers, so `USE sales`, `SELECT * FROM lake.snapshots()` and
  `iceberg_snapshots('raw.analytics.events')` all attach the catalog they mention. A word that
  only happens to match a catalog's name attaches it needlessly; that costs time, never correctness.
- **Listing statements attach everything.** `information_schema`, `pg_catalog`, the `duckdb_*()` functions, `SHOW` and
  the listing `PRAGMA`s describe every attached catalog, so they still attach the whole workspace and list all of it.
- **Views and macros are attached when DuckDB finds them.** A view in one catalog can read another catalog that the
  query never names. When that happens, the agent asks the control plane for the missing catalog, attaches it, and runs
  the statement again. The control plane only hands over a catalog bound to the query's workspace. For a catalog in
  [scoped](../access/scoped-access.md) mode, it also requires that whoever runs the query can read **the
  whole catalog**, because the agent cannot say which table the view reads.

!!! note "Scripts must name the catalogs their views read"
    The retry only applies to a single statement. In a multi-statement script, the earlier statements have already run
    when a later one fails, so the script fails instead. Name the catalog somewhere in the script (a comment is
    enough), or run the statement on its own.

[SQL sessions](sql-sessions.md#lifecycle) attach the same way, one statement at a time. An agent that does not
advertise support for attaching on demand gets every catalog of the workspace attached.

## Admission control and concurrency

Each agent runs queries under admission control so it never oversubscribes memory and gets OOM-killed. The agent's
memory budget is cgroup-aware (it respects a container/pod limit). Capacity is sized one of two ways:

- **`auto` (default)**: the agent runs `EXPLAIN` and estimates a query's peak memory from the optimizer's plan, then
  reserves a proportional "T-shirt" slice; cheap queries pack in, heavy ones queue. This applies to one-shot queries
  and to statements run inside a [SQL session](sql-sessions.md#pinning-lifetime-and-failure): a session grows to
  fit each statement and shrinks back between them, rather than holding one size for its whole life.
- **Static slot ladders**: a fixed weighted split (`single`, `equal_2`, `decaying_2`, `decaying_3`). Slots are fixed,
  so a session under a static profile holds its whole slot for its lifetime.

The profile applies per agent and can be changed while it runs, with a
[control command](../reference/sql-support.md#concurrency-control-command). See
[Scaling compute](../compute/scaling.md#how-one-agent-shares-its-memory).

### What a query is actually given

A reservation has two parts.

**Required memory** is what the query must have to finish: the estimate above, snapped to a bucket. Admission waits for
it, and once granted it is never taken back. The running queries' required memory always fits inside the agent's
budget, which is what keeps the agent from being OOM-killed.

Required memory is capped at `SESSION_MAX_BUCKET_FRACTION` of the budget, a third by default, so at least three
statements can run at once. The cap does not limit what a query uses: elastic memory, below, still lends it whatever is
free, so on an idle agent a heavy query can use all the memory that is free.

Estimates are remembered across sessions, keyed by the query text and the catalogs and schema it binds against, so the
same query is planned once. If DuckDB takes too long to plan a query, the agent sizes it from a default instead. That
bound covers planning only, not opening the connection and attaching the catalogs. A plan that never finishes keeps a
worker busy; every abandoned estimate counts in `duckhaven_agent_estimates_abandoned` in
[monitoring](../operations/monitoring.md).

#### Learning from what a query actually used

The plan's estimate assumes every blocking operator holds its whole estimated row count at once, so it overshoots: on a
TPC-H run at scale factor 10 it reserved five to eleven times the memory the queries used. Once a query has run, the
next query of the same shape is sized from its measured peak memory, plus a margin of
`GRANT_FEEDBACK_SAFETY_MULTIPLIER`. A query that spilled to disk sizes the next run from its grant instead, and the
margin moves that run to a larger bucket.

Measurements expire with the estimates, and any DDL or DML drops them. Only statements that return a result set are
measured, so `CREATE TABLE`, `INSERT` and `USE` keep their sizing. `GRANT_FEEDBACK_ENABLED=false` sizes from the plan
alone.

!!! note "Sessions that run many statements learn less"
    DuckDB reports peak memory for a whole connection, so only the first statement on a connection is measured. A
    client that opens a session per query measures every one; a long-lived session measures its first statement, then
    uses what other sessions have learned.

**Elastic memory**, under the `auto` profile only, lends a query the agent's idle memory on top of its required memory.
DuckDB uses it to cache the Parquet files it has read from object storage, so a scan does not fetch and decompress the
same data again. It is revocable: when another query needs the bytes, the agent takes them back, so no query waits on
memory used only for caching. A static ladder's slot neither grows nor shrinks, and a small slot on a small agent may be
too tight to cache with.

No query borrows more than a **fair share**: the lendable memory divided by the number of live sessions. The share is
recalculated each time memory is handed out, so it shrinks as sessions arrive, and each holder gives the excess back
when its next statement finishes.

#### Writes on DuckDB 2.0 {#write-memory}

A statement that writes data on a [DuckDB 2.0](../compute/runtimes.md) agent requires at least 450 MiB of memory for
each of the agent's cores (`WRITE_MEMORY_PER_THREAD_BYTES`), and waits for all of it. That covers `INSERT`, `UPDATE`,
`MERGE`, `COPY` and `CREATE TABLE … AS`, but not `DELETE`. DuckDB 2.0 holds a large block of rows in each thread while
it writes, and fails out of memory when it has less.

- **Where a third of the budget is already that much**, such as a 4-core agent with 8 GB, writes are sized like any
  other statement.
- **On a smaller agent, fewer writes run at once.** A 4-core agent with 4 GB runs two, and a third waits for one to
  finish.
- **On an agent too small to grant the whole amount** (`ELASTIC_CEILING_FRACTION` of the budget is the most), a write
  runs on as many threads as its memory feeds, and takes longer.

DuckDB 1.5 agents size writes like any other statement.

### When the agent is full

A query that cannot get a workable fraction of what it asked for **waits** for room, instead of running so small that it
spills to disk and slows everything beside it. It stops waiting as soon as memory frees up, when its own timeout would
be exceeded, or at once if nothing else is running. While it waits it gives its memory back down to the idle minimum,
and waiters are served **one at a time, in the order they arrived**.

Each query's [profile](query-profiles.md) shows how long it waited for memory, and `duckhaven_agent_growth_waiting` in
[monitoring](../operations/monitoring.md) counts the queries waiting at any moment, so a query slowed by a busy agent
can be told from an expensive one. `STATEMENT_ADMISSION_WAIT_S` bounds the wait; `0` runs every query at once, at
whatever size is free.

**Threads** are not divided under any profile: each statement gets the agent's full core count. The container's CPU
quota is the real limit, and the operating system shares it between concurrent queries.

What bounds threads is the number of **open connections**. Each connection, a held SQL session or a running query,
keeps one fewer DuckDB worker thread than the agent has cores alive for as long as it is open, idle or not. On
[DuckDB 2.0](../compute/runtimes.md) it also keeps an I/O pool of four threads per core (24 on a 6-core agent). Every
thread counts against the container's process limit (the cgroup's `pids.max`). An agent that runs past that limit
crashes and drops every session on it, so admission caps open connections at the limit, less `PIDS_RESERVE` for the
agent's own threads and for connections still opening, divided by the threads each connection keeps. With the default
limit of 512 that is 9 connections on a 6-core DuckDB 2.0 agent, and 89 on a 6-core DuckDB 1.5 agent or 19 on a 24-core
one. The agent logs the cap when it starts. A connection past the cap **waits** in the same queue as one waiting for
memory, and a session open that waits longer than `SESSION_QUEUED_TIMEOUT_S` fails with an error that names the cap. A
container with no process limit, or an agent with one core and no I/O pool, has no cap.

On a DuckDB 2.0 agent, connections also open **one at a time**, so a burst of session opens takes longer to finish than
on 1.5.

A query under the `auto` profile opens its connection to run `EXPLAIN` before it is admitted, so that connection counts
against the cap too. When the cap leaves no room for it, the agent skips the `EXPLAIN`, sizes the query with
`ESTIMATE_FALLBACK_BUCKET` as it does for a query it cannot estimate, and opens the connection once the query is
admitted.

!!! note "Sessions keep their cache between statements"
    A [SQL session](sql-sessions.md) hands its *required* memory back after each statement but keeps its elastic
    grant, so consecutive statements against the same tables do not re-read them from object storage. An idle session
    holding cache never blocks another query; see above.

## Batches of reads

The control plane can send an agent several reads as one **batch**, such as the widgets of a dashboard. The agent
takes one reservation (a session's idle baseline, `SESSION_BASELINE_BYTES`), opens one connection with every catalog
the reads name, and runs them one after another, each sized as a
[session](sql-sessions.md#pinning-lifetime-and-failure) statement is.

Each read stays its own query, with its own status, result and error; one that fails does not stop the rest.
Cancelling a read skips it if it has not started and interrupts it if it has. A read whose worker cannot be stopped
leaves the connection unusable, so the reads after it fail with `batch_aborted` without running; a
[dashboard](dashboards.md) view sends each of them once more on its own. A batch holds one person's reads
only. An agent that does not support batches gets the reads one at a time.

A [dashboard](dashboards.md) view sends its reads as batches.

Measured on one agent, 16 reads from first submitted to last finished:

| Reads | One batch | 16 queries at once | 4 queries at a time |
|---|---|---|---|
| `SELECT n` | 0.36 s | 1.2 to 1.4 s | 1.3 to 1.4 s |
| `count(*)` of an Iceberg table | 1.5 to 2.0 s | 1.4 to 1.7 s | 1.7 to 1.9 s |

When each read does real work, a batch is no faster, since its reads run in turn, but it holds one connection
instead of sixteen.

Each connection is a new DuckDB database that verifies every extension it loads, about half a second of CPU on a
2-vCPU agent, so batching small reads saves the agent more than it saves the reads.

## Scheduled vs. interactive runs

Most queries are **interactive**: a person presses Run, picks the agent, and waits
for rows. A query can also run **unattended** on a cron [schedule](schedule-queries.md).
A scheduled run takes the same path described above (same allowlist, same
agent dispatch, same admission control) with two differences: there is no waiting
user (it is dispatched fire-and-forget; results stream back and are recorded), and
it is tagged `origin="scheduled"` so History can distinguish it from a query someone
ran by hand. A leader-elected loop in the control plane drives schedules, so exactly
one replica dispatches a given due schedule.

## Results and profiles

A read whose tables have not changed since an identical query ran may not run at all: the
[result cache](result-cache.md) answers it from the earlier run's result, and nothing in this page happens for it.

Results are materialized as Parquet **on the executing agent**; the control plane fetches and decodes pages on demand,
so large results are never loaded whole. A client that wants the whole result at once, exactly typed, can read it as an
Arrow stream or as the Parquet file itself instead of JSON pages (see
[Whole results as Arrow or Parquet][whole-results]). After each run the agent captures DuckDB's per-operator
execution profile; see [Read query profiles](query-profiles.md). Queries can be cancelled mid-flight, and a
wall-clock timeout is enforced agent-side.

[whole-results]: ../reference/rest-api/queries.md#whole-results-as-arrow-or-parquet

### Column types

A finished query reports its column types as `column_schema`, a list of `{"name": …, "type": …}` entries, in both
`GET /api/queries/{query_id}` and `GET /api/queries/{query_id}/rows`, as soon as it is done. It is `null` for
statements that produce no result grid (DDL and DML), and when the agent did not report the types.

Each `type` is spelled the way DuckDB prints it, the same string [`DESCRIBE`](../reference/sql-support.md) returns,
parameterized and nested types included: `DECIMAL(38,10)`, `STRUCT(a INTEGER, b VARCHAR)`, `ENUM('e', 'f')`,
`INTEGER[2]`. These are the query's own types. The [Parquet
result](../reference/rest-api/queries.md#whole-results-as-arrow-or-parquet) stores a few differently: `ENUM` and `BIT`
as `VARCHAR`, a fixed-size `INTEGER[2]` as `INTEGER[]`, and `HUGEINT` and `UHUGEINT` as `DECIMAL(38,0)`.

`sum()` over a `BIGINT` column returns a `HUGEINT`, so most large aggregates are one. Every `HUGEINT` and `UHUGEINT`
value of up to 38 digits arrives exact, at any depth in a list, struct or map. A value with more digits fails the query
rather than arrive rounded; cast that column to `VARCHAR` to get it as text.

Values of `DECIMAL` and 64-bit or wider integer types arrive in JSON as strings; see
[Result values](../reference/rest-api/queries.md#result-values).

## Related

- [Agents](../compute/agents.md): the compute a query is dispatched to.
- [SQL sessions](sql-sessions.md): the persistent-connection path for external tools.
- [Result cache](result-cache.md): when a repeated query is answered without running.
- [Read query profiles](query-profiles.md): reading what a run actually did.
- [Scaling compute](../compute/scaling.md): sizing and concurrency profiles.
