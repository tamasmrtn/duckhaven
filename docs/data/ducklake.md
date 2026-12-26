---
type: concept
---

# DuckLake

A DuckLake catalog keeps its metadata in PostgreSQL and its data as Parquet in object storage; only DuckDB can read it,
but DuckHaven can maintain it.

DuckLake is the second kind of [catalog](catalogs.md) DuckHaven can create. An Iceberg catalog keeps its metadata in
Apache Polaris; a DuckLake catalog keeps it in SQL tables in a PostgreSQL database, and its data in Parquet in the same
[object storage](storage-backends.md) everything else uses. Iceberg with Polaris is the default kind for a new
catalog. DuckLake matches it on every capability DuckHaven exposes, and exceeds it on maintenance, which DuckDB can run
for DuckLake but not for Iceberg.

!!! info "Availability"
    On by default; an operator can [turn it off](../deployment/ducklake.md). Creating a DuckLake catalog needs the
    workspace `owner` role, and an agent with the `ducklake` and `postgres` extensions.

## The trade-off

A catalog's kind cannot be changed later without copying its data:

| | Apache Iceberg + Polaris | DuckLake |
|---|---|---|
| Read by other engines | Spark, Trino, Flink, PyIceberg | DuckDB only, but [exportable](#exporting-to-iceberg) |
| Catalog metadata | Polaris (a service) | SQL tables in Postgres |
| Data files | Parquet | Parquet |
| Snapshots | Per table | Per catalog |
| Maintenance | Advisory only: DuckDB cannot run it | DuckHaven runs it for you |
| Storage migration | Supported | Supported |
| Services required | Polaris + its database | None beyond Postgres |

The first row matters most. Any engine that speaks Iceberg can open an Iceberg table, while a DuckLake table can be
opened by DuckDB and nothing else. Choosing DuckLake trades that portability for a simpler deployment and maintenance
DuckHaven runs for you. The create dialog shows the same warning when you choose the kind.

## What you get in exchange

- **One fewer service.** A deployment that uses only DuckLake catalogs does not need Polaris at all; see
  [Enable DuckLake](../deployment/ducklake.md#a-ducklake-only-deployment).
- **Faster browsing.** Listing schemas, tables and columns is a SQL query against Postgres, with no REST round-trip and
  no agent involved. A DuckLake catalog can be browsed even when no [agent](../compute/agents.md) is connected, and a
  table's size is read from the catalog rather than measured: the catalog keeps a running total of its live data files,
  so the number is exact and costs nothing. An Iceberg table's size needs an agent to go and look.
- **Maintenance DuckDB can run.** DuckDB's `ducklake` extension performs compaction, snapshot expiry and orphan
  cleanup; its `iceberg` extension cannot. The [maintenance advisor](maintenance.md) scans both kinds, and a DuckLake
  table's recommendations name a `ducklake_*` command DuckDB itself can run rather than an external engine. Its health
  numbers are also cheaper and exact: file sizes are columns in the catalog database, so there are no Parquet footers
  to read.

    !!! note "DuckHaven can apply it"
        A DuckLake recommendation carries an **Apply** button, which dispatches the command shown on the card. It
        needs the `maintenance:manage` permission, it is manual rather than scheduled, and two of the verbs act on the
        whole catalog rather than one table; see [Applying maintenance](maintenance.md#applying-maintenance).

## How it is put together

```text
      DuckHaven control plane
                |
        catalog kind
        /              \
  iceberg_polaris     ducklake
        |                |
    Polaris          ducklake_* tables
   (own database)    (one schema per catalog,
                      in the `ducklake` database)
        \              /
         object storage
    (bundled / S3 / ADLS Gen 2)
                |
        DuckDB agents
```

Catalog kind and storage backend are independent. A DuckLake catalog binds to a storage backend exactly as an
Iceberg one does, and the same [invariant](../developer/architecture.md#architectural-invariants) holds:
one catalog, one backend. A workspace can attach catalogs of both kinds and join across them in a single query with
fully qualified names.

### Where the metadata lives

Each DuckLake catalog owns one PostgreSQL schema, `cat_<slug>`, in a dedicated `ducklake` database, alongside the
`duckhaven` database that holds DuckHaven's own state and the `polaris` database Polaris uses. The
`ducklake_*` tables inside it are defined by the [DuckLake specification](https://ducklake.select/docs/stable/), not by
DuckHaven, and are created by the DuckDB extension the first time an agent attaches the catalog.

DuckHaven reads those tables directly to browse a catalog. It never writes them by hand: every change goes through the
extension, because only the extension implements DuckLake's transaction protocol.

The layout of those tables is versioned with the extension, and migrating it is one-way: a newer `ducklake` can
upgrade an older catalog, and an older one can't read the result. DuckHaven never asks for that upgrade. When agents
on different [runtimes](../compute/runtimes.md) share a catalog, see
[Mixing runtimes on the same data](../compute/runtimes.md#mixing-runtimes-on-the-same-data).

## Snapshots are catalog-wide

An Iceberg snapshot belongs to one table. A DuckLake snapshot is a commit against the whole catalog: creating a
schema, inserting into a table and dropping another are each one snapshot of the catalog, numbered in a single
sequence.

A table's **History** tab therefore shows the catalog snapshots that created *that table*, changed its rows or changed
its schema, such as with `ALTER TABLE`. The **current** mark sits on the catalog's latest snapshot, and only when it
changed that table. Time travel works as for Iceberg, with the catalog's snapshot number as the `VERSION`. In the
catalog the
[DuckLake how-to](create-a-ducklake-catalog.md) builds, snapshot 3 created `raw.staging.events` and snapshot 4 loaded
100,000 rows:

```sql
SELECT
    (SELECT count(*) FROM raw.staging.events AT (VERSION => 3)) AS at_3,
    (SELECT count(*) FROM raw.staging.events AT (VERSION => 4)) AS at_4;
```

| at_3 | at_4 |
|---|---|
| 0 | 100000 |

`AT (TIMESTAMP => …)` works the same way; see [Snapshots & time travel](snapshots-time-travel.md#query-a-past-time).

!!! note "Very small writes are stored in the catalog, not in a file"
    DuckLake keeps changes below `DUCKLAKE_DATA_INLINING_ROW_LIMIT` (ten rows by default) in the catalog database
    instead of writing a Parquet file. Those snapshots still appear in the table's history, because DuckHaven reads
    the catalog's own record of which table each one changed, but they contribute no data file, so they do not move the
    file counts on the [maintenance](maintenance.md) page. A table holding only such rows shows its size as
    **Inlined** in the catalog browser, since it has no data files to measure.

## Sort a table

A sort key tells DuckLake what order to write a table's rows in. Set it with SQL, in a worksheet or a
[SQL session](../querying/sql-sessions.md). In a [scoped catalog](../access/scoped-access.md) you need the `writer`
tier on the table:

```sql
ALTER TABLE sales.analytics.orders SET SORTED BY (ordered_on DESC, lower(customer));
ALTER TABLE sales.analytics.orders RESET SORTED BY;
```

To create a table that is sorted from its first row:

```sql
CREATE TABLE sales.analytics.by_date SORTED BY (ordered_on) AS
SELECT * FROM sales.analytics.orders;
```

Setting or resetting a key rewrites nothing. DuckLake sorts the rows of later writes, and of the files that
[maintenance](maintenance.md) compacts.

A key is made of the table's columns, or expressions over them. A subquery is refused with
`A sort key cannot contain a subquery.` DuckDB evaluates the key when it writes, not when you set it. A key that cannot
run, such as one calling a function that does not exist, makes inserts and compaction fail until you run
`RESET SORTED BY`.

On the [DuckDB 1.5 runtime](../compute/runtimes.md), DuckLake does not take `SORTED BY` after a list of columns, as in
`CREATE TABLE t (a INTEGER) SORTED BY (a)`. Create the table first, then `ALTER` it.

## What DuckLake cannot do

From the [specification's own list](https://ducklake.select/docs/stable/duckdb/unsupported_features):

- No indexes, and no enforced primary-key, unique or foreign-key constraints.
- No `ARRAY` (fixed-size, such as `INTEGER[3]`), `ENUM`, `UNION`, `VARINT` or `BITSTRING` columns. A `CREATE TABLE`
  with one fails with `Failed to convert DuckDB type to DuckLake - unsupported type …`. Variable-length lists
  (`INTEGER[]`) work.
- No sequences, and no non-literal column defaults.
- `MERGE INTO` is the only upsert.

Two more limits come from DuckHaven and from how DuckLake commits, not from the specification:

- **Partitioning, sort order and encryption are not surfaced by DuckHaven.** DuckLake supports all three, including
  Iceberg-compatible `bucket(N, column)` transforms and per-file encryption with keys held in the catalog database. You
  can set the first two with SQL (see [Sort a table](#sort-a-table)). DuckHaven's create-table form offers none of the
  three, and the catalog browser does not show them.
- **Creating a schema or table needs a connected [agent](../compute/agents.md).** Browsing does not: the catalog is read
  straight from PostgreSQL. But only the DuckDB extension can commit a change, so DDL is dispatched to compute. An
  Iceberg catalog's DDL is a REST call the control plane makes on its own.

Within DuckHaven specifically:

- **Storage migration refuses files registered in place.** `ducklake_add_data_files` records an absolute path, which
  does not move when the catalog's data path changes. DuckHaven refuses to migrate such a catalog; see
  [Migrate a catalog's storage](migrate-catalog-storage.md). A catalog DuckHaven wrote itself has none.
- **`information_schema` does not work** against an attached DuckLake catalog, exactly as it does not for an attached
  Iceberg catalog. Use `DESCRIBE`.

## Exporting to Iceberg

An export lifts the DuckDB-only limit. It creates a new [Iceberg catalog](catalogs.md#catalog-kinds) and
copies the whole DuckLake catalog into it, in one `COPY FROM DATABASE` statement. The result is an ordinary Iceberg
catalog: Spark, Trino, Flink and PyIceberg can open it, and DuckHaven treats it like any other.

Start an export with the [command line](../reference/cli.md), `dh` 0.3.0 or later. It needs the catalog's creator or
`catalogs:admin`, the `owner` role in the workspace the new catalog joins, and `storage:manage` to name its storage
backend:

```bash
dh catalog export create ⟨catalog id⟩ --target-name raw_iceberg --storage-backend ⟨backend id⟩
dh catalog export list ⟨catalog id⟩
```

The export starts as `pending`, moves through `copying`, and ends `completed` or `failed`, with the reason in `error`.
`dh catalog export list` shows its progress (some columns omitted):

```text
id                                    target_storage_backend_id             status     tables_total  tables_done
d38ee62f-168b-409d-bea2-e18a9a82045b  0bc505a5-af4c-4e4d-9529-06e7701e9958  completed  1             1
```

A 100,000-row table copied in about 30 seconds on the single-host stack.

The new catalog is attached to your current workspace, on the storage backend you choose. The export runs in the
background and appears in [History](../querying/run-queries.md#find-an-earlier-run) under your name. The web app has no
export button; the REST endpoint is `POST /api/catalogs/{catalog_id}/exports`.

!!! warning "The copy carries state, not history"
    It copies the catalog's current contents. Snapshots, and therefore [time travel](tables.md) into the past, do
    not cross: the exported tables start with a single snapshot of the data as it was when the export ran. The
    confirmation says so before you start.

The source catalog stays as it was, readable only by DuckDB, with the Iceberg copy beside it.

The Iceberg copy [drops](manage-catalogs.md) like any other catalog once its export has finished or failed. Drop a
failed export's partial copy before you retry under the same name. The export stays in `dh catalog export list`,
with its `target_name` and no target catalog id.

## Converting an existing Iceberg catalog

There is no way to turn an existing Iceberg catalog into a DuckLake one, in DuckHaven or outside it. (The reverse,
DuckLake to Iceberg, is [supported](#exporting-to-iceberg).)

DuckDB's `iceberg_to_ducklake()` is meant for this: a metadata-only copy that carries snapshot history across without
moving a byte of Parquet. At the versions DuckHaven ships (DuckLake on DuckDB 2.0 and 1.5) it refuses to run:

```text
Invalid Input Error: 'iceberg_to_ducklake' only support version 0.4 currently, detected '1.0' instead
```

This is an upstream limitation, tracked as [duckdb/ducklake#1278](https://github.com/duckdb/ducklake/issues/1278).
DuckHaven offers no replacement, since converting any other way loses the snapshot history.

To move data between kinds, create the new catalog and copy each table with SQL. This copies the Iceberg
`sales.analytics.orders` into the DuckLake catalog `raw`, then compares the copy:

```sql
CREATE TABLE raw.staging.orders AS SELECT * FROM sales.analytics.orders;
SELECT count(*) AS n, sum(amount) AS total FROM raw.staging.orders;
```

| n | total |
|---|---|
| 4 | 547.75 |

That rewrites the data and starts fresh history. Verify the copy before you drop the source catalog, because dropping
it purges its files.

## Governance is unchanged

Everything DuckHaven enforces, it enforces the same way for both kinds, because none of it depends on the table format:

- [Workspace roles and scoped grants](../access/how-access-works.md) are checked at the API before a query is
  dispatched. DuckLake has no access control of its own, and DuckHaven does not rely on the
  catalog for authorization.
- **Catalogs are isolated from each other in PostgreSQL.** Each DuckLake catalog has its own database
  login, granted on its own metadata schema and nothing else, so an agent serving one catalog holds no credential that
  reaches another's metadata. See [Enable DuckLake](../deployment/ducklake.md#why-the-isolation-matters).
- The [audit trail](../querying/session-audit.md), [lineage](../metadata/lineage.md) and query history all work
  identically.
- The SQL allowlist is unchanged, and also refuses any statement that reaches DuckLake's internal metadata
  tables or opens a connection to a foreign database.

## Related

- [Enable DuckLake](../deployment/ducklake.md): turning it on, and what it needs from Postgres.
- [Create a DuckLake catalog](create-a-ducklake-catalog.md): the operator walkthrough.
- [Catalogs](catalogs.md): how a catalog of either kind binds to a workspace.
- [Storage backends](storage-backends.md): where data files live, chosen independently of the catalog's kind.
