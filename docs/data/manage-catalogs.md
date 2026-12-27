---
type: how-to
---

# Manage catalogs

Browse a workspace's catalogs, create, attach, detach and drop catalogs, and create and drop their schemas and tables.

A [workspace](../access/workspaces.md) attaches one or more [catalogs](catalogs.md), each holding schemas and tables of
one [kind](catalogs.md#catalog-kinds): Iceberg tables in Apache Polaris, or DuckLake tables. The catalog browser and SQL
change the same catalog.

## Before you begin

**You need** the role or permission each task takes:

| To | You need |
|---|---|
| Browse, preview rows, recount | Any workspace role |
| Create, alter and drop schemas and tables | Workspace `writer` or `owner` (in a scoped catalog, a `writer` grant) |
| Create and detach catalogs, or change the default | Workspace `owner` |
| Create a catalog on a storage backend other than the bundled object store | Workspace `owner`, and the `storage:manage` permission |
| Attach an existing catalog | Workspace `owner`, and the catalog's creator or the `catalogs:admin` permission |
| Drop a catalog | Its creator, or the `catalogs:admin` permission |

## Browse

The catalog browser shows a tree: **workspace → catalog → schema → table**, the same tree the worksheet sidebar uses.
It starts collapsed and remembers what you expand, per workspace, in this browser; **Collapse all** in its header closes
everything again. Each attached catalog is a top-level node (the default one is badged) carrying a small
storage-backend icon (a database glyph for the bundled object store, a box for AWS S3, a cloud for Azure ADLS Gen2)
that shows where a catalog's data lives; hover for the full label. Expand a node to reach its
schemas and tables. Expand a table to traverse its columns and their types inline. Open a table to see the full detail:
its columns and types, owner, row count and size, last-write provenance, and Iceberg facts (latest snapshot, whether
delete files are present). You can preview sample rows without writing a query. Owner and last write are known only for
tables written through DuckHaven, and are left out of the hover card otherwise.

The tree starts with the read-only
[`duckhaven` system catalog](../querying/system-catalog.md#find-it-in-the-catalog-tree), badged *system*, which lists in
SQL the schemas, tables and columns you can see, with the other tables you may read.

On a narrow screen (under 768 px) the browser shows the tree until you pick an object, then only that object's
detail, with a back button in the header that returns to the tree.

A table's **size** is the bytes of its live data files, shown in B, KB, MB, GB or TB, whichever reads best. A DuckLake
table reports it directly. An Iceberg table's size is in its snapshot only when the engine that wrote it recorded one,
and DuckDB does not, so an agent measures it: each time the table is opened or refreshed, it reads the Parquet footer of
each data file, which records the file's exact size. Up to 100 files that total is exact; a wider table is sized from an
evenly spaced sample of 100 files, scaled up. The [maintenance advisor](maintenance.md) sizes files the same way, so the
two agree. An Iceberg table that has not been measured shows `—`. A schema's total counts only the tables whose size is
known, and says so ("Size · 6 of 8 tables") when some are missing; it never counts an unknown size as zero. A DuckLake
table whose rows are all [inlined](ducklake.md) in the catalog database has no data files, so it shows **Inlined**
rather than a misleading 0 B.

**Search** the tree by typing at least two characters in the box above it. The search runs on the server across every
attached catalog, including catalogs and schemas you have not expanded, matching catalog, schema and table names, and
shows each match with its path opened out and the matching text highlighted. It respects
[grants](../access/how-access-works.md): an object you could not open is never listed. Clear the box to return to the
tree as you left it.

The buttons at the top of the tree: **collapse all**; **refresh**, which reloads the tree and re-counts table rows
(use it after a worksheet `CREATE SCHEMA`/`CREATE TABLE` so the new objects appear); **link**, which attaches an
existing catalog; and **+**, which creates a new catalog or schema. **Create schema** also lives on each catalog node's
right-click menu.

## Catalogs

- **Create a catalog**: the **+ → Create catalog** provisions a new catalog (its own Polaris catalog + storage) and
  attaches it to the workspace. Give it a **name**: lowercase letters, digits and underscores, since the
  name is also the slug used in `catalog.schema.table` SQL, and not one of the
  [reserved names](../reference/sql-support.md#reserved-catalog-names). Then choose its storage backend in the
  dialog: the bundled object store, an existing backend, or a new external S3/ADLS one. (Storage is a per-catalog
  choice; there is no separate workspace storage.) The choice needs `storage:manage`, since a catalog on a backend
  writes to its bucket with its credentials; without it, the dialog has no **Storage backend** field and the catalog
  goes on the bundled object store.
- **Catalog information**: right-click a catalog node → *Catalog information* opens a panel with its name, Polaris
  name, storage backend (kind, name, and the root URI where the data lives), default flag, attached-workspace count, and
  creation time.
- **Attach an existing catalog**: the **link** button binds a catalog that already exists (possibly created in another
  workspace) to this one. The same catalog can be attached to several workspaces. The list offers the catalogs you
  created; with `catalogs:admin` it offers every catalog. The attachment starts `scoped` when the catalog is scoped in
  any other workspace or carries grants, and `open` otherwise; see [Scoped access](../access/scoped-access.md).
- **Detach**: right-click a catalog node → *Detach from workspace*. The catalog survives for any other workspace it is
  attached to; if you detach the default, another attached catalog is promoted.
- **Drop**: right-click → *Drop catalog*. Refused while the catalog is still attached to any workspace, so a shared
  catalog is never pulled out from under another workspace. Detach it from every workspace, then drop it. A catalog that
  an [export](ducklake.md#exporting-to-iceberg) is still copying into is refused too.

Creating, attaching and detaching a catalog require workspace `owner`. Attaching an existing catalog also requires its
creator or `catalogs:admin`, so that owning a workspace does not reach every catalog. A global drop is allowed for the
catalog's creator or `catalogs:admin`.

### Querying across catalogs

A worksheet has an **active catalog** (the selector in the toolbar) used for unqualified table names. Every catalog
bound to the workspace is reachable from a query, so you can join across them with fully qualified references. A query
attaches only the catalogs it names (see
[which catalogs a query attaches](../querying/query-execution.md#which-catalogs-a-query-attaches)):

```sql
SELECT e.id, o.customer
FROM raw.staging.events e
JOIN sales.analytics.orders o ON o.order_id = e.id
ORDER BY e.id;
```

| id | customer |
|---|---|
| 1 | acme |
| 2 | globex |
| 3 | acme |
| 4 | initech |

Refresh also fills in row counts and sizes. A table's row count is measured by an agent and cached; tables created
through the worksheet (rather than the create-table dialog) start out with no count and show blank in the tree. The
same probe measures an Iceberg table's size (see above). Refresh probes
every table that still lacks a count or a size and records the result, so the numbers appear after the next refresh.
It covers every catalog bound to the workspace, not only the default one. Tables that already have both are skipped.
The probe needs a connected agent and never starts one: with none running, **Start compute** opens, and the
numbers fill in when you refresh again after the agent is up.

Because Refresh skips tables that already have a count, a count can go stale after a worksheet `INSERT`. To force a
fresh measurement of one table, right-click it and choose **Recount rows**. This re-probes that table regardless of
its cached value and updates the count in place.

## Create

- **Schema**: create a namespace from the UI, or `CREATE SCHEMA` from a worksheet.
- **Table**: use the create-table dialog (specify columns and types) or `CREATE TABLE` from a worksheet.

```sql
CREATE SCHEMA analytics;
CREATE TABLE analytics.events (id INTEGER, name VARCHAR, ts TIMESTAMP);
```

`ALTER` is run as SQL through the query path; the breadth of `CREATE`/`ALTER` support depends on the DuckDB `iceberg`
extension version on the executing agent.

## Views

Views are listed in the catalog tree with the tables, marked with a table-and-glasses icon, and by name under
**Details** on their schema's page. A view's page shows its owner, when it was created, its comment, its columns, a
sample of its rows, its SQL under **Definition**, its lineage and its permissions. In a
[scoped](../access/scoped-access.md) catalog, the SQL needs `reader` on the view.

Create and drop a view with SQL:

```sql
CREATE VIEW sales.analytics.large_orders AS
SELECT order_id, amount FROM sales.analytics.orders WHERE amount > 100;
DROP VIEW sales.analytics.large_orders;
```

To drop one without SQL, right-click it in the tree and choose **Drop view**, or use **Drop** on its page. Dropping
takes `writer`.

- **The owner is whoever ran `CREATE VIEW` through DuckHaven.** A view created by another engine, or with
  `IF NOT EXISTS`, has none.
- **Columns come from an agent.** DuckHaven runs `DESCRIBE` to read them, so with no compute running the page shows the
  view without columns and says why. Reading columns starts no compute; the sample can, as for a table.
- **A view over a table that has changed** may stop working. Its page shows the engine's error, and you can still drop
  it.
- **Iceberg views need DuckDB 2.0** to create, describe, sample or drop (see
  [runtimes](../compute/runtimes.md#sql-on-duckdb-20)).
- **A semantic model cannot bind a view.** Bind its tables.
- **Renaming** is `ALTER VIEW … RENAME TO`, on a DuckLake catalog. Run through DuckHaven, it keeps the view's owner and
  [lineage](../metadata/lineage.md#limits).

## Comments

The page of a table or a view shows its comment and its columns' comments. Set them with SQL:

```sql
COMMENT ON TABLE sales.analytics.orders IS 'One row per order';
COMMENT ON COLUMN sales.analytics.orders.amount IS 'Order total, tax included';
```

A DuckLake catalog takes `COMMENT ON` for tables, views and their tables' columns. An Iceberg catalog takes it only
for a table's column, on a DuckDB 2.0 agent; a comment that another engine set on a table or a view shows too.

## Drop

- **Drop a view**: see [Views](#views). No data is removed.
- **Drop a schema**: with cascade, the tables and views it contains are dropped too. Without it, a schema that holds
  either is refused.
- **Drop a table**: on an Iceberg catalog, `DROP TABLE` purges the table's data and metadata files
  (drop-with-purge is enabled). Polaris deletes them in a background task, so storage frees a few seconds after the
  drop returns. On a DuckLake catalog the files stay for time travel until snapshots expire and the catalog's old
  files are cleaned up; see [maintenance](maintenance.md).

!!! warning "Drops purge data"
    Dropping a table reclaims its data files, and there is no off-box copy to restore from, so treat drops as
    permanent.

## If it goes wrong

### "Catalog '⟨name⟩' is still attached to N workspace(s). Detach it everywhere before dropping."

Another workspace still attaches the catalog. Detach it there first, or ask an owner of that workspace to.

### "Catalog '⟨name⟩' is the target of an export that is still running."

A DuckLake [export](ducklake.md#exporting-to-iceberg) created this catalog and is still copying into it. Wait for the
export to reach `completed` or `failed`, which `dh catalog export list ⟨source catalog id⟩` shows, then drop the
catalog again.

### Row counts and sizes stay blank after Refresh

Measuring them needs a connected agent. Start one from the **Start compute** dialog that **Refresh** opens, or under
**Compute**, then refresh again.

### A new table does not appear in the tree

Click **refresh** at the top of the tree; a worksheet `CREATE` does not update a tree that is already open.

## Related

- [Catalogs](catalogs.md): what a catalog is, and how workspaces share one.
- [Create a DuckLake catalog](create-a-ducklake-catalog.md): the other catalog kind.
- [Configure storage](configure-storage.md): the backends a catalog can use.
