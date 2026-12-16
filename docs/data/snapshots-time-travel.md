---
type: how-to
---

# Snapshots & time travel

Query a table as it was at an earlier time or snapshot with `AT (TIMESTAMP => …)` or `AT (VERSION => …)`, and browse
its snapshot history.

Every write to a table creates a snapshot. Time travel reads a table as of one of them; it never changes the table.
The examples below use the quickstart's `sales.analytics.orders`, after order 5 was added and then deleted.

## Before you begin

- **You need:** read access to the table: any workspace role in an open catalog, or a `reader` grant in a
  [scoped one](../access/scoped-access.md).
- **Applies to:** Iceberg and DuckLake catalogs. An Iceberg snapshot belongs to one table; a DuckLake snapshot is a
  commit to the whole catalog, numbered in one sequence (see [DuckLake](ducklake.md#snapshots-are-catalog-wide)).

## Browse the history

=== "Web app"

    Open the table in the catalog browser and choose the **History** tab. It lists each snapshot: its id and its
    parent, when it was committed and by which operation, and the records and data files added and deleted. The
    history is read live from the catalog each time.

=== "dh CLI"

    ```bash
    dh table snapshots analytics.orders --catalog sales --format csv | cut -d, -f1,3,4,9 | column -t -s,
    ```

    Newest first:

    ```text
    snapshot_id          committed_at                 operation  total_records
    191160601180127516   2026-12-12T07:06:59.189000Z  delete     6
    7204239649721565560  2026-12-12T07:06:58.135000Z  append     6
    5315784892000519818  2026-12-12T07:06:18.218000Z  delete     5
    9069188923474265502  2026-12-12T07:06:15.423000Z  append     5
    8680401412636690528  2026-12-11T19:19:35.376000Z  append     4
    ```

    Without the `cut`, `dh` prints every field the REST API returns.

=== "REST API"

    ```bash
    curl -s -H "Authorization: Bearer $DH_TOKEN" \
      "$DH/api/workspaces/analytics/catalogs/sales/schemas/analytics/tables/orders/snapshots"
    ```

    **200** with the snapshots, newest first (the first two shown):

    ```json
    [
      {"snapshot_id": "191160601180127516", "parent_snapshot_id": "7204239649721565560",
       "committed_at": "2026-12-12T07:06:59.189000Z", "operation": "delete", "is_current": true, "schema_id": 0,
       "added_records": null, "deleted_records": null, "total_records": 6, "added_data_files": null,
       "total_data_files": 3, "granularity": "table"},
      {"snapshot_id": "7204239649721565560", "parent_snapshot_id": "5315784892000519818",
       "committed_at": "2026-12-12T07:06:58.135000Z", "operation": "append", "is_current": false, "schema_id": 0,
       "added_records": 1, "deleted_records": 0, "total_records": 6, "added_data_files": 1,
       "total_data_files": 3, "granularity": "table"}
    ]
    ```

A DuckLake table's history lists the catalog snapshots that created it, changed its rows or changed its schema, such
as `ALTER TABLE … ADD COLUMN` or `COMMENT ON TABLE`, with no operation or record counts. The catalog's latest snapshot
is marked current, and only when it changed this table: after a write to another table, none of this table's
snapshots is current. `AT (VERSION => …)` also reaches the catalog snapshots that did not change the table.

An Iceberg `total_records` counts the rows in the table's data files. A delete that writes a delete file leaves them
counted, so the table above holds 4 rows while its history says 6.

In SQL, `iceberg_snapshots('sales.analytics.orders')` lists an Iceberg table's snapshots, and the catalog's
`snapshots()` method, such as `sales.snapshots()`, a DuckLake catalog's. Neither is available in a workspace with a
scoped catalog.

## Query a past snapshot

On a snapshot in **History**, choose **Query at this snapshot**: a worksheet opens with the time-travel query. Or write
it yourself, with a snapshot id from the history:

```sql
SELECT order_id, customer, amount
FROM sales.analytics.orders AT (VERSION => 9069188923474265502)
ORDER BY order_id;
```

| order_id | customer | amount |
|---|---|---|
| 1 | acme | 120.00 |
| 2 | globex | 75.50 |
| 3 | acme | 42.25 |
| 4 | initech | 310.00 |
| 5 | globex | 99.00 |

A DuckLake `VERSION` is the catalog's snapshot number. In the
[DuckLake how-to](create-a-ducklake-catalog.md)'s catalog, snapshot 3 created `raw.staging.events` and snapshot 4
loaded it, so `SELECT count(*) FROM raw.staging.events AT (VERSION => 3);` returns `0`.

## Query a past time

`AT (TIMESTAMP => …)` reads the latest snapshot committed at or before that moment. The value can be any expression:

```sql
SELECT count(*) AS n FROM sales.analytics.orders AT (TIMESTAMP => TIMESTAMP '2026-12-12 07:06:16');
SELECT count(*) AS n FROM sales.analytics.orders AT (TIMESTAMP => TIMESTAMPTZ '2026-12-12 08:06:16+01:00');
SELECT count(*) AS n FROM sales.analytics.orders AT (TIMESTAMP => now() - INTERVAL 7 DAY);
```

The first two name the same moment and return `5`. A plain `TIMESTAMP` is read in the session's time zone, UTC, and
the [workspace time zone](../access/workspaces.md#time-zone) does not change it; write a `TIMESTAMPTZ` with an offset
to mean a local time.

## Check that it worked

Compare a count at the snapshot with the current count:

```sql
SELECT
    (SELECT count(*) FROM sales.analytics.orders AT (VERSION => 9069188923474265502)) AS then_rows,
    (SELECT count(*) FROM sales.analytics.orders) AS now_rows;
```

| then_rows | now_rows |
|---|---|
| 5 | 4 |

## Restore rows from a snapshot

DuckHaven does not roll a table back, but you can copy old rows forward. To put back a deleted row:

```sql
INSERT INTO sales.analytics.orders
SELECT * FROM sales.analytics.orders AT (VERSION => 9069188923474265502)
WHERE order_id = 5;
```

To restore a whole table, copy the snapshot into a new table with
`CREATE TABLE sales.analytics.orders_restored AS SELECT * FROM sales.analytics.orders AT (VERSION => …);`, check it,
then swap it in.

## If it goes wrong

### "Could not find snapshot at or before timestamp '⟨time⟩'"

The moment is before the table's first snapshot, or before the oldest one that remains. Pick a later time, or a
`VERSION` from the history.

### The table has no older snapshots

Old snapshots are removed when they expire. For a DuckLake catalog, the
[maintenance advisor](maintenance.md) expires snapshots past the retention target when someone applies it; for an
Iceberg catalog, an external engine does. Time travel reaches only the snapshots that remain.

### "`iceberg_snapshots()` cannot be called. …"

The workspace has a [scoped catalog](../access/scoped-access.md#finding-objects-in-a-scoped-catalog), and the
function names its table in a string, which grants cannot be checked against. A DuckLake method such as `snapshots()`
is refused there too, with "DuckLake's catalog methods report on a whole catalog, which grants cannot narrow, …". Use
the **History** tab, `dh table snapshots` or the REST endpoint.

## Related

- [Tables & Iceberg](tables.md): how snapshots are produced.
- [DuckLake](ducklake.md#snapshots-are-catalog-wide): catalog-wide snapshots.
- [SQL support](../reference/sql-support.md#time-travel-syntax): the `AT` clause.
- [Maintenance](maintenance.md): when snapshots expire.
