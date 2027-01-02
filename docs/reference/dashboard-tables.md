---
type: reference
---

# Dashboard tables and pivots

A `table` widget lists rows that readers sort, search and page, and a `pivot` widget adds metrics up in a grid of rows
and columns.

Each example below is a whole widget: put it under `rows:` → `- widgets:` in a dashboard file. The SQL ones run without
tables.

## Sorting, searching and pages

| A reader | What happens |
|---|---|
| Clicks a column heading | Sorts ascending, then descending, then back to the query's order. Missing values come last either way. |
| Types in **Search** | Keeps the rows holding the text in a column shown, in any letter case. The box shows above 10 rows. |
| Turns a page | Shows the next or previous `page_size` rows. |

All three cover every row of the result. A table of up to 1,000 rows does this in the browser. A longer one shows 1,000
rows or fewer at a time, and runs its query again, sorted, searched and cut to the page in DuckDB, with your access. A
query table with a `limit` sorts and searches the rows under that limit.

The order, search and page belong to your view: they are not part of the page's address, and a changed filter returns to
the first page. **Download shown rows**, in the menu of a table that holds only some of its rows, saves those rows.

## Table keys

| Key | Value |
|---|---|
| `column_options` | How columns show, by result column name, for up to 50 columns: see [column options](#column-options). |
| `color_rules` | Up to 10 of `{when: {column, op, value}, color}`, filling the cells of `column` that match. `op` is `eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `between` or `in`. The first rule that matches wins. |
| `totals` | A [row of totals](#totals) under the table. |
| `page_size` | 10 to 1,000 rows to a page. Without it, the table scrolls, and one of more than 1,000 rows pages by 1,000. |
| `formats` | How an SQL widget's columns read: see [formats](dashboard-spec.md#formats). |

A query table's result columns are named after its dimensions (without the model's name), its grain, such as `month`,
and its metrics.

### Column options

| Key | Value |
|---|---|
| `width` | 40 to 600 pixels. Longer text is cut short and shows in full on hover. |
| `align` | `left`, `center` or `right`. By default numbers sit at the right and the rest at the left. |
| `pin` | `true` keeps the column at the left while the others scroll. A pinned column without a `width` is 140 pixels. |
| `hidden` | `true` leaves the column out of the table. Links and colour rules still read it, and search does not. |
| `bar` | `true` draws a bar behind each number, as long as its share of the largest. |
| `color_scale` | Shades each cell by its value: see [colour scales](dashboard-distribution-charts.md#colour-scales). |
| `sparkline` | `true` draws a column holding a list of numbers, such as `list(sales ORDER BY month)`, as a small line. |
| `link` | An `https://` address or a DuckHaven path, with `{column}` standing for the row's value of a column. |

Bars and colour scales compare each value with every row of the result, not only the page shown. A `sparkline` column
takes no `bar`, `color_scale` or `link`.

A `link` takes `{column}` in its path and query, never in its host, and each value is encoded into its place. A row
without that value has no link. An `https://` link opens in a new tab.

### Totals

On a query widget, `totals: true` computes each metric over all the widget's rows by the metric's own definition, so an
average is the average of the underlying data rather than a sum of the averages shown. On an SQL widget, `totals` names
how each column adds up, as `sum`, `avg`, `min`, `max` or `count`, over every row the SQL returns.

Totals follow the dashboard's filters, not the table's search: while searching, the row reads **Total of all rows**.

```yaml
- id: stores
  type: table
  title: Stores
  sql: |
    SELECT * FROM (VALUES
      ('Berlin', 'north', 5400, [1200, 2400, 1800]),
      ('Oslo', 'north', 1750, [800, 0, 950]),
      ('Rome', 'south', 9600, [3100, 2900, 3600])
    ) AS t(store, region, sales, trend);
  column_options:
    store: {pin: true, width: 120, link: "https://example.com/stores/{store}"}
    sales: {bar: true}
    trend: {sparkline: true}
  color_rules:
    - when: {column: region, op: eq, value: south}
      color: "#1c5cab"
  totals: {sales: sum}
  page_size: 25
- id: revenue_by_country
  type: table
  title: Revenue by country
  query:
    model: orders
    metrics: [revenue]
    dimensions: [country]
  column_options:
    revenue: {color_scale: {type: sequential}}
  totals: true
```

## Pivots

A pivot puts the values of one or two columns across, labels each row with one to four others, and fills the cells with
metrics.

| Key | Value |
|---|---|
| `across` | On a query widget, one or two of its `dimensions` or its grain, whose values head the columns. The others label the rows. |
| `columns` | On an SQL widget, `{rows: [...], across: [...], values: {column: sum}}`: one to four row columns, one or two across, and up to 10 values, each with how it adds up (`sum`, `avg`, `min`, `max` or `count`). |
| `row_totals` | `true` ends each row with its total. |
| `column_totals` | `true` adds a row of each column's total. |
| `subtotals` | `true` totals each group of rows. It takes two or more row columns. |
| `color_scale` | Shades each cell by its value, each metric against its own range. Totals stay unshaded. |
| `color_rules` | As for a table, on a value column. |
| `formats` | How an SQL widget's values read: see [formats](dashboard-spec.md#formats). |

DuckDB computes the cells and every total from the underlying rows, so totals of averages and distinct counts are
correct. A query pivot takes no `limit` or `order_by`. Rows and columns come in the order of their values, with missing
values last.

A pivot draws up to 200 cells to a row (the values across times the metrics), 1,000 rows and 20,000 cells. A larger one
keeps the first rows and columns in that order and says so under the widget; its totals still cover everything.

```yaml
- id: sales_by_month
  type: pivot
  title: Sales by store and month
  sql: |
    SELECT * FROM (VALUES
      ('north', 'Berlin', DATE '2026-10-01', 1200),
      ('north', 'Berlin', DATE '2026-11-01', 2400),
      ('north', 'Oslo', DATE '2026-10-01', 800),
      ('south', 'Rome', DATE '2026-11-01', 2900)
    ) AS t(region, store, month, sales);
  columns: {rows: [region, store], across: [month], values: {sales: sum}}
  row_totals: true
  column_totals: true
  subtotals: true
  color_scale: {type: sequential}
- id: orders_by_month
  type: pivot
  title: Revenue by country and month
  query:
    model: orders
    metrics: [revenue]
    dimensions: [country]
    grain: month
    time_range: {kind: last_complete, grain: month, n: 6}
  across: [month]
  row_totals: true
```

## Related

- [Dashboard files](dashboard-spec.md): the rest of the file format.
- [Dashboards](../querying/dashboards.md#reading-a-table): sorting and searching as a reader.
- [Dashboard run endpoint](rest-api/dashboard-runs.md): the `view` a run takes and the events it answers with.
