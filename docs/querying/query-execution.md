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

- **`auto` (default)** — the agent runs `EXPLAIN` and estimates a query's peak memory from the optimizer's plan, then
  reserves a proportional "T-shirt" slice; cheap queries pack in, heavy ones queue. This applies to one-shot queries
  **and** to statements run inside a [SQL session](sql-sessions.md#pinning-lifetime-and-failure) — a session grows to
  fit each statement and shrinks back between them, rather than holding one size for its whole life.
- **Static slot ladders** — a fixed weighted split (`single`, `equal_2`, `decaying_2`, `decaying_3`). Slots are fixed,
  so a session under a static profile holds its whole slot for its lifetime.

The profile applies per agent and can be changed while it runs, with a
[control command](../reference/sql-support.md#concurrency-control-command). See
[Scaling compute](../compute/scaling.md#how-one-agent-shares-its-memory).

### What a query is actually given

A reservation has two parts, and they answer different questions.

**Required memory** is what the query must have to finish — the estimate above, snapped to a bucket. It is what the
admission gate blocks on, and it is never taken away once granted. The sum of every running query's required
memory always stays inside the agent's budget; that is the guarantee that stops the agent being OOM-killed.

Required memory is **capped** (`SESSION_MAX_BUCKET_FRACTION`, a third of the budget by default), and the cap is about
concurrency rather than safety. An estimate is a guess made before the query runs, and cardinality estimates are
routinely out by an order of magnitude; letting one claim most of the budget means everything else queues behind a
number that may be wrong. Capping it guarantees at least three statements can run at once. It does not cap what a
query *uses* — elastic memory below still lends it whatever is free — so on an idle agent a heavy query gets the same
memory it always did. It only stops one query's guess from serializing the agent.

Estimates are remembered across sessions, keyed by the query text together with the catalogs and schema it binds
against, so the same query is planned once rather than once per session. Estimating is also bounded: if DuckDB takes
too long to plan a query, the agent stops waiting and sizes it from a default instead. The bound covers planning
only. Opening the connection and attaching the workspace's catalogs comes first and is not counted, because it grows
with the number of catalogs rather than with the query. A plan that was merely slow gives its worker back when it
finishes; one that never finishes keeps it, which costs the agent a little capacity, so every abandoned estimate is
reported as `duckhaven_agent_estimates_abandoned` in [monitoring](../operations/monitoring.md).

#### Learning from what a query actually used

The plan-based estimate is deliberately pessimistic: it assumes every blocking operator in the plan holds its full
estimated row count at once. On a TPC-H run at scale factor 10 that came out **five to eleven times** the memory the
queries really used — one of them reserved 9.8 GB to peak at 875 MB. Because the estimate picks the bucket, and the
bucket decides how many queries fit at once, that overshoot is paid in concurrency by everything else on the agent.

So the agent measures. Once a query has run, its observed peak memory is remembered against the same key as its
estimate, and the next query of that shape is sized from the measurement instead of the plan — the approach SQL Server
calls *memory grant feedback*. A margin is added on top (`GRANT_FEEDBACK_SAFETY_MULTIPLIER`), because a shape covers
every query with that text and not every run sees the same data. If a query spilled to disk, its grant was too small
rather than its peak informative, so the agent remembers the grant and the margin pushes the next run into a larger
bucket; that is the only way a remembered size grows.

Measurements expire on the same schedule as estimates, and any DDL or DML drops them outright — a write changes how
much data the next query of that shape will hold. Only queries that return a result set are measured, so `CREATE
TABLE`/`INSERT` and session commands like `USE` keep their existing sizing. Set `GRANT_FEEDBACK_ENABLED=false` to size
purely from the plan.

!!! note "Sessions that run many statements learn less"
    DuckDB reports peak memory as a high-water mark for the whole connection rather than per statement, so the agent
    can only trust the figure for the first query that runs on a connection. A client that opens a session per query
    — which is where this pathology showed up — measures every one; a long-lived session measures its first statement
    and then relies on what other sessions have already learned.

**Elastic memory** is spare budget *lent* to a query on top of that. DuckDB's memory limit does not only cap operator
memory — it also sizes the cache DuckDB keeps of the Parquet files it has read from object storage. A query sized to
its operators alone has nowhere to keep that cache, so every scan goes back to the object store and re-decompresses
data it has already read. Lending it the agent's idle memory removes that cost, and costs other tenants nothing:
elastic memory is **revocable**, so the moment another query needs those bytes the agent takes them back (the lender
only loses some cache) rather than making the newcomer queue. A query never waits on memory that is only being used
to cache with. Elastic memory belongs to `auto` alone — a static ladder's slot is a fixed contract, which is the reason
to choose one, so it neither grows nor shrinks. On a static profile a query gets exactly its slot's share, and a small
slot on a small agent may be too tight to cache with.

No query can take more than a **fair share** of the lendable memory — the agent's budget divided by the number of live
sessions. Without that bound the first query to ask takes everything free and every session behind it runs on the bare
idle minimum, which is far worse for everyone than an even split. The share is recalculated every time memory is handed
out, so it shrinks as sessions arrive and each holder gives the excess back when its next statement finishes.

### When the agent is full

Sometimes there is not enough memory to go round — twenty concurrent scans over a large table do not fit in a
small agent under any allocation. A query that cannot reach a workable fraction of what it asked for **waits** for room
rather than running in a size it cannot work in, because a query squeezed into the idle minimum spills to disk so hard
that it hurts everything else running beside it. It stops waiting as soon as memory frees up, when its own timeout
would be exceeded, or immediately if nothing else is running (in which case no memory is going to be released and
waiting could only make things slower).

A waiting query **gives its memory back** while it waits, keeping only the idle minimum. That matters more than it
sounds: a query that slept holding a partial allocation would be holding exactly the memory it — and everyone behind
it — was waiting for, and a group of them can end up holding all of it between them while all of them wait. Waiters are
then served **one at a time, in the order they arrived**, so whoever is at the front gets the whole of what is free
rather than every waiter getting a useless slice of it.

Waiting is visible rather than mysterious: every query reports how long it spent waiting for memory in its
[profile](query-profiles.md), so a query that was slow because the agent was busy is distinguishable from one that was
slow because it was expensive, and `duckhaven_agent_growth_waiting` in [monitoring](../operations/monitoring.md) shows
how many are waiting at any moment. `STATEMENT_ADMISSION_WAIT_S` bounds the wait; setting it to `0` makes every query
run at once, at whatever size is free.

**Threads** are separate from both, and work the same way under **every** profile: each statement is given the agent's
full core count. Neither the `auto` estimator's buckets nor a static ladder's weights touch it — they divide memory. The
container's CPU quota is the real limit on how much CPU an agent can use, and the operating system shares it out
between concurrent queries, so handing one query fewer threads than the agent has cores only makes that query slower
without leaving anything extra for anyone else.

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
    holding cache never blocks another query — see above.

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
A scheduled run takes the exact same path described above — same allowlist, same
agent dispatch, same admission control — with two differences: there is no waiting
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
execution profile — see [Read query profiles](query-profiles.md). Queries can be cancelled mid-flight, and a
wall-clock timeout is enforced agent-side.

[whole-results]: ../reference/rest-api/queries.md#whole-results-as-arrow-or-parquet

### Column types

A finished query reports its **column types** alongside its rows, so a client never has to guess them from the values.
The agent reads the types off the DuckDB result before writing the Parquet file, and reports them with the completion —
which means they are available from the query's status as soon as it is done, without fetching a page. Both
`GET /api/queries/{query_id}` and `GET /api/queries/{query_id}/rows` carry them as `column_schema`, a list of
`{"name": …, "type": …}` entries.

The `type` is spelled exactly the way DuckDB itself prints a logical type — the same string
[`DESCRIBE`](../reference/sql-support.md) returns. That spelling is self-describing and complete, including
parameterized and nested types such as `DECIMAL(38,10)`, `STRUCT(a INTEGER, b VARCHAR)`, `ENUM('e', 'f')` and
`INTEGER[2]`, so a client can map a column without a second lookup.

Capturing the types *before* materialization matters, because the result file does not preserve all of them: `ENUM`
and `BIT` become `VARCHAR`, a fixed-size `INTEGER[2]` becomes a variable-length `INTEGER[]`, and `HUGEINT` and
`UHUGEINT` are stored as `DECIMAL(38,0)`. Reading the types back out of the result file would therefore report the
file's types rather than the query's.

`HUGEINT` matters more than it sounds: `sum()` over a `BIGINT` column returns one, so most large aggregates are
`HUGEINT`. Parquet has no 128-bit integer, and DuckDB's writer would otherwise round these values through `DOUBLE`,
losing every digit past the sixteenth. The agent writes them as `DECIMAL(38,0)` instead, at any depth in a list, struct
or map, so every value up to 38 digits arrives exact. A value with more digits than that cannot be stored exactly, so
the query fails and says so rather than return a rounded number; cast that column to `VARCHAR` to get it as text. The
[result cache](result-cache.md) never serves a result from an agent that rounds these values in place of one that
does not.

!!! note "Exact values in JSON"
    Row values are JSON, so a `DECIMAL`, `BIGINT`, `UBIGINT`, `HUGEINT` or `UHUGEINT` value is sent as a string: a JSON
    number cannot hold them exactly. Read the column's `column_schema` type to convert it, as described in
    [Result values](../reference/rest-api/queries.md#result-values). `column_schema` is `null` for
    statements that produce no result grid (DDL and DML), and when the agent did not report the types.

## Related

- [Agents](../compute/agents.md) — the compute a query is dispatched to.
- [SQL sessions](sql-sessions.md) — the persistent-connection path for external tools.
- [Result cache](result-cache.md) — when a repeated query is answered without running.
- [Read query profiles](query-profiles.md) — reading what a run actually did.
- [Scaling compute](../compute/scaling.md) — sizing and concurrency profiles.
