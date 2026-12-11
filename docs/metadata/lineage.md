---
type: concept
---

# Lineage

DuckHaven's lineage graph shows where a table's data came from and what depends on it, from the SQL it runs and from
tools such as dbt.

!!! info "Availability"
    Every deployment and catalog kind, with nothing to turn on: lineage is derived from the SQL DuckHaven runs.
    [Importing lineage from dbt](import-dbt-lineage.md) needs the workspace `writer` role.

Lineage answers two questions about a table: *where did this data come from*, and *what breaks if I change it*.
DuckHaven records both as a graph of relationships between datasets, and shows it on the Lineage tab of any table in
the catalog explorer.

Two things produce that graph. DuckHaven derives lineage from the SQL it runs, with no configuration and no
instrumentation, and it accepts lineage imported from a tool that already knows about it —
[dbt](import-dbt-lineage.md). Both end up in the same graph, and every relationship
records which of them asserted it.

## What a relationship means

An edge runs from a **source** dataset to a **target** dataset and means *"data in the target was produced using the
source"*. That is deliberately a slightly weaker claim than "data flowed from the source into the target": on its own,
a table-level edge does not distinguish a source table whose rows were copied from one that was only joined against or
filtered on, and pretending otherwise would be the kind of confident-but-wrong metadata that is worse than none.

For impact analysis — the common reason to look — the weaker claim is the useful one anyway. If a table was referenced
in building yours, changing it is your problem.

