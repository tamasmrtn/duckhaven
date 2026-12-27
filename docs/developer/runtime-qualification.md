# Runtime qualification

A [runtime](../compute/runtimes.md) is one DuckDB line baked into an agent image. The agent runs on every runtime
from the same source, so each new DuckDB line has to be *qualified*: shown to work with DuckHaven, and its differences
recorded. This page is the checklist for that, and the record of each runtime's results.

Run it when adding a runtime, when moving a non-default runtime's pin (`agent/runtimes/<id>.in`) to another build,
and before promoting a runtime from beta. A pre-release build is not the same as its release. Between two alphas of
DuckDB 2.0, a benchmark conclusion reversed completely, so results never carry over from one build to the next.

## Checklist

1. **Pin and build.** Put the exact DuckDB in `agent/runtimes/<id>.in` and run `make runtimes-lock`. Add the runtime
   to `shared/src/duckhaven_shared/runtimes.py`. `make build-agent RUNTIME=<id>` fails unless the image is on the
   right DuckDB line and every extension in the manifest loads, which also proves the extensions are published for
   that exact build.
2. **Agent unit tests on the line.** `make test-agent-runtime RUNTIME=<id>`. These use a real engine for the sandbox,
   profiling, `EXPLAIN` estimates, statement classification and result materialization.
3. **Agent integration tests on the line.** Against Polaris, the object store and DuckLake:
   `make test-agent-runtime RUNTIME=<id> AGENT_TESTS=agent/tests/integration PYTEST_ARGS="-m integration"`.
   `test_function_inventory.py` fails on any function the new build or its extensions add until it is either denied
   or added to the reviewed list.
4. **The sandbox locks.** A capability probe of the image must report `sandbox: verified`. The allowed-settings list
   is derived per engine, but any setting a new extension changes while the lock is on still has to be allowed by
   name.
5. **DuckLake formats.** Measure which format the runtime creates a catalog in and which formats it opens without
   migrating. Record them as `ducklake_format` and `ducklake_formats`. It must open `DUCKLAKE_CREATE_FORMAT`, which
   every new catalog is created in, and accept it as `DUCKLAKE_VERSION` if it creates another by default. Check that
   DuckHaven's own SQL against the `ducklake_*` tables (`api/.../catalog_backends/ducklake.py`, `agent/.../runner.py`)
   still reads a catalog in the new format.
6. **Across runtimes.** `make test-runtime-compat` covers six checks against the default runtime, and takes every
   runtime still served, since they share catalogs for as long as they are:
   - Iceberg tables written by either runtime read on the other.
   - A table either runtime creates, changes and deletes from is read and changed further by the other, on Iceberg
     and on DuckLake, including DuckLake's inlined rows and DuckHaven's maintenance statements.
   - A DuckLake catalog either runtime creates the way DuckHaven does is read and written by both, and stays in
     `DUCKLAKE_CREATE_FORMAT`.
   - The format each runtime gives a catalog when it is told none, and whether the other opens it, match the manifest.
   - Result pages written on the new runtime decode on the default one.
   - Result pages written on the default runtime decode on the new one.

   This also runs nightly.
7. **End to end with the image.** Run an agent from the image against a live stack. It should report the runtime,
   serve an explicitly targeted query, open a SQL session, and be skipped by auto-pick while in beta.
8. **Benchmark** it against the default runtime (`benchmarks/tpch`), on the release build.
9. **API unit tests on the line.** `make test-agent-runtime RUNTIME=<id> AGENT_TESTS=api/tests/unit`, whose virtualenv
   has every package. The API parses SQL with the default runtime's DuckDB, so they show what the gates, the result
   cache and describe would do once this line is the default. Compare three things between the lines by hand as well,
   since a test can only hold what someone thought of: which statements parse and the type each gets, the stability
   label of every function (`duckdb_functions()`), and how many threads a connection keeps.
10. **SQL that changes.** Run the same statements on both lines and record each difference on the
    [Runtimes](../compute/runtimes.md) page. Extend or replace `scripts/duckdb2-sql-check.py` for the ones that stored
    SQL can hit.

## Changing the default runtime

The default runtime is the one the API itself runs and auto-provisioned compute runs. Moving
it is a release, not a setting. Do it only once the new runtime has passed every check above **on its release
build**, including the benchmark. For a new line `N` replacing `O`:

1. Move `uv.lock` to line `N`. Change the `duckdb` pin in both `api/pyproject.toml` and `agent/pyproject.toml`, then
   run `uv lock`. The API parses SQL and decodes result pages with this DuckDB, so it moves too.
2. Give `O` its own pin: `agent/runtimes/O.in` with its exact version, then `make runtimes-lock`. Remove `N.in` and
   `N.txt`, since `N` now comes from the lock.
