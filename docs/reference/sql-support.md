---
type: reference
---

# SQL support

DuckHaven runs DuckDB SQL, checked against an allowlist before an agent runs it; statements such as `ATTACH`, `INSTALL`
and `SET` are rejected.

The check only parses the SQL; the control plane never executes it. Two paths have different lists: **queries**, which
worksheets, schedules, the CLI and `POST …/queries` use, and [SQL sessions](../querying/sql-sessions.md), which dbt,
dlt and other drivers use and which need a few more statements. A rejected statement answers **422**
`sql_not_allowed` on the query path and `statement_not_allowed` in a session; nothing reaches an agent.

## Allowed statements

Each row is checked by a unit test against both gates, so this table is what the API enforces.

| Statement | Example | Queries | SQL sessions |
|---|---|---|---|
| Read | `SELECT * FROM sales.analytics.orders` | Yes | Yes |
| Insert | `INSERT INTO sales.analytics.orders VALUES (5, 'umbrella', 42.00, DATE '2026-10-01')` | Yes | Yes |
| Update | `UPDATE sales.analytics.orders SET amount = 40.00 WHERE order_id = 5` | Yes | Yes |
| Delete | `DELETE FROM sales.analytics.orders WHERE order_id = 5` | Yes | Yes |
| Merge | `MERGE INTO sales.analytics.orders t USING sales.analytics.staged s ON t.order_id = s.order_id WHEN MATCHED THEN UPDATE SET amount = s.amount` | Yes | Yes |
| Truncate | `TRUNCATE sales.analytics.orders` | Yes | Yes |
| Create a table | `CREATE TABLE sales.analytics.daily AS SELECT ordered_on, sum(amount) AS revenue FROM sales.analytics.orders GROUP BY 1` | Yes | Yes |
| Create a schema | `CREATE SCHEMA sales.staging` | Yes | Yes |
| Change a table | `ALTER TABLE sales.analytics.orders ADD COLUMN note VARCHAR` | Yes | Yes |
| Drop | `DROP TABLE sales.analytics.daily` | Yes | Yes |
| Describe | `DESCRIBE sales.analytics.orders` | Yes | Yes |
| Summarize | `SUMMARIZE sales.analytics.orders` | Yes | Yes |
| List tables | `SHOW ALL TABLES` | Yes | Yes |
| Row-returning `PRAGMA` | `PRAGMA table_info('sales.analytics.orders')` | Yes | Yes |
| Version `PRAGMA` | `PRAGMA version` | Yes | Yes |
| Listing `PRAGMA` | `PRAGMA show_tables` | Yes | Yes |
| | `PRAGMA database_list` | Yes | Yes |
| Pivot | `PIVOT sales.analytics.orders ON customer USING sum(amount)` | Yes | No |
| List databases | `SHOW DATABASES` | Yes | No |
| Set the catalog and schema | `USE sales.analytics` | No | Yes |
| Set the time zone | `SET timezone = 'UTC'` | No | Yes |
| Set the search path | `SET search_path = 'sales.analytics'` | No | Yes |
| Transactions | `BEGIN TRANSACTION` | No | Yes |
| Load a staged file | `COPY sales.analytics.orders FROM '⟨staging prefix⟩/orders.parquet'` | No | Yes |
| Read a staged file | `SELECT * FROM read_parquet('⟨staging prefix⟩/orders.parquet')` | Yes | Yes |
| Read a file by URL | `SELECT * FROM read_parquet('s3://other-bucket/data.parquet')` | Yes | No |
| Read a file on the agent's disk | `SELECT * FROM read_parquet('/data/orders.parquet')` | No | No |
| Attach a catalog the workspace binds, under its own name | `ATTACH 'sales' AS sales` | No | Yes |

Notes on the rows above:

- **`TRUNCATE`** is DuckDB's spelling of `DELETE FROM` without a `WHERE`, and runs the same plan. On Iceberg it is not
  the cheap metadata operation the name suggests elsewhere: emptying a table writes delete files in proportion to its
  size. To discard a large table, drop and recreate it.
- **Introspection** (`DESCRIBE`, `SHOW`, `SUMMARIZE`, the listed `PRAGMA`s) returns a result grid like a `SELECT`
  and changes nothing. `SUMMARIZE` scans the table, so it needs read access to the rows, not just the schema.
