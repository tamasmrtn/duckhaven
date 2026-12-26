---
type: concept
---

# Runtimes

A **runtime** is the DuckDB an agent runs, together with the extensions baked into its image. Each runtime is one
agent image that DuckHaven builds and tests, named after its DuckDB line: `2.0` is DuckDB 2.0.x with the standard
extensions (`httpfs`, `azure`, `iceberg`, `ducklake`, `postgres`).

!!! info "Availability"
    Every deployment. DuckDB 2.0 is the default; `DEFAULT_RUNTIME` chooses what compute runs when nobody picked one.

| Runtime | Status | Notes |
|---|---|---|
| DuckDB 2.0 | Generally available, the default | Upstream support ends 2027-10-22. See [performance](#performance-on-duckdb-20), [SQL on DuckDB 2.0](#sql-on-duckdb-20) and its [qualification record](../developer/runtime-qualification.md#duckdb-20). |
| DuckDB 1.5 | Generally available | Built, tested and offered for new compute like 2.0. Upstream support ends 2027-03-01. |

To run a deployment on 1.5, see [Stay on DuckDB 1.5](../deployment/updating.md#stay-on-duckdb-15).

Runtimes exist because DuckDB versions are not interchangeable. A new line changes performance (sometimes for the
better and sometimes not, depending on the workload), changes behaviour the agent relies on, and changes what it can
read and write. Pinning the version per agent lets you try a new line on one agent while the rest of the fleet stays
where it is, and roll back by stopping that agent.

## A runtime belongs to compute

The runtime is a property of an agent, not of a workspace or a query. It is chosen for each piece of compute and stays
with it:

- **Elastic compute** runs the runtime it was created with. An admin picks it in **Compute → New compute**; a beta
  runtime has to be acknowledged before the agent is created. A restart keeps it, but picks up the newest build of that
  runtime that the control plane ships, the way a maintenance update would. An agent never moves to a different DuckDB
  line on its own.
- **The default runtime** (`DEFAULT_RUNTIME`) is what compute runs when nobody chose. The elastic pool provisions
  it when work arrives and nothing is up, and the create-compute dialog preselects it.

To run work on a particular runtime, send it to an agent on that runtime. A worksheet, a saved query, or a schedule
that names an elastic agent keeps running on that agent's runtime, because a restart never changes it.

## What gets picked when nobody chooses

Some work doesn't name an agent: a pool run, a background maintenance probe, the assistant, a query sent without an
`agent_id`. If the workspace has a [default compute](elastic-compute.md#a-workspaces-default-compute), that work runs on
it whatever its runtime, except maintenance probes, which ignore it. Otherwise DuckHaven picks a connected agent that
can serve the workspace, and prefers:

1. the default runtime,
2. then other generally available runtimes,
3. then deprecated ones.

An agent on a **beta** runtime is never picked this way. Work reaches it only by naming it, so trying a new DuckDB
line never changes where anyone else's queries run. Making a beta agent a workspace's default is naming it, and moves
that workspace's unnamed work there.

## Lifecycle

| Status | Offered for new compute | Picked automatically | Existing agents |
|---|---|---|---|
| **Beta** | Yes, with an explicit opt-in | Never | Run work that names them |
| **Generally available** | Yes | Yes | Run normally |
| **Deprecated** | No | Yes, after the others | Run normally, flagged in the UI |
| **Retired** | No | No | Refused, and can't be restarted |

A runtime is deprecated some time after upstream DuckDB stops supporting its line. It is retired one DuckHaven
release later, when it stops being built. Its entry stays in that last release so that an agent still running it is
refused with a clear reason rather than an unknown one.

## Which agents are trusted with work

Every agent reports its runtime and its exact DuckDB version when it connects, and work is routed on that report. An
agent is refused work, with the reason shown, when:

- it reports a runtime the control plane doesn't know, or a DuckDB version its runtime doesn't have
  (`runtime_unsupported`);
- it is elastic compute running something other than the runtime it was started as (also `runtime_unsupported`).
  In the elastic pool such an agent is terminated at once, since it would otherwise hold the pool's slot while
  being refused every query;
- its runtime is retired (`runtime_retired`).

An agent built before runtimes existed doesn't report one. It is matched to a runtime by its DuckDB line, so an
existing fleet keeps working through an upgrade.

For a **SQL session**, the agent must also confirm that DuckDB's configuration lock really applied
(`agent_sandbox_unverified` otherwise). A session runs under a relaxed statement policy on the strength of that lock,
and on some DuckDB versions the lock can fail silently. An operator who turned the lock off on purpose
(`SANDBOX_LOCK_CONFIGURATION=false`) is not refused.

Every query and session records the runtime that ran it. History shows it next to the agent's name. The Compute page
shows each agent's runtime and exact DuckDB version, and flags one that is beta, deprecated, or refused work. An
agent's own page also says whether its configuration lock applied.

## Mixing runtimes on the same data

Agents on different runtimes can read and write the same catalogs, with limits:

- **The API parses SQL with DuckDB 2.0**, whatever `DEFAULT_RUNTIME` is. Syntax that only 2.0 understands passes the
  API's checks and fails on a 1.5 agent.
- **A view in an Iceberg catalog exists on 2.0 only.** A 2.0 agent creates it and reads it. On a 1.5 agent it fails with
  `Catalog Error: Table with name … does not exist!`, and `DROP VIEW IF EXISTS` succeeds without dropping it. The
  catalog tree lists the view whichever agents are connected; describing or sampling it needs a 2.0 agent. DuckLake
  views work on both.
- **DuckLake catalog formats move one way.** A DuckLake catalog's metadata format is tied to the `ducklake`
  extension's version. A newer extension can upgrade an older catalog, but the upgrade can't be undone, and an older
  runtime can't open the result. DuckHaven never asks for that upgrade. It also checks, on every dispatch, that the
  agent's runtime opens the catalog's format as-is (`ducklake_format_unsupported` otherwise).
- **New DuckLake catalogs are format `1.0`**, which every runtime opens. Whichever agent attaches a catalog first
  creates it, and DuckHaven tells that agent the format. DuckDB 1.5 creates `1.0` anyway. DuckDB 2.0 would create
  `1.1`, which 1.5 can't open, and features that need `1.1` are therefore not available. A 2.0 agent too old to be
  told the format is refused work in a workspace with a DuckLake catalog that nothing has attached yet, with
  `ducklake_format_unsupported`. Update that agent.
- **A beta runtime may run background checks differently.** Background work only runs on agents the server picks,
  which are never beta, so such a difference doesn't reach you. Each runtime's qualification record lists them.

## Performance on DuckDB 2.0

Measured on TPC-H at scale factor 10 through DuckHaven, result cache off, on an agent with 6 CPUs and 12 GiB. DuckDB
2.0.0 against 1.5.6; not repeated on 2.0.1. Less time is better:

| Workload | Iceberg | DuckLake |
|---|---|---|
| First read of a table on an agent | 9% less time | 24% less |
| Repeat reads | No difference | 9% less |
| `CREATE TABLE … AS SELECT`, narrow table | 26% less | 14% less |
| `CREATE TABLE … AS SELECT`, many joins and columns | 24% less | 85% more, because it ran out of memory and spilled |
| `DELETE` | 7 to 12 times faster | No difference |
| `INSERT`, narrow table | 30% more | No difference |

Single queries differ from the average: of the 22 repeat reads on Iceberg, five took longer on 2.0, three of them 13% to
19% longer, and four took less time.

**Give a 2.0 agent about 1 GiB more memory** if it writes tables from wide joins of many tables. The statement that took
85% longer needed 9 to 10 GiB on 2.0 and 8 to 9 GiB on 1.5 before it stopped spilling to disk. With enough memory both
take the same time. In a burst of 22 queries at once on that 12 GiB agent, 7 of 198 ran out of memory on 2.0 and 1 of
198 on 1.5.

**Writes need more memory on 2.0.** Rewriting 6 million rows on 4 threads needs more than 1.2 GB on 2.0, where 600 MB
is enough on 1.5. A 2.0 agent therefore [reserves memory for each write](../querying/query-execution.md#write-memory),
so a small one runs fewer writes at once.

## Concurrent sessions on DuckDB 2.0

A DuckDB 2.0 connection keeps an I/O thread pool of four threads per core, on top of its worker threads. With the
default process limit of 512 per agent, a 6-core 2.0 agent holds at most 9 connections open (sessions and running
queries together) and the rest wait in the
[admission queue](../querying/query-execution.md#admission-control-and-concurrency). A DuckDB 1.5 agent of the same
size holds 89, so a 1.5 agent suits tools that hold many sessions. The cap shrinks as cores grow, because the I/O pool
grows with them: a 24-core 2.0 agent holds 2. Elastic compute fixes the process limit at 512, so pick fewer cores for a
2.0 agent that must hold many sessions, or add agents.

## SQL on DuckDB 2.0

Some statements behave differently on the two lines:

| On 1.5 | On 2.0 | Write instead |
|---|---|---|
| `list_transform([1, 2], x -> x + 1)` works. | Fails with `Binder Error: Deprecated lambda arrow (->) detected.` | `list_transform([1, 2], lambda x: x + 1)`, which both lines accept. |
| Integer division `7 // 0` and modulo `7 % 0` return `NULL`, and so does an interval divided by 0. | Fail with `Invalid Input Error: Division by zero in expression (7 // 0).` | `TRY(7 // 0)` or `7 // NULLIF(n, 0)`, which return `NULL` on both lines. |
| `'ab' ~ 'a'` is false: `~` and `!~` match the whole text. | True: they match any part of it. | `regexp_full_match('ab', 'a')` or `regexp_matches('ab', 'a')`. |
| `struct_position(row(3, 0, 3), 3)` is 3, the last match. | 1, the first match. | – |
| `avg` of a `DATE` is a `TIMESTAMP`. | A `TIMESTAMP_NS`. | Cast the result to `TIMESTAMP`. |
| An integer literal too large for `HUGEINT` is a `DOUBLE`. | A `BIGNUM`. | Cast the literal to `DOUBLE`. |
| `sqrt(-1)`, `ln(0)`, `acos(2)` and other values outside a function's range fail. | Return `nan` or `inf`. | Filter the values out first. |
| `CREATE VIEW` in an Iceberg catalog fails. | Works when the view's query names every table with its schema. `CREATE OR REPLACE VIEW` and `ALTER VIEW` fail. | `DROP VIEW IF EXISTS` and `CREATE VIEW`, as two statements. |
| A column without an alias can be named `CAST(a AS "DATE")` or `main.list_value(1)`. | `CAST(a AS date)`, `list_value(1)`. | Give the column an alias wherever something refers to it by name. |

On 2.0, `mode` can also pick another of several equally frequent values, and `approx_count_distinct` another estimate.

A view or macro keeps the function that `~` stood for when it was created, so an existing one keeps matching the whole
text. To find the saved queries, worksheets, dashboards, semantic models, views and macros that use these, run
[`duckdb2-sql-check.py`](../reference/operator-scripts.md#duckdb2-sql-checkpy).

DuckDB has settings that restore the 1.5 behavior (`lambda_syntax`, `error_on_division_by_zero`), but no query or
SQL session can change them on an agent, so change the SQL instead. Division with `/` returns `inf` on both lines.

## Related

- [Agents](agents.md): what an agent is and what it reports.
- [Elastic compute](elastic-compute.md): how compute is created, pooled and restarted.
- [Updating](../deployment/updating.md): changing the default runtime.
- [Configuration](../reference/configuration/compute.md#agent-images-and-runtimes): `DEFAULT_RUNTIME` and the agent
  image settings.