3. In `shared/src/duckhaven_shared/runtimes.py`, set `DEFAULT_RUNTIME_ID = "N"` and make `N` `ga`. Keep `O` `ga` while
   it is supported, or mark it `deprecated`.
4. Change the defaults that name the runtime: `DEFAULT_RUNTIME` in `deploy/docker-compose.yml` and
   `deploy/docker-compose.ha.yml`, `default_runtime` and `agent_runtimes` in Terraform, and the `-duckdbN` e2e tag in
   `.github/workflows/ci.yml`. `tests/deploy/test_compose_runtimes.py` fails until they agree with the manifest. Keep
   `O` in `agent_runtimes` while it is served: elastic agents created on it stay on it.
5. Leave `DUCKLAKE_CREATE_FORMAT` at a format every runtime still served opens, so `O` agents keep working on new
   catalogs. Raise it only once the last runtime that can't open the newer format is retired. Existing catalogs keep
   their format, since nothing migrates them.
6. Keep the agent's base image on a Python that has wheels for every runtime still built. DuckDB 1.5 has none for Python
   3.15, so the image stays on 3.14 while 1.5 is built, which a Dependabot digest bump can break.
7. In the release notes, say that the unsuffixed `:latest` and `:X.Y.Z` agent tags now mean `N`. That affects
   anything that still pulls them.

## Deprecating and retiring a runtime

Mark a runtime `deprecated` some time after upstream stops supporting its line, and `retired` one DuckHaven minor
release later, so an agent still running it is refused with that reason. Remove it from the manifest in the release
after.

When 1.5 is retired, also raise `DUCKLAKE_CREATE_FORMAT`, remove `agent/runtimes/1.5.*`, and lift the Python 3.14 limit
on the base image.

## DuckDB 2.0

Qualified on 2026-12-01 against the release `v2.0.1` (PyPI `duckdb==2.0.1`, source `8d78114e90`), except for the
benchmark, which was run on `v2.0.0`. It is the default runtime.

| Check | Result |
|---|---|
| Build | Every extension loads (`httpfs`, `azure`, `iceberg`, `ducklake`, `postgres`). Image 402 MB against 350 MB for 1.5. |
| Unit tests | All pass. |
| Integration tests | All pass. The two replaced-vended-secret tests skip: 2.0 has no such secret, see *vended credentials* below. Every function 2.0.1 adds is denied or reviewed. |
| Sandbox | `verified`. With the lock on, a statement can't set `lambda_syntax`, `error_on_division_by_zero`, `enable_legacy_parser` or `allow_extension_repositories`, although `duckdb_settings()` lists only the last of them on 2.0.1. |
| DuckLake | Creates format `1.1`, opens `1.0` and `1.1`. It opens and writes a 1.0 catalog without migrating it. 1.5 cannot open a 1.1 catalog, so the API sends the format to create a catalog in (`1.0`) and the agent attaches with `DUCKLAKE_VERSION '1.0'`. That option changes nothing on a 1.0 catalog and is refused, also changing nothing, on a 1.1 one. 1.5 refuses the option itself, so the agent leaves it out there. An agent that doesn't report `ducklake_create_format` would ignore the format, so a 2.0 one may not create a catalog. DuckHaven's metadata SQL reads 1.1 unchanged: the format adds columns and a table, and renames columns only in the inlined-data tables, which DuckHaven never reads directly. |
| Across runtimes | All pass. Each runtime reads and changes what the other wrote, on Iceberg and on a 1.0 DuckLake catalog. 2.0 inlines the rows of a small `MERGE`, which 1.5 writes to a file. |
| End to end | All pass. The agent reports runtime `2.0`, engine `v2.0.1` and sandbox `verified`, serves a query that names it, and holds a SQL session. While it was in beta, auto-pick sent five queries and a session to the 1.5 agent beside it. |
| Benchmark | Run on `v2.0.0` and not repeated on `v2.0.1`: TPC-H SF10 against 1.5.6, on an agent with 6 CPUs and 12 GiB. First reads 9% (Iceberg) and 24% (DuckLake) faster. Repeat reads equal on Iceberg, 9% faster on DuckLake. `CREATE TABLE AS` 14-26% faster, except a wide multi-join one on DuckLake, which took 85% longer because 2.0 spills at a memory limit where 1.5 doesn't. It needed about 1 GiB more. Iceberg deletes 7-12 times faster, narrow Iceberg inserts 30% slower, DuckLake DML equal. In a burst of 22 queries, 7 of 198 ran out of memory against 1 of 198. |

Differences the agent absorbs, so they need no action from users:

