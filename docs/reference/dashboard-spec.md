---
type: reference
---

# Dashboard files

A dashboard is one YAML file, `<name>.dashboard.yml`, that lists parameters and rows of widgets. Each widget reads a
metric from the [semantic layer](../metadata/semantic-layer.md) or runs its own SQL. This page is the reference for
the file format, version 1.

The server validates, stores, publishes and runs these files, in the web app under **Dashboards** and through the
[REST API](rest-api/dashboards.md). It publishes the format's JSON Schema at `GET /api/dashboard-schema`.

## An example

```yaml
# yaml-language-server: $schema=https://duckhaven.example.com/api/dashboard-schema
version: 1
name: sales-overview
title: Sales overview
description: Revenue and orders for the sales team.
labels: [sales]

parameters:
  period:
    type: time_range
    label: Period
    default: last_30_days
  region:
    type: dimension
    label: Region
    model: orders
    dimension: region

rows:
  - widgets:
      - id: revenue
        type: kpi
        title: Revenue
        width: 4
        query:
          model: orders
          metrics: [revenue]
          time_range: $period
          compare: previous_period
      - id: revenue_trend
        type: line
        title: Revenue by month
        query:
          model: orders
          metrics: [revenue]
          grain: month
          time_range: {kind: last_complete, grain: month, n: 12}
  - widgets:
      - id: by_region
        type: bar
        title: Revenue by region
        width: 6
        query:
          model: orders
          metrics: [revenue]
          dimensions: [region]
          time_range: $period
      - id: refunds
        type: table
        title: Largest refunds
        width: 6
        sql: |
          SELECT order_id, region, amount
          FROM sales.analytics.refunds
          WHERE refunded_on >= $from AND refunded_on < $to
            AND ($region IS NULL OR region = $region)
          ORDER BY amount DESC
        params:
          from: $period.start
          to: $period.end
          region: $region
  - widgets:
      - id: notes
        type: text
        markdown: |
          Revenue is net of refunds. See [how it is defined](/acme/semantic/orders).
```

The first line points an editor's YAML language server at the schema, for completion and inline errors. Replace the
host with your DuckHaven's.

## Top-level keys