[Column-level lineage](#column-level-lineage) makes the stronger claim where it can, and is how you tell those two
cases apart.

## What creates lineage

Lineage comes from statements that **write** a dataset:

| Statement | Recorded as |
|---|---|
| `CREATE TABLE … AS SELECT` | `create_table_as` |
| `CREATE VIEW … AS SELECT` | `create_view` |
| `INSERT INTO … SELECT` | `insert` |
| `UPDATE …` with a source subquery | `update` |
| `MERGE INTO … USING` | `merge` |
| `DELETE FROM …` with a source subquery | `delete` |

Joins, aliases, CTEs, nested subqueries and multi-statement scripts are all handled, and each statement in a script is
paired with its own sources.

This works the same way regardless of how the SQL reached DuckHaven — an interactive worksheet, a [scheduled
run](../querying/schedule-queries.md), or an external tool connected through a [SQL
session](../querying/sql-sessions.md). Tools like dbt that run their transformations through DuckHaven therefore produce
lineage without any integration at all.

### What does not create lineage

Some omissions are deliberate, and knowing them is part of reading the graph correctly:

- **Reads.** A `SELECT` touches tables but produces no dataset, so it is not lineage. Query history records who read
  what, and the system catalog's `duckhaven.access.table_access` lists each table each query read. A statement made only
  of reads is not parsed for lineage at all, so the failure count below covers only statements that write.
- **Writes with no source dataset.** `INSERT … VALUES` and `COPY … FROM '<file>'` have nothing upstream to point at.
  DuckHaven records nothing rather than inventing an edge.
- **`CREATE TABLE` with only a column list.** It declares a shape; it derives nothing.
- **A table built from itself.** A self-referencing edge carries no information.
- **Statements DuckHaven cannot parse.** Lineage extraction fails quietly: the query is unaffected and no edge is
  recorded. The `duckhaven_lineage_extract_failures_total` metric counts these, so a gap is visible rather than
  silent.

## Why lineage is read from the SQL

DuckHaven derives lineage by parsing the statement, not by inspecting the execution plan. The plan cannot supply it:
DuckDB names the tables a statement *reads* but never the table it *writes*, and it dissolves a view into its base
tables, so a view could never appear as a node. Parsing gives both sides, and keeps every referenced object visible as
itself.

!!! note "Views in an Iceberg catalog need DuckDB 2.0"
    An agent on [DuckDB 1.5](../compute/runtimes.md#sql-on-duckdb-20) cannot create a view in an Iceberg catalog, so a
    view there gets into the graph only through a 2.0 agent. DuckLake views work on both.

## Where lineage lives

Edges are stored in Postgres alongside DuckHaven's other entities, and they belong to the **catalog**, not the workspace
— the same reasoning as the [table-metadata sidecar](table-metadata.md#the-table-metadata-sidecar). A relationship
between two tables is a fact about the data, so a catalog attached to both a `dev` and a `prod` workspace has one
lineage graph rather than two divergent copies.

The workspace is still the boundary you *read* through: traversal never leaves the catalogs your workspace attaches.
Holders of `audit:read` can also query the whole graph in SQL, every catalog and every name, as
`duckhaven.lineage.table_lineage` and `duckhaven.lineage.column_lineage`; see
[System catalog](../querying/system-catalog.md).

## Provenance

Every edge records, **for each producer separately**:

- **Provider** — what asserted it. `execution` is lineage DuckHaven derived from SQL it ran; anything else is the name
  of an importer, such as `dbt`.
- **Operation** — the kind of statement, from the table above.
- **First seen, last seen, and an observation count** — when that producer first reported the relationship, when it
  last did, and how many times.
- **The producing query**, for execution-derived edges, so you can open the exact SQL from the graph.

Keeping those per producer is the point. A pair confirmed by a query this morning and by an import that stopped
running last quarter is one edge with two very different stories, and a single "last seen" would let the live producer
vouch for the abandoned one.

DuckHaven stores the *current* graph rather than an event log. It does not need one: query history already retains
every statement's SQL text and timestamps indefinitely, so the history is recoverable from the audit trail, and the
fields above answer "when did this start, and is it still happening" without a second copy of it.

## Freshness

A relationship is **stale** when no producer has re-asserted it within `LINEAGE_STALE_AFTER_DAYS` (set it to `0` to
switch the concept off).

Stale means *unconfirmed*, not *wrong*. A table rebuilt once a year has perfectly correct lineage that nothing will
confirm again for eleven months. What staleness tells you is when something last vouched for the relationship, which
is what you need in order to decide how hard to check before acting on it.

The threshold applies to each producer's own claim:

- If dbt stopped reporting three months ago but queries still build the table, the **dbt claim** is marked stale and the
  relationship is not. Something still confirms it.
- If dbt was the only producer and it stopped, the **relationship** is stale.

Stale relationships stay in the graph, drawn dashed and faint, with the producer that went quiet labelled. They are not
removed: silently dropping a relationship that is probably still true is a worse answer than showing it with a caveat.
To retire a producer's lineage deliberately, purge it — see [importing from dbt](import-dbt-lineage.md).

## When producers disagree

Multiple producers can describe the same pair of tables, and DuckHaven keeps all of their claims. If dbt and
execution-derived lineage both say `a → b`, the graph shows one edge listing both providers. If dbt says `a → b` while
execution says `c → b`, the graph shows **both edges**, each labelled.

That is deliberate. A disagreement is usually the most interesting thing lineage can tell you: a declared dependency
that never actually runs, or a runtime dependency nobody declared. Silently picking a winner would hide it.

For the same reason, no producer can delete another's edges. Re-importing a dbt project prunes stale **dbt** edges and
nothing else.

## Access

Lineage follows the same access rules as the rest of the catalog, with one wrinkle worth understanding: a graph names
tables, and a table name can reveal more than its rows do.

- Tables in catalogs your workspace does not attach are **not in the graph at all**.
- In a catalog attached in [scoped](../access/how-access-works.md) mode, a table you hold no grant on appears as a
  **restricted node**: it keeps its position and its connections, but carries no catalog, schema, or table name.

Restricted nodes are shown rather than removed on purpose. Dropping them would silently shorten paths, making a partial
graph indistinguishable from a complete one — you would have no way to tell "nothing upstream" from "something upstream
you cannot see".

Importing lineage requires workspace `writer`, plus `writer` on the target's catalog where that catalog is attached
`scoped`, and imported names are redacted on the way out just like
any other, so importing a graph is not a way to learn names you could not otherwise see.

### When the graph is incomplete

Nodes outside your workspace's catalogs cannot be shown even as restricted placeholders — they are out of scope, not
merely unreadable, and a placeholder would itself reveal that something is there and roughly where. But saying nothing
at all would be worse, because "nothing depends on this table" and "something depends on it that you cannot see" lead to
opposite decisions.

So the graph reports **that** it is incomplete, and nothing more. The Lineage tab shows a note when part of the graph
was dropped, and when *all* of it was, the tab says the lineage is outside this workspace rather than that there is
none. No count, no direction, no catalog, no name — a count alone would say how much is out there.

If you need the whole picture, attach the catalogs involved to your workspace, or ask someone who already has them.

## Column-level lineage

A table-level edge says two tables are related. A **column relationship** says which values came from where:

> the value of `customer_orders.customer_id` may be derived from the value of `orders.customer_id`.

A table on the Lineage tab carries a strip along its bottom edge saying how many of its columns take part in the
lineage around it — "3 columns". Open it to see them, and the lines joining them to their upstream and downstream
counterparts. Tables are collapsed by default: nothing about the mappings is fetched or drawn until you open one, so
the table graph costs exactly what it always did.

The count is worth reading before you click. A table with **no strip** has nothing to show, and that is a finding
rather than a gap — most often it means the table was joined against or filtered on without any of its values reaching
the target. Scanning a row of downstream tables tells you which of them actually consume your data and which merely
reference it.

### Which columns count

A column contributes when it can change the **value** of an output column, and does not when it only changes **which
rows** come out. That distinction is the whole point — it is what lets the graph say a table was read but none of its
data reached the target.

| Contributes | Does not contribute |
|---|---|
| Anything you select, aliased or not | `WHERE`, `HAVING` and `QUALIFY` predicates |
| Every column in an expression — `price * quantity` feeds `total` | `JOIN … ON` predicates |
| `CASE` branches, and the conditions that pick between them | `GROUP BY` keys you do not also select |
| `COALESCE`, casts and function arguments | `ORDER BY` keys you do not also select |
| An aggregate's argument — `SUM(amount)` traces to `amount`, not to the `GROUP BY` key | |
| A window function's argument, plus its `PARTITION BY` and `ORDER BY` keys | |
| Each branch of a `UNION` | |
| `SELECT *`, expanded to the real columns | |

Relationships are many-to-many in both directions: `first_name || ' ' || last_name AS full_name` records two, and
`SELECT value AS a, value AS b` records two the other way. Intermediate CTEs and subqueries are followed through to the
base tables — you see where the data came from, not how the query was organised.

So for `CREATE TABLE t AS SELECT a FROM source WHERE b > 10`, the only column relationship is `source.a → t.a`. `b`
decided which rows survived; it did not decide what any value is.

### When a relationship has no columns

Three answers are possible for any edge, and they mean different things:

- **Columns are listed.** Those are the values that flow.
- **No columns flow.** The source was read and none of its values reached the target — it was joined against or
  filtered on. This is a finding, and the reason the feature is worth having.
- **Column detail is not available.** Nothing established it. The table-level relationship still stands.

The UI says which of the three it is rather than showing an empty list for the last two.

### When column detail is not established

DuckHaven declines rather than guesses, because a column relationship that is wrong is worse than one that is missing —
it is the kind of thing people act on. Column detail is not recorded when:

- the statement is not `CREATE TABLE … AS SELECT`, `CREATE VIEW … AS SELECT`, or `INSERT … SELECT`. `UPDATE`, `MERGE`
  and `DELETE` stay table-level;
- an identifier cannot be resolved to a specific table — an unqualified column name where two joined tables both have
  one, for instance;
- a source table's columns cannot be read, so `SELECT *` cannot be expanded honestly;
- an `INSERT` column list does not line up with what the query selects;
- two output columns end up with the same name. DuckDB accepts that and renames one, so the names in the SQL are not
  the names in the table.

In every case the table-level edge is recorded.

### Imported column lineage

Column relationships are part of DuckHaven's own model rather than a feature of one importer, so any producer that
knows which columns flow can record them, and they merge with DuckHaven's own the same way table-level relationships
do. Two producers naming the same relationship is one entry listing both; two naming different ones is two entries,
each attributed. Neither overwrites the other.

For dbt specifically, see [Import lineage from dbt](import-dbt-lineage.md).

## Limits

Column-level limits worth knowing:

- **Columns are matched by name.** DuckHaven has no stable identity for a column the way it does for a table, so a
  renamed column is indistinguishable from one dropped and another added. The old relationships go stale and new ones
  appear; nothing is silently reattached to the wrong column.
- **Adding or reordering columns is safe.** Nothing is matched by position, with one exception: an `INSERT` with no
  column list has nothing but position to go on, which is why that case records no column detail at all.
- **Relationships accumulate.** Two statements can build the same table from the same source through different
  columns, so both are kept. One that stops being re-asserted ages out as stale rather than disappearing.
- **Column detail is capped per response.** A very wide graph shows a subset and says so.

Other limits worth knowing:

- **Renaming a table keeps its lineage**, but not instantly. DuckHaven has no rename operation of its own, so a rename
  arrives out of band — through `ALTER TABLE … RENAME TO` or another Iceberg client. It is recognised the next time
  DuckHaven loads that table's metadata, which happens as soon as anyone opens it in the catalog explorer, and the
  lineage moves to the new name then. Until that point the edges still sit under the old name.
- **A table dropped and recreated under the same name is a different table**, and starts with no lineage. DuckHaven can
  tell the two cases apart because Iceberg gives every table an id that survives a rename and changes on recreation — so
  a rename keeps its history and a recreation does not inherit someone else's.
- **Dropping a table removes its edges**, on both sides — the same cleanup that removes its metadata sidecar and its
  grants. Recreating the table and re-running the work restores them.
- **Renaming a catalog is safe.** Assets are keyed by the catalog's identity, not its slug.
- **The same table name in two catalogs is two assets.** Identity is always resolved within a catalog.
- **Graphs are bounded.** Traversal is capped at 5 hops and 500 nodes; when a cap is hit the response says so and the
  UI tells you rather than quietly showing a subset.

## Related

- [Import lineage from dbt](import-dbt-lineage.md) — the first importer.
- [Metadata](table-metadata.md) — what else DuckHaven records about a table.
- [Semantic layer](semantic-layer.md) — which business definitions depend on a table, which lineage alone cannot say.
- [Permissions](../access/how-access-works.md) — the grant tiers redaction is based on.
- [Query execution](../querying/query-execution.md) — where execution-derived lineage comes from.