- **Profiling moved to `tracked_metrics` with glob patterns, and the profile is regrouped.** Both are detected, and
  the profile is mapped back to the 1.5 shape.
- **`custom_profiling_settings` is gone.** A fixed allowed-settings list would have left the sandbox unlocked, so the
  list is derived from the engine.
- **`ducklake` sets `current_transaction_invalidation_policy` around every statement.** Left locked, every DuckLake
  query fails as an aborted transaction, so it is allowed.
- **A `SELECT`'s runtime error surfaces when its rows are fetched, not when it runs.** The agent drains a script's
  final result.
- **Nested schemas change the missing-catalog error.** 2.0 reads `other.main.t` with no catalog `other` as schema
  `other.main`, and reports that schema missing. With an Iceberg or DuckLake 1.0 catalog current, 2.0.1 reports that
  the current catalog has no nested schemas instead. The agent reads the catalog from every form, so a view over a
  catalog the statement doesn't name is still attached on demand.
- **Every `PRAGMA` is typed `PRAGMA`.** 1.5 types the row-returning ones as `SELECT`. The API admits only those, so
  the agent materializes any `PRAGMA` it receives.
- **A connection refuses a concurrent call** with `ResourceInUseException`, where 1.5 waited. The agent runs one
  statement at a time per connection, and `interrupt()` still works from another thread.

Differences the API absorbs, because it parses SQL with the default runtime's DuckDB:

- **A `PIVOT` without an `IN` list is one `MULTI` statement**, where 1.5 expands it into a `CREATE` and the query. The
  API judges it by its text, as a query that writes. `COPY`, `EXPLAIN` and writes that pivot are `MULTI` too, and are
  refused as on 1.5.
- **Every `PRAGMA` is typed `PRAGMA`**, and so are `IMPORT DATABASE` and `COPY FROM DATABASE`. The API admits a `PRAGMA`
  by name: `version`, `table_info`, `database_list` and `show_tables`. On 1.5 a one-shot query may run any
  row-returning one, such as `PRAGMA storage_info`.
- **Some statements have no type.** `.type` raises for `CONNECT` and `UPDATE EXTENSIONS`. They are refused.
- **2.0.1 labels every function of a `TIMESTAMP WITH TIME ZONE` as consistent only within a query**, including one form
  of `+` and `date_trunc`. The result cache ignores that label where only the time zone is behind it, and a test fails
  when a new build labels another function.
- **A default connection keeps 39 threads on 8 cores**, where 1.5 keeps 7. The API opens its own with one thread of
  each kind.

The API parses with 2.0, so SQL only 2.0 understands passes its checks and fails on a 1.5 agent.

Differences users see are listed on the [Runtimes](../compute/runtimes.md#sql-on-duckdb-20) page.

Known limits:

- **A connection costs 29 threads, so the cap is low.** A 2.0 connection keeps an async I/O pool of four threads per
  core on top of its workers. Under the 512-thread limit a 6-core 2.0 agent holds 9 connections (1.5 holds 89), and a
  24-core one holds 2. Opens run one at a time. Shrinking an idle session's pool between statements would raise the
  cap, at about 5 ms of `SET` per statement; measured 2026-11-07, `SET async_threads` takes 1-3 ms.
- **Vended credentials are not exposed as a DuckDB secret.** On 1.5 the `iceberg` extension registers the storage
  credentials Polaris vends as an S3 secret. On 2.0 it keeps them internal, so a direct read of a table's files
  needs another secret. The catalog-scoped fallback secret the API sends with every Iceberg catalog serves those
  reads, so the table-health probes work. For an external store that fallback is minted in the background, so the
  first dispatch after the API starts can lack it, and that probe gets a 403.
- **More memory for wide joins.** See the benchmark. A statement that just fits in memory on 1.5 can spill on 2.0.
- **Iceberg views.** 2.0 creates views in an Iceberg catalog, and 1.5 does not see them: its `DROP VIEW IF EXISTS`
  succeeds without dropping one. The API lists them from Polaris, so only reading one depends on the agent.

Checked on 2.0.1 and unchanged from 1.5: `information_schema.columns` still returns a placeholder for an Iceberg table
that the connection has not read, and DuckHaven still has to use `DESCRIBE`. Changed from 1.5: the profile has
row-group counters (`row_groups_scanned`, `total_row_groups_to_scan`), which DuckHaven doesn't show yet. A 2.0 scan of
files reports the rows left after its own filters, where 1.5 reports the relation's rows once per thread. So on 2.0
the profile view shows no rows read for it and flags no scan blow-up. It divides only the 1.5 figure, and tells the
two apart by the scan's name: 2.0 names every scan `TABLE_SCAN`.
