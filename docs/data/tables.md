---
type: concept
---

# Tables & Iceberg

A table in an Iceberg catalog is an Apache Iceberg table that Polaris manages, with snapshots, schema evolution and
time travel.

!!! info "Availability"
    Iceberg catalogs, in every deployment. In an open catalog any workspace member can create and change tables; in a
    [scoped](../access/scoped-access.md) one it takes a `writer` grant.

Every table in an Iceberg [catalog](catalogs.md) is an [Apache Iceberg](https://iceberg.apache.org/) table. Polaris
arbitrates every commit to it, and any engine that reads Iceberg can open it.

This page describes the default catalog kind. A table in a [DuckLake](ducklake.md) catalog is a DuckLake table
instead, with the same Parquet underneath but different metadata and a few different limits.

## Creating tables

Tables can be created two ways, whichever kind the catalog is:

- **From the catalog UI**: a dialog where you specify columns and types.
- **From SQL**: a `CREATE TABLE` statement run through a worksheet against the attached catalog.

The breadth of `CREATE` / `ALTER` support is bounded by the DuckDB `iceberg` extension version on the executing
[agent](../compute/agents.md); unsupported operations surface as query errors rather than silent no-ops.

## Inspecting a table's columns

Clicking a table in the catalog browser shows its columns as Polaris holds them, with their
[comments](manage-catalogs.md#comments). From SQL, use
`DESCRIBE <catalog>.<schema>.<table>`, the supported path and the one every DuckHaven client uses.
`information_schema.columns` cannot introspect an Iceberg table; see
[SQL support](../reference/sql-support.md#columns-and-types-use-describe) for why and what it returns instead. To read
many tables' columns in one query, use
[`duckhaven.info_schema.columns`](../querying/system-catalog.md#what-info_schema-shows).

## Snapshots and time travel

Each table keeps an Iceberg **snapshot history**. DuckHaven reads it live from Polaris (it is never persisted) and lets
you open a worksheet pinned to a past snapshot using DuckDB's time-travel syntax. See
[Snapshots & time travel](snapshots-time-travel.md).

!!! note "Snapshot expiration is recommended, not applied"
    The [maintenance advisor](maintenance.md) detects snapshot bloat, fragmentation, and orphaned files and recommends
    expiring or compacting, with a remediation command for an external engine. It does not perform these
    operations on an Iceberg table itself, because DuckDB's `iceberg` extension cannot run them.

## Dropping tables

`DROP TABLE` purges the underlying data files (Polaris drop-with-purge is enabled on DuckHaven-owned catalogs).

## Sample rows and stats

The catalog browser can preview sample rows (capped, run as an internal query excluded from history) and shows
agent-computed row counts and size, plus format-native facts: the data-file count and whether delete files
are present for either kind, and the latest snapshot for Iceberg tables.
See [Metadata](../metadata/table-metadata.md).

A preview needs a running agent that can read the table, and never starts one. When none is connected, the **Sample**
tab shows **Can't preview this table** with the reason (for example "No compute is running to preview this table.")
and a **Start compute** button instead of an empty grid. Start compute from the dialog it opens, and the sample loads
once the agent is connected; see
[Actions that need compute already running](../compute/elastic-compute.md#actions-that-need-compute-already-running).

## Related

- [Catalogs & Polaris](catalogs.md): the catalog a table lives in.
- [Metadata](../metadata/table-metadata.md): the per-table facts DuckHaven records alongside Polaris.
- [Snapshots & time travel](snapshots-time-travel.md): querying a past snapshot.
- [SQL support](../reference/sql-support.md): what `CREATE`/`ALTER` and `DESCRIBE` do here.
