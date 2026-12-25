# DuckDB tuning, as it applies to the agent

From the DuckDB 2.0 documentation (read 2026-12-25). Releases before 2.0 and the `1.5`
runtime differ: check the docs for the version you are tuning, and check a setting exists
with `FROM duckdb_settings()` in that agent image.

## Contents

- [Memory and threads](#memory-and-threads)
- [Remote reads](#remote-reads)
- [Caches and connections](#caches-and-connections)
- [Writes and file layout](#writes-and-file-layout)
- [Profiling](#profiling)
- [DuckLake](#ducklake)
- [What the sandbox rules out](#what-the-sandbox-rules-out)

## Memory and threads

- Aim for 1–4 GB per thread; join-heavy work wants 3–4 GB, aggregation 1–2 GB. Many
  threads on a small reservation spill. ([environment](https://duckdb.org/docs/current/guides/performance/environment))
- Defaults are all cores and 80% of RAM. In a container set both from the cgroup limits.
- Some allocations bypass the buffer manager; leave headroom (50–60% of RAM) if the process
  is OOM-killed. ([OOM](https://duckdb.org/docs/current/guides/performance/oom))
- `preserve_insertion_order = false` cuts memory on large reads and writes, but reorders
  results that have no `ORDER BY`. That is user-visible: ask first.
- A query uses at most one thread per row group (122,880 rows).
- `string_agg` and `list` aggregates do not spill.

## Remote reads

Sources: [how to tune](https://duckdb.org/docs/current/guides/performance/how_to_tune_workloads),
[I/O](https://duckdb.org/docs/current/data/io).

- 2.0 reads Parquet asynchronously: a separate `async_threads` pool (default 4 × cores,
  max 256). Tune that and `read_ahead_depth`, not `threads`. On 1.x, and for JSON/CSV,
  more `threads` (2–5 × cores) is the lever.
- Each instance has its own async pool. Every DuckHaven session is an instance, so sessions
  × threads counts against the container's `pids_limit`; admission already models this.
- `http_client_pool_capacity` (2.0) bounds pooled HTTP clients.
- Column pruning and filter pushdown cut bytes; files sorted by the filter column prune more.

## Caches and connections

- External file cache: on by default, per instance, dies with the connection. It honours
  `Cache-Control`. It is shared by all connections of an instance, so never share an
  instance across callers with different storage grants.
- Reusing one connection keeps metadata and file caches. DuckDB is not built for many tiny
  concurrent queries; prepared statements help repeated sub-100 ms queries.
- The Iceberg extension asks the REST catalog about a table again for each transaction.

## Writes and file layout

- Parquet row groups of 100k–1M rows and files of 100 MB–10 GB read well. Fewer row groups
  than threads cannot saturate the link.
- A change to how data is written changes later read times: measure both.

## Profiling

- `EXPLAIN ANALYZE` gives per-operator time; for remote files also request count and bytes.
  Operator times are summed over threads and exceed wall time.
- Metric names: `SELECT * FROM duckdb_available_metrics();`
- DuckHaven already stores each statement's profile: `GET /api/queries/{id}/profile`
  (`latency_ms`, `cpu_time_ms`, `peak_memory_bytes`, `spill_bytes`, `bytes_read`,
  `reserved_memory_bytes`). `cpu_time_ms` is thread time, not CPU. Check
  `reserved_memory_bytes` is equal between arms before comparing times.

## DuckLake

[Data inlining](https://ducklake.select/docs/stable/duckdb/advanced_features/data_inlining)
keeps inserts of at most `DATA_INLINING_ROW_LIMIT` rows (default 10) in the metadata
database, avoiding tiny files; flush with `ducklake_flush_inlined_data`. Every statement
also costs metadata round trips to Postgres (about five were measured).

## What the sandbox rules out

The agent locks DuckDB's configuration before user SQL runs, so a setting must be applied
before the lock or be in the allowed list (`agent/src/agent/config.py`). Do not reach for
`allow_unsigned_extensions`, a disabled lock, or a shared instance to win milliseconds:
each gives up isolation. If one seems worth it, put the numbers and the cost to the user.