| Key | Required | Meaning |
|---|---|---|
| `version` | Yes | The format version, `1`. |
| `name` | Yes | Unique in the workspace: lowercase letters, digits, `-` and `_`, starting with a letter, up to 64 characters. |
| `title` | Yes | Up to 120 characters. `$name` shows a [parameter's value](dashboard-parameters.md#parameter-values-in-text). |
| `description` | No | Up to 2,000 characters, with `$name` as in `title`. |
| `labels` | No | Up to 20 short labels, for finding dashboards. |
| `parameters` | No | Up to 8 [parameters](dashboard-parameters.md), by name. |
| `style` | No | The [colours every chart starts from](dashboard-chart-options.md#dashboard-style). |
| `rows` | Unless `tabs` | 1 to 20 [rows](#rows-and-widths) of widgets. |
| `tabs` | Unless `rows` | 1 to 10 [tabs](#tabs), each with rows of its own. |

Every key in the file must be one this page lists. An unknown key is an error, never ignored, so a typo such as `widht`
is reported with the key it probably meant.

## Parameters

A parameter is a filter above the widgets: a window, values of a dimension, a choice from a query, a range or a
switch. Its name is lowercase letters, digits and `_`, starting with a letter, and widgets refer to it as `$name`.
[Dashboard parameters](dashboard-parameters.md) lists each kind's keys, where its choices come from, and how an SQL
widget binds it.

## Rows and widths

A row holds 1 to 8 widgets side by side, on a 12-column grid. `width` is a widget's share of the 12 columns. Widgets
without a width split whatever is left equally, and a row's widths must leave at least one column for each of them.
Every widget keeps at least 14rem (224px): where the row is too narrow for that, as on a phone or in the editor's
preview, a widget wraps onto a line of its own and takes the line's full width.

A dashboard without tabs holds at most 40 widgets. Every widget runs when the dashboard opens, so above 16 it opens
slowly and validation says so as a warning.

## Tabs

`tabs` lays a dashboard out in pages, in place of `rows`. A reader sees one tab at a time, and only its widgets run.

| Key | Required | Meaning |
|---|---|---|
| `id` | Yes | Unique in the file: lowercase letters, digits and `_`. The page's address holds it as `?tab=`. |
| `title` | Yes | Up to 60 characters, with `$name` as in the dashboard's title. |
| `rows` | Yes | 1 to 20 rows of widgets. |

A tab holds at most 40 widgets and warns above 16, and a dashboard holds at most 100 across its tabs. Widget ids are
unique across the file, and parameters filter every tab. The first tab opens unless the address names another.

```yaml
version: 1
name: shop
title: Shop
tabs:
  - id: orders
    title: Orders
    rows:
      - widgets:
          - id: orders_by_day
            type: table
            title: Orders by day
            sql: SELECT DATE '2026-11-01' AS day, 42 AS orders;
  - id: returns
    title: Returns
    rows:
      - widgets:
          - id: returns_by_day
            type: table
            title: Returns by day
            sql: SELECT DATE '2026-11-01' AS day, 3 AS returns;
```

## Widgets

Every widget has an `id`, unique in the dashboard, and a `type`. Data widgets also have a `title`, an optional
`description` and an optional `width`. A title or description can show a parameter's value as `$name`: see
[parameter values in text](dashboard-parameters.md#parameter-values-in-text).

| Type | With `query`, the query must have | It draws |
|---|---|---|
| `kpi` | One metric, no dimensions, no grain | One number. `compare: previous_period` or `previous_year` adds the same number for an earlier window and the change. |
| `line` | A grain, any metrics, and at most one dimension, which needs exactly one metric | Time across, one line per metric or per value of the dimension. Up to 5,000 rows, the latest periods first. |
| `area` | As `line` | A line with its space filled, stacked when the series add up. |
| `bar` | One dimension, or two where the second splits one metric; no grain; `limit` at most 50, or 1,000 when split | One bar group per value, largest first, at most 50. |
| `combo` | Several metrics over a grain, or over one dimension | Bars, lines and areas on one x, on one axis or two. |
| `pie` | One metric, one dimension | [Shares of a whole](dashboard-chart-types.md#pie), as a pie or a donut. |
| `scatter` | 2 or 3 metrics, 1 or 2 dimensions | [A point per value](dashboard-chart-types.md#scatter), placed by two numbers. |
| `funnel` | Several metrics, or one metric and one dimension | [The stages of a process](dashboard-chart-types.md#funnel). |
| `waterfall` | One metric over a grain or one dimension | [How a total is reached](dashboard-chart-types.md#waterfall). |
| `gauge` | One metric, no dimensions, no grain | [One number on a scale](dashboard-chart-types.md#gauge). |
| `radar` | One or two dimensions | [Shapes around one set of axes](dashboard-chart-types.md#radar). |
| `histogram` | One metric, with a dimension or a grain | [How often values occur](dashboard-distribution-charts.md#histogram). |
| `boxplot` | As `histogram` | [The middle and spread of values](dashboard-distribution-charts.md#boxplot). |
| `heatmap` | One metric over two dimensions, or a grain and one | [A grid or calendar of colours](dashboard-distribution-charts.md#heatmap). |
| `treemap`, `sunburst` | One metric that adds up, 1 to 3 dimensions | [Parts within parts](dashboard-distribution-charts.md#treemap-and-sunburst). |
| `sankey` | One metric that adds up, 2 to 4 dimensions | [Flows from each thing to the next](dashboard-distribution-charts.md#sankey). |
| `table` | Anything, `limit` at most 1,000 | [The rows](dashboard-tables.md), dimensions first, which readers sort, search and page. |
| `pivot` | Metrics over two to six dimensions and grain, with `across` naming one or two; no `limit` | [A grid with totals](dashboard-tables.md#pivots). |
| `text` | No query; `markdown` instead | A heading or a note. |

A data widget reads from exactly one of:

- `query`: a metric query, the same object the [semantic compile endpoint](rest-api/workspace.md#semantic-layer) takes.
  Its `time_range` can be `$name` instead of a window. This is the preferred form, because the metric means the same
  thing on every dashboard and carries its own format, such as a currency.
- `sql`: inline SQL, up to 20,000 characters, checked and granted like any other query.

How a widget draws follows from its type and its query. A chart adds [chart options](dashboard-chart-options.md):
colours, stacking, overlays, the legend, the tooltip and axes. [Pie, scatter and other charts](dashboard-chart-types.md)
and [distribution, grid and flow charts](dashboard-distribution-charts.md) have keys of their own. An SQL widget can add
[column formats](#formats), and an
SQL line or area [series styles](dashboard-chart-options.md#series-styles) and
[markers](dashboard-chart-options.md#markers), which its rows supply. Bars stack when every metric adds up (a `sum` or
`count`) and shares one format, so the stack's height is a real total. Bars run horizontally, ranked, unless the query
orders them by their own category.

### SQL widgets

An SQL widget uses `$name` placeholders, as [query parameters](rest-api/queries.md#query-parameters) do, and `params`
says which dashboard parameter each placeholder takes, such as `from: $period.start`. An SQL widget is filtered only by
what `params` binds. [Binding parameters in SQL](dashboard-parameters.md#binding-parameters-in-sql) gives each binding's
type, and how to filter by a list.

Every SQL widget but a `table` names the result columns to draw, in `columns`:

| Type | `columns` |
|---|---|
| `kpi` | `{value: total}` |
| `line`, `area` | `{x: day, y: [revenue, cost]}`, or `{x: day, y: [revenue], series: region}` for a line per region. With `series`, also `color` and `dash`: see [series styles](dashboard-chart-options.md#series-styles) |
| `bar` | `{x: country, y: [revenue]}`, or with `series: channel` to split each bar |
| `combo` | `{x: month, y: [revenue, margin]}` |
| `pie` | `{label: product, value: revenue}` |
| `scatter` | `{x: spend, y: sales}`, with optional `size`, `series` and `label` |
| `funnel` | `{stage: stage, value: users}` |
| `waterfall` | `{x: step, y: amount}` |
| `gauge` | `{value: score}` |
| `radar` | `{axis: trait, y: [score]}`, with optional `series` |
| `histogram` | `{value: amount}` |
| `boxplot` | `{value: minutes}`, with optional `category` |
| `heatmap` | `{x: hour, y: day, value: visits}`, or `{x: date, value: orders}` for a calendar |
| `treemap`, `sunburst` | `{levels: [continent, city], value: revenue}` |
| `sankey` | `{source: from_page, target: to_page, value: visits}`, or `{levels: [...], value: ...}` |
| `pivot` | `{rows: [region], across: [month], values: {sales: sum}}` |

A `table` shows every column, so it takes no `columns`. A query widget takes no `columns` either.

A line's `x` axis follows its column's type:

| `x` column | Axis | Order |
|---|---|---|
| `DATE` or `TIMESTAMP`, or text that is all ISO dates such as `2026-03-01` | Time | Oldest first |
| A number: an integer, `DECIMAL`, `DOUBLE`, `FLOAT` or `REAL`, such as a week | Numbers, drawn to scale | Smallest first |
| Other text | Categories | As the SQL returns them, so give it an `ORDER BY` |

An SQL widget reads up to 10,000 rows for a scatter, 5,000 for a line, area or combo, 1,000 for a pie, a waterfall,
a radar or a split or `top` bar, and 50 for other bars and a funnel. When the SQL returns more, a chart draws the first
rows and says under it that it is incomplete. A histogram, boxplot, heatmap, treemap, sunburst or sankey reads every
row, and its [own limits](dashboard-distribution-charts.md) apply to what it draws. A table shows up to 1,000 rows at a
time and [pages through the rest](dashboard-tables.md#sorting-searching-and-pages), and a pivot adds up every row. A
query widget asks for no more than that: a chart whose query stops at that limit says it may be incomplete, unless the
file set the `limit`.

### Clicks

A click on a mark or a value [filters the dashboard](../querying/explore-dashboards.md#filter-by-clicking).
`interactions` changes what it does, on any data widget but a `kpi`, `gauge` or `histogram`:

| Key | Takes | Does |
|---|---|---|
| `click` | `filter` (default), `drill` or `none` | `drill` makes a click [drill down](#drill-down); `none` turns filtering by click and drag off |
| `set` | A map of parameter to result column, SQL widgets only | A click sets the parameter to the clicked row's value in that column |

Each parameter in `set` is a declared `dimension` or `select`. A column the result lacks is named in a warning on the
widget. A sankey's columns are `source` and `target`. A click in this `bar` narrows the table beside it:

```yaml
version: 1
name: customer-spend
title: Customer spend
parameters:
  customer:
    type: select
    label: Customer
    options:
      sql: SELECT DISTINCT customer AS value FROM sales.analytics.orders ORDER BY 1
rows:
  - widgets:
      - id: spend
        type: bar
        title: Spend by customer
        sql: SELECT customer, sum(amount) AS spend FROM sales.analytics.orders GROUP BY ALL ORDER BY spend DESC
        columns: {x: customer, y: [spend]}
        interactions:
          set: {customer: customer}
      - id: orders
        type: table
        title: Orders
        sql: SELECT * FROM sales.analytics.orders WHERE $chosen IS NULL OR customer = $chosen
        params:
          chosen: $customer
```

### Drill down

`drill_down` lists up to five dimensions that a widget's first dimension breaks down into, in order, on a `bar`, `pie`,
`funnel`, `waterfall`, `radar`, `combo` or `table` with a `query`. Each is a dimension of the same model that the
widget's metrics can be sliced by, and publishing checks every level. A widget over time needs no key: it
[drills into finer periods](../querying/explore-dashboards.md#drill-into-a-widget). `click: drill` needs `drill_down` or
a `grain`. In this file, a click on a country shows its cities:

```yaml
version: 1
name: revenue-by-place
title: Revenue by place
rows:
  - widgets:
      - id: place
        type: bar
        title: Revenue by country
        query: {model: sales, metrics: [revenue], dimensions: [country]}
        drill_down: [city]
        interactions: {click: drill}
```

### Drill through

`drill_through` sets the [records and links behind a widget's marks](dashboard-drill-through.md), on any data widget. A
query widget offers records without it.

### Formats

A column with no metric behind it reads as `formats` says: any column of an SQL widget, and a query widget's dimension
and time columns. Name up to 20 columns:

| Key | Value |
|---|---|
| `label` | What headers, legends and tooltips call the column, up to 60 characters |
| `format` | `number`, `percent` (a ratio: `0.25` reads 25%), `currency`, `duration` (in seconds) or `bytes` |
| `unit` | A plain number's unit, such as `weeks`, up to 32 characters |
| `currency` | An ISO 4217 code, such as `EUR`, for `format: currency` |
| `decimals` | 0 to 6 digits after the point, wherever the value is read in full. Axis ticks and compact figures, such as 12.9K, keep their own. |
| `style` | How a `duration` reads: `units`, such as `1m 21s`, the default, or `clock`, such as `1:21.346` |

A column's format follows a metric's rules. A `unit` belongs only to a plain number and a `currency` only to `format:
currency`. `decimals` does not apply to `bytes`, and applies to a `duration` only with `style: clock`, where it counts
the digits of a second's fraction. A clock shows hours from an hour up, such as `1:02:03.457`, and a value axis of clock
values steps in seconds and minutes, such as every 10 seconds or every minute.

A table formats each column `formats` names, and shows the rest as they came. A name the result does not have is named
under the widget. On a metric's column, a format replaces what the metric says.

```yaml
- id: wait_times
  type: table
  title: Wait times
  sql: SELECT store, wait_time, share FROM sales.analytics.waits;
  formats:
    wait_time: {label: Wait time, format: duration, style: clock, decimals: 3}
    share: {format: percent, decimals: 1}
```

### Text widgets

`markdown` is up to 4,000 characters. A text widget shows no images and no HTML. Links go to `https://` addresses or
to a page of this DuckHaven, written as a path such as `/acme/catalog`. `$name` outside code shows a
[parameter's value](dashboard-parameters.md#parameter-values-in-text).

## How the file is read

The file is YAML, read more strictly than most YAML tools read it:

- Only `true` and `false` are booleans. `yes`, `no`, `on` and `off` stay text, so the country code `NO` is `NO`.
- Numbers are plain decimals. `1:30`, `0x1F` and `1_000` stay text.
- A key that appears twice in one mapping is an error, not "the last one wins".
- Anchors (`&name`), aliases (`*name`), merge keys (`<<`) and tags (`!!python/...`) are refused.
- Types are strict. `width: "6"` is refused; write `width: 6`.
- The file is at most 256 KB and nests at most 12 levels deep.

Every problem comes back at once, each with a path into the file, its line and column, a message, and a hint where there
is a likely fix:

```json
{
  "path": "rows[0].widgets[0].widht",
  "line": 15,
  "col": 9,
  "message": "Unknown key 'widht'.",
  "hint": "Did you mean 'width'?"
}
```

The JSON Schema checks each part's shape. Rules that span the file are checked whenever the dashboard is saved:

- a `$name` names a declared parameter of the right type,
- widget ids are unique, and
- the dashboard is within its limits.

A parameter that no widget uses is a warning.

Publishing also checks the file against the workspace, as the person publishing it: every model it reads is
published, every dimension parameter names a real dimension, every query compiles, and every SQL widget is one
`SELECT`. A draft can fail these, so work in progress can be saved. `POST …/dashboard-validations` runs every check
without storing the file.

## Versions

`version` is the format version the file is written for. A server reads the current version and the one before it.
It reads an older file as if it were current, and never rewrites the file you wrote. A file for a version the server
does not read is refused with **422** `unsupported_spec_version`. The message says whether to upgrade DuckHaven or
the file.

`GET /api/dashboard-schema?version=1` returns the schema for one version. It needs no sign-in, so an editor can fetch
it.

## Related

- [Dashboard parameters](dashboard-parameters.md): the filters a file declares, and how widgets bind them.
- [Chart options](dashboard-chart-options.md): colours, stacking, overlays and axes of charts.
- [Dashboards](../querying/dashboards.md): what happens when a dashboard is viewed.
- [REST API](rest-api/dashboards.md): storing, editing, publishing and running dashboards.
- [Errors](errors.md#dashboards): `invalid_dashboard`, `unsupported_spec_version` and the rest.
