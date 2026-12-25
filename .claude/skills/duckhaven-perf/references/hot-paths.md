# Where the time and memory go

Facts measured on DuckHaven before, so you start from them instead of rediscovering them.
Each was true when measured; the code moves. Confirm the line still exists and re-measure
before building on a number. Read `benchmarks/perf/LEDGER.md` too: it is newer than this file.

## Contents

- [One statement, end to end](#one-statement-end-to-end)
- [Open candidates](#open-candidates)
- [Already done](#already-done-do-not-redo)
- [Looked plausible, was not](#looked-plausible-was-not)

## One statement, end to end

1. API `routers/sql_sessions.py`: auth, grants, SQL guard and classify (sqlglot), rows in
   `queries` / `sql_sessions`, dispatch over the agent websocket.
2. Agent `control/channel.py`: admission (`executor/admission.py`), EXPLAIN-based memory
   estimate (`executor/estimator.py`), then `executor/runner.py:_run_statement_once` on a
   thread pool.
3. Agent writes the result as Parquet; small results ride back inside `QUERY_DONE`, larger
   ones are fetched from the agent's result server.
4. API `services/query.py` decodes a page (`decode_parquet_page`) and answers.

Database access from the API was the largest share of per-statement CPU when measured
(about 70% at ~25 queries and ~14 transactions per statement; later cut to 14 statements
and 5 transactions). OpenTelemetry was about 6 ms and `pool_pre_ping` about 3 ms per
statement on a slow clock. `sqlglot` was about 2%. So count round trips before optimising
Python.

A one-shot query or a session open creates a new DuckDB database. Loading extensions was
~500 ms of it, almost all signature verification hashing the files; the warm connection
pool (`executor/warm_connections.py`) hides it at the cost of ~12 MiB.

## Open candidates

Each needs its cost measured first; none is a promise.

| Area | What | Catch |
|---|---|---|
| API | `metrics.py` `PrometheusMiddleware` is a `BaseHTTPMiddleware`; the other middlewares are plain ASGI | Measure per request; keep metric names and labels identical |
| API | `pool_pre_ping` costs one round trip per checkout; fewer checkouts per request helps without touching it | Pre-ping is what survives a Postgres failover. Removing it is the user's call |
| API ↔ agent | ACK and PROGRESS frames are applied in order before `QUERY_DONE` on the socket loop (~8 ms) | Moving them changes when the queue-wait histogram is sampled |
| Agent | `compute/docker_engine.py` sets `mem_limit` but no swap limit, so an agent can swap; a wide CTAS ran 2.5x slower | A hard limit turns slow into OOM-killed |
| Agent | Threads above the core count made cold reads much faster behind 30 ms of storage latency (issue #349) and warm ones slower | The warm penalty was Docker's CPU quota; `pids_limit` bounds sessions × threads |
| Agent | Agent writes under DuckDB 2.0: wide CTAS was very slow and noisy at SF10 once | Never re-measured in isolation |
| Storage | Staged upload files are not deleted | Efficiency of disk, not latency |
| Images | Agent image is mostly baked extensions; API image grew in 0.8 to 0.11 | Unloaded extensions cost disk and pull time, not memory |

## Already done (do not redo)

- One shared DuckDB and cursor per page decode, inline on the loop for pages of at most
  200 rows (`INLINE_DECODE_MAX_ROWS`); a thread hop for tiny pages cost more than it saved.
- Fewer database round trips per statement; FastAPI's built-in telemetry auto-configure off
  (it exported every span twice); no ASGI send/receive spans.
- Warm connection pool, with the refill thread pinned to one CPU so signature hashing does
  not throttle the running query.
- On-demand catalog attach: open cost is flat in the number of catalogs.
- `httpfs_connection_caching = true` (without it, bursts exhaust the port range).
- Skipping an unchanged `SET memory_limit`; reading the result schema before writing the
  result (DuckDB 2.0 re-binds the query on a late `rel.types`: 6 to 44 ms).
- System catalog's `postgres` extension loaded on first use, not on every session open.

## Looked plausible, was not

- `rows_scanned` is not a performance signal: on 1.5 it is rows × min(threads, row groups).
- Giving reads more memory did not close the warm gap to DuckDB 2.0's own engine change.
- A `SET async_threads=1` sounds cheap but trades away 2.0's remote read concurrency.