- **Session statements.** `SET` accepts only `timezone`, `search_path` and `schema`, and the last two take a name or a
  string, not an expression. `COPY` and file reads in a session are confined to the session's own staging prefix, in
  every spelling of a path: a function argument, a quoted name after `FROM` or `TABLE`, or a `SUMMARIZE` argument,
  absolute or relative. A name with a file extension, such as
  `'orders.parquet'`, counts as a path. See [Staging files](../querying/sql-sessions.md#staging-files).
- **`ATTACH` in a session** names a catalog the workspace binds, by its name or its Polaris name, and attaches it under
  its own name: `ATTACH 'sales' AS sales` or `ATTACH 'sales'`. Any other alias, such as `ATTACH 'sales' AS reports`, is
  refused, so a catalog is always checked against its own grants. The only option it takes is `TYPE ICEBERG`.
- **Iceberg metadata functions**, such as `iceberg_snapshots('sales.analytics.orders')`, take a table's name. Given a
  location instead, they follow the same rules as reading a file by path.
- **Reading files by path** on the query path works only over a network URL: `s3://`, `s3a://`, `s3n://`, `gs://`,
  `gcs://`, `r2://`, `http://`, `https://`, `az://`, `azure://`, `abfs://`, `abfss://` or `hf://`. Any other path names
  the agent's own disk and is refused with `sql_not_allowed` in every workspace, whatever the spelling, and so is a path
  that is not a plain string literal. A table whose name ends in a file extension, such as `events.json`, reads as a
  path too: you can create, write and drop it, but reading or previewing it is refused, so rename it with
  `ALTER TABLE … RENAME TO`. A workspace with a
  [scoped catalog](../access/scoped-access.md#files-are-read-through-tables) refuses URL reads too, because a path
  names no table to check grants against. The [assistant](../ai/assistant.md) and the
  [MCP server](../ai/mcp-server.md) refuse a read by path in any statement no person has approved.
- **Writes and roles.** In an open catalog any member can run these statements; in a scoped catalog each table needs a
  grant. See [How access works](../access/how-access-works.md).

## Rejected statements

Statements that could change the agent's configuration, reach outside the workspace's catalogs, or bypass the
checks above are rejected on both paths:

| Statement | Example | Queries | SQL sessions |
|---|---|---|---|
| Explain | `EXPLAIN SELECT 1` | No | No |
| Attach another database | `ATTACH 'other.db' AS other` | No | No |
| Detach | `DETACH sales` | No | No |
| Copy to a local file | `COPY sales.analytics.orders TO '/tmp/orders.csv'` | No | No |
| Export | `EXPORT DATABASE '/tmp/export'` | No | No |
| Install or load an extension | `INSTALL httpfs` | No | No |
| | `LOAD httpfs` | No | No |
| Other settings | `SET memory_limit = '1GB'` | No | No |
| Reset a setting | `RESET timezone` | No | No |
| `PRAGMA` that sets something | `PRAGMA memory_limit = '1GB'` | No | No |
| | `PRAGMA disable_verification` | No | No |
| Other row-returning `PRAGMA` | `PRAGMA storage_info('sales.analytics.orders')` | No | No |
| Call | `CALL pragma_version()` | No | No |
| Vacuum | `VACUUM` | No | No |
| Checkpoint | `CHECKPOINT` | No | No |
| Prepared statements | `PREPARE p AS SELECT 1` | No | No |
| | `EXECUTE p` | No | No |
| Create or drop a secret | `CREATE SECRET s3_creds (TYPE s3, …)` | No | No |
| | `DROP SECRET s3_creds` | No | No |
| A write inside another statement | `WITH gone AS (DELETE FROM sales.analytics.orders RETURNING *) SELECT * FROM gone` | No | No |
| A name with more than three parts | `SELECT * FROM sales.analytics.archive.orders` | No | No |
| A schema inside a schema | `CREATE SCHEMA sales.analytics.archive` | No | No |
| Create or drop a trigger | `DROP TRIGGER on_insert ON sales.analytics.orders` | No | No |

The agent sets up the storage credentials each catalog needs, so a query cannot create or drop a secret of its own.

Run a write as a statement of its own: an `INSERT`, `UPDATE`, `DELETE`, `MERGE` or `TRUNCATE` inside a query is rejected
on every runtime, including those whose DuckDB accepts it.

To see a query's plan, open its [profile](../querying/query-profiles.md) after it runs.

### Rejected functions

Some functions are rejected inside any statement, in every workspace, on both paths:

- **Functions that run SQL, or read a table, named inside a string**: `query()`, `query_table()`,
  `json_execute_serialized_sql()`, `duckdb_table_sample()`, and the `histogram()` and `histogram_values()` table
  functions (the `histogram()` aggregate is fine). Access is checked against the tables a statement names, and a table
  named inside a string cannot be checked. Name the table in the query instead.
- **Functions that expose storage credentials**, such as `duckdb_secrets()` and `iceberg_load_table_response()`.
- **Functions that change a catalog, or the engine every user of an agent shares**: `checkpoint()`, the Iceberg
  property setters and its snapshot and rewrite functions, DuckLake's `merge_adjacent_files()` and `set_option()`
  catalog methods, `setval()`, external resources, and the logging and profiling switches.
- **Functions that reach another database**, such as `postgres_query()`, and DuckLake's `ducklake_*` maintenance
  functions.

## Addressing catalogs

Every catalog the workspace attaches can be used in a query. A name with fewer than three parts (`analytics.orders` or
`orders`) resolves in the worksheet's **active catalog**. Name another catalog, or join across catalogs, with the full
`catalog.schema.table`:

```sql
SELECT o.order_id, c.region
FROM sales.analytics.orders o
JOIN crm.public.customers c ON c.name = o.customer;
```

A query attaches only the catalogs it names; see
[which catalogs a query attaches](../querying/query-execution.md#which-catalogs-a-query-attaches).

### Reserved catalog names

A catalog's name is lowercase letters, digits and underscores, starting with a letter, up to 255 characters. These
names are reserved, because DuckDB or DuckHaven already uses them, and a catalog cannot take them:

| Name | Used by |
|---|---|
| `duckhaven` | DuckHaven's [system catalog](../querying/system-catalog.md): the schemas, tables and columns you can see, and DuckHaven's own records of access, queries, compute and storage |
| `system` | DuckDB's built-in catalog |
| `temp` | DuckDB's temporary objects |
| `memory` | DuckDB's default in-memory database |

Names are compared without case, as DuckDB compares unquoted identifiers, so `SYSTEM.main.functions` is the built-in
catalog too.

## Inspecting metadata (`information_schema`)

Every query can read DuckDB's `information_schema`, a set of read-only views that describe the attached catalogs. The
views span every catalog the query attaches and are computed when you query them. Narrow them to one catalog with
`table_catalog`:

```sql
-- Tables and views in a catalog
SELECT table_schema, table_name, table_type
FROM information_schema.tables
WHERE table_catalog = 'sales';

-- Schemas in a catalog
SELECT schema_name
FROM information_schema.schemata
WHERE catalog_name = 'sales';
```

!!! warning "Not available in a workspace with a scoped catalog"
    Because the views span every attached catalog, they cannot be filtered by grant. They are rejected in any workspace
    that has at least one scoped catalog, even from a worksheet whose active catalog is open, and even with a
    `table_catalog` filter. The same applies to every other way of asking the engine to list objects: the `info_schema`
    spelling, any `SHOW` statement, the `duckdb_tables()` family, the `pg_catalog` views (`pg_tables`, `pg_class`,
    `pg_attribute`, with or without the prefix), `sqlite_master`, the listing `PRAGMA`s, functions that name their table
    in a string (`pragma_table_info()`, `iceberg_snapshots()`), DuckLake's catalog methods (`lake.snapshots()`), and
    direct file reads. Query [`duckhaven.info_schema`](../querying/system-catalog.md#what-info_schema-shows) instead,
    which lists only what you can see; see [Finding objects in a scoped
    catalog](../access/scoped-access.md#finding-objects-in-a-scoped-catalog).

### Columns and types: use `DESCRIBE`

`DESCRIBE` is the supported way to read a table's columns and types. It works on every catalog, and you can wrap it in
a `SELECT` to filter and project it:

```sql
DESCRIBE sales.analytics.orders;
SELECT column_name, column_type FROM (DESCRIBE sales.analytics.orders);
```

It reports DuckDB's type names, the same ones a `SELECT` on the table returns: `DECIMAL(18,4)`,
`TIMESTAMP WITH TIME ZONE`, `VARCHAR[]`, `STRUCT(city VARCHAR, zip INTEGER)`. A query result reports the same spelling
in its `column_schema` (see [Column types](../querying/query-execution.md#column-types)).
`PRAGMA table_info('catalog.schema.table')` gives the same facts in another shape, but only `DESCRIBE` composes into a
larger query.

A result's values arrive in JSON by those types, some as strings; see
[Result values](rest-api/queries.md#result-values).

!!! warning "`information_schema.columns` does not work for Iceberg tables"
    For a table in an Iceberg catalog, `information_schema.columns`, `duckdb_columns()`, and the `column_names` and
    `column_types` of `SHOW ALL TABLES` return one placeholder row, column `__` of type `UNKNOWN`, instead of the real
    columns. Use `DESCRIBE`, or [`duckhaven.info_schema.columns`](../querying/system-catalog.md#what-info_schema-shows)
    for many tables at once.

DuckDB loads an Iceberg table's schema only when a query first uses the table, one table at a time; filling these views
eagerly would mean one request to Polaris per table in the catalog. Querying the views does not trigger that load
([duckdb/duckdb-iceberg#1146](https://github.com/duckdb/duckdb-iceberg/issues/1146)), and the maintainers have
[declined](https://github.com/duckdb/duckdb-iceberg/issues/515) to make it eager, so do not build tools on it.

The views are also inconsistent within one connection: a table that something in the same connection has already
used shows its real columns, while every other table still shows the placeholder. A single query opens a new
connection, so it always gets placeholders. A [SQL session](../querying/sql-sessions.md) keeps its connection between
statements, so it can get answers that are right for the tables it has queried and wrong for the rest, which looks like
it works.

Iceberg has no enforced primary or foreign keys, so the constraint views (`table_constraints`, `key_column_usage`) are
empty.

For Iceberg's own facts, such as snapshot history and data files, use the `iceberg` table functions:

```sql
SELECT * FROM iceberg_snapshots('sales.analytics.orders');
SELECT * FROM iceberg_metadata('sales.analytics.orders');
```

See [Snapshots & time travel](../data/snapshots-time-travel.md). These functions name their table in a string, so they
are rejected in a workspace with a [scoped catalog](../access/scoped-access.md#finding-objects-in-a-scoped-catalog);
there, a table's **History** tab in the catalog browser shows its snapshots.

## Query parameters

A query can carry **placeholders** and send their values separately, the way a database driver does. DuckHaven turns
each value into a correctly typed and quoted literal, so your code never builds quoted SQL itself:

```json
{
  "sql": "SELECT * FROM sales.analytics.orders WHERE customer = ? AND ordered_on >= ?",
  "parameters": ["acme", {"type": "DATE", "value": "2026-01-01"}]
}
```

`parameters` works on `POST /api/workspaces/{workspace}/queries` and on SQL session statements. A statement uses one of
four placeholder styles:

| Style | `parameters` | Example |
|---|---|---|
| `?` | a list, in order | `WHERE a = ? AND b = ?` |
| `?1`, `?2` | a list, by position (reusable) | `WHERE a = ?1 OR b = ?1` |
| `$1`, `$2` | a list, by position (reusable) | `WHERE a = $1` |
| `$name` | an object | `WHERE region = $region` |

A value is a JSON string, number, boolean or null, or an object `{"type": …, "value": …}` that names the DuckDB type to
read it as. Use the object form for types JSON lacks: `DECIMAL(p,s)` (send the value as a string to keep every digit),
`DATE`, `TIME`, `TIMESTAMP`, `TIMESTAMPTZ`, `INTERVAL`, `UUID`, `JSON`, `BLOB` (base64-encoded), or a list such as
`BIGINT[]` with a JSON array as its value.

The values are written into the SQL before anything checks it. The allowlist, your grants and the
[result cache](../querying/result-cache.md) all see the statement exactly as it runs, so a parameter cannot reach
anything the same SQL with literals could not, and a repeated query with the same values can be answered from the
cache. History records this rendered statement.

The request is refused with **422** `invalid_parameters` when the parameters do not fit: more than one statement, mixed
placeholder styles, a missing or unused value, a type outside the list above, or a placeholder that is a whole
`ORDER BY` or `GROUP BY` item, such as `ORDER BY ?`, where DuckDB would read a value as a column position. A
placeholder inside an expression there is a value and is allowed: `ORDER BY CASE WHEN n > ? THEN 0 END` or
`GROUP BY time_bucket(?, ts)`.

## Statements with DuckHaven behavior

### `AT` (time travel) {#time-travel-syntax}

Reads an Iceberg or DuckLake table as of an earlier snapshot. The clause is DuckDB's; what follows is how it behaves
on DuckHaven's catalogs.

**Syntax:**

```sql
SELECT ⟨columns⟩ FROM ⟨catalog⟩.⟨schema⟩.⟨table⟩ AT (VERSION => ⟨snapshot⟩);
SELECT ⟨columns⟩ FROM ⟨catalog⟩.⟨schema⟩.⟨table⟩ AT (TIMESTAMP => ⟨moment⟩);
```

**Parameters:**

| Parameter | Value |
|---|---|
| `VERSION` | An Iceberg snapshot id, or a DuckLake catalog's snapshot number. |
| `TIMESTAMP` | Any expression that gives a moment. The latest snapshot committed at or before it is read. A plain `TIMESTAMP` is read in UTC. |

**Requires:** read access to the table, as for any `SELECT`.

**Usage notes:**

- An unknown `VERSION` fails with `Could not find snapshot with id ⟨snapshot⟩`.
- Find snapshot ids on the table's **Snapshots** tab or with `iceberg_snapshots`; see
  [Snapshots & time travel](../data/snapshots-time-travel.md).

**Examples:**

`sales.analytics.orders` holds 4 rows today; snapshot `9069188923474265502`, from the morning of 2026-12-12, held 5:

```sql
SELECT count(*) AS n FROM sales.analytics.orders AT (VERSION => 9069188923474265502);
SELECT count(*) AS n FROM sales.analytics.orders AT (TIMESTAMP => TIMESTAMP '2026-12-12 07:06:16');
```

Each returns:

| n |
|---|
| 5 |

### `SET duckhaven_concurrency` {#concurrency-control-command}

Changes an agent's [concurrency profile](../compute/scaling.md), which decides how many queries share its memory.
DuckHaven handles the statement itself; it never reaches DuckDB.

**Syntax:**

```sql
SET duckhaven_concurrency = '⟨profile⟩';
RESET duckhaven_concurrency;
```

**Parameters:**

| Parameter | Value |
|---|---|
| `⟨profile⟩` | `auto`, `single`, `equal_2`, `decaying_2` or `decaying_3`. `RESET` sets `auto`. |

**Requires:** the `operate` [agent tier](../access/agent-access.md) on the agent.

**Usage notes:**

- Run it on its own, on the query path: in a worksheet with the agent selected, or with `agent_id` in
  `POST …/queries`. Without an agent the request answers **404** `Agent not found`; in a SQL session it is rejected.
- It applies to every query on that agent, not only yours, until the agent restarts. History records it as a finished
  query with no rows.
- An unknown profile answers **422** `sql_not_allowed`:
  `Unknown concurrency profile 'fast'. Valid: auto, single, equal_2, decaying_2, decaying_3.`

**Examples:**

```sql
SET duckhaven_concurrency = 'decaying_3';
```

The query finishes with no rows, and the agent logs `Concurrency profile set to decaying_3`. `RESET
duckhaven_concurrency;` puts it back to `auto`.

## Related

- [Run queries](../querying/run-queries.md): the worksheet.
- [SQL sessions](../querying/sql-sessions.md): the session path and its staging prefix.
- [Errors](errors.md): `sql_not_allowed`, `statement_not_allowed` and `invalid_parameters`.
- [Troubleshoot queries](../querying/troubleshooting.md): what a rejected statement looks like.
