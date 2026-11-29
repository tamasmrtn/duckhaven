---
type: reference
---

# Dashboard files

A dashboard is one YAML file, `<name>.dashboard.yml`, that lists parameters and rows of widgets. Each widget reads a
metric from the [semantic layer](../metadata/semantic-layer.md) or runs its own SQL. This page is the reference for
the file format, version 1.

!!! note "What exists today"
    The server validates, stores, publishes and [runs](../querying/dashboards.md) dashboard files through the
    [REST API](rest-api.md#dashboards), and publishes the format's JSON Schema at `GET /api/dashboard-schema`.
    Dashboards do not show in the web app.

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
| `title` | Yes | Up to 120 characters. |
| `description` | No | Up to 2,000 characters. |
| `labels` | No | Up to 20 short labels, for finding dashboards. |
| `parameters` | No | Up to 8 [parameters](#parameters), by name. |
| `rows` | Yes | 1 to 20 [rows](#rows-and-widths) of widgets. |

Every key in the file must be one this page lists. An unknown key is an error, never ignored, so a typo such as `widht`
is reported with the key it probably meant.

## Parameters

A parameter is a control at the top of the dashboard. Its name is lowercase letters, digits and `_`, starting with a
letter, and widgets refer to it as `$name`.

### Time range parameters

```yaml
period:
  type: time_range
  label: Period
  default: last_30_days
```

`default` is a preset or a window written the way the semantic layer takes one, such as
`{kind: last_complete, grain: month, n: 3}`. Without a default the parameter starts at all time.

| Preset | Window |
|---|---|
| `today` | Today |
| `last_7_days`, `last_30_days`, `last_90_days` | That many days, ending today |
| `last_12_months` | The 12 complete months before this one |
| `week_to_date`, `month_to_date`, `quarter_to_date`, `year_to_date` | From the start of the current period to today |
| `last_week`, `last_month`, `last_quarter`, `last_year` | The previous complete period |

A time range parameter applies only where a widget's query says `time_range: $name`. A six-month trend can sit beside a
month-to-date number on the same dashboard. Dates are worked out in the workspace's
[time zone](../access/workspaces.md#time-zone).

### Dimension parameters

```yaml
region:
  type: dimension
  label: Region
  model: orders
  dimension: region
  default: EMEA
```

A dimension parameter holds one value of one dimension, or none. While it is set, it filters every query widget over the
same `model`, with no extra YAML, except a widget that:

- lists it under `ignore`,
- shows that dimension itself (a bar chart of regions keeps all its bars when a region is picked), or
- has a metric that cannot reach that dimension.

With `multiple: true` it holds a list of up to 100 values, and a widget keeps the rows matching any of them. Its
`default` can then be a list:

```yaml
customers:
  type: dimension
  label: Customers
  model: orders
  dimension: customer
  multiple: true
  default: [acme, globex]
```

Each value is at most 200 characters, and their order does not matter.

### Range parameters

```yaml
amount:
  type: range
  label: Order amount
  min: 0
  max: 500
  step: 10
  default: [0, 200]
```

A range holds two numbers, a low end and a high end, both inclusive, between `min` and `max`. `step` is how far one
notch of the slider moves, 1 if left out. `default` is `[low, high]`; without one the range starts at its whole span.

Only an [SQL widget](#sql-widgets) can use a range, by binding `$amount.min` and `$amount.max`. When `min`, `max` and
`step` are whole numbers, both ends are whole numbers too. A value past `min` or `max` is moved to that end, and the
dashboard says so above its widgets. A low end above the high end is refused.

### Boolean parameters

```yaml
this_year:
  type: boolean
  label: This year only
  default: false
```

A boolean is a switch, `true` or `false`, shown as a checkbox. `default` is `false` if left out. Only an
[SQL widget](#sql-widgets) can use it, by binding `$this_year`.

A query widget is never filtered by a range or a boolean, and says so once either is off its default.

## Rows and widths

A row holds 1 to 8 widgets side by side, on a 12-column grid. `width` is a widget's share of the 12 columns. Widgets
without a width split whatever is left equally, and a row's widths must leave at least one column for each of them.
Every widget keeps at least 14rem (224px): where the row is too narrow for that, as on a phone or in the editor's
preview, a widget wraps onto a line of its own and takes the line's full width.

A dashboard holds at most 40 widgets. Every widget runs when the dashboard opens, so above 16 it opens slowly and
validation says so as a warning.

## Widgets

Every widget has an `id`, unique in the dashboard, and a `type`. Data widgets also have a `title`, an optional
`description` and an optional `width`.

| Type | With `query`, the query must have | It draws |
|---|---|---|
| `kpi` | One metric, no dimensions, no grain | One number. `compare: previous_period` or `previous_year` adds the same number for an earlier window and the change. |
| `line` | A grain, any metrics, and at most one dimension, which needs exactly one metric | Time across, one line per metric or per value of the dimension. Up to 5,000 rows, the latest periods first. |
| `bar` | Exactly one dimension, no grain, `limit` at most 50 | One bar group per value, largest first, at most 50. |
| `table` | Anything, `limit` at most 1,000 | The rows, dimensions first. Up to 1,000 rows. |
| `text` | No query; `markdown` instead | A heading or a note. |

A data widget reads from exactly one of:

- `query`: a metric query, the same object the [semantic compile endpoint](rest-api.md#semantic-layer) takes. Its
  `time_range` can be `$name` instead of a window. This is the preferred form, because the metric means the same thing
  on every dashboard and carries its own format, such as a currency.
- `sql`: inline SQL, up to 20,000 characters, checked and granted like any other query.

How a widget draws follows from its type and its query. A file can add [axis titles and ranges](#axes). An SQL widget
can add [column formats](#formats), and an SQL line [series styles](#series-styles) and [markers](#markers), which its
rows supply. Bars stack when every metric adds up (a `sum` or `count`) and shares one format, so the stack's height is a
real total. Bars run horizontally, ranked, unless the query orders them by their own category.

### SQL widgets

An SQL widget uses `$name` placeholders, as [query parameters](rest-api.md#query-parameters) do, and `params` says which
dashboard parameter each placeholder takes:

| Binding | Value |
|---|---|
| `$region` | The dimension parameter's value, or `NULL` while it is unset |
| `$customers` | With `multiple: true`, the values as a `VARCHAR[]` list, or `NULL` while none is chosen |
| `$period.start` | The first day of the window, a `DATE` |
| `$period.end` | The first day after the window, a `DATE`, so compare with `<` |
| `$amount.min`, `$amount.max` | A range's low and high ends, both inclusive and never `NULL`: a `BIGINT` for a whole-number range, a `DOUBLE` otherwise |
| `$this_year` | A boolean's value, a `BOOLEAN` |

While a time range is all time, both of its dates are `NULL`. Write the filter so that `NULL` means no filter, as the
example does. An SQL widget is filtered only by what `params` binds, so it takes no `ignore`.

A list compares with `list_contains`. Its values are text, so compare a number column as `CAST(order_id AS VARCHAR)`.
With the three parameters above:

```yaml
- id: orders
  type: table
  title: Orders
  sql: |
    SELECT order_id, customer, amount, ordered_on
    FROM sales.analytics.orders
    WHERE ($customers IS NULL OR list_contains($customers, customer))
      AND amount BETWEEN $low AND $high
      AND (NOT $this_year OR year(ordered_on) = year(current_date))
    ORDER BY amount DESC
  params:
    customers: $customers
    low: $amount.min
    high: $amount.max
    this_year: $this_year
```

`customer IN $customers` does not work: DuckDB reads `IN` with a list as one value to compare, and the query fails. A
file that compares a list parameter with `IN` is refused, with the `list_contains` form in the message.

`kpi`, `line` and `bar` SQL widgets name the result columns to draw, in `columns`:

| Type | `columns` |
|---|---|
| `kpi` | `{value: total}` |
| `line` | `{x: day, y: [revenue, cost]}`, or `{x: day, y: [revenue], series: region}` for a line per region. With `series`, also `color` and `dash`: see [series styles](#series-styles) |
| `bar` | `{x: country, y: [revenue]}` |

A `table` shows every column, so it takes no `columns`. A query widget takes no `columns` either.

A line's `x` axis follows its column's type:

| `x` column | Axis | Order |
|---|---|---|
| `DATE` or `TIMESTAMP`, or text that is all ISO dates such as `2026-03-01` | Time | Oldest first |
| A number: an integer, `DECIMAL`, `DOUBLE`, `FLOAT` or `REAL`, such as a week | Numbers, drawn to scale | Smallest first |
| Other text | Categories | As the SQL returns them, so give it an `ORDER BY` |

A line's value axis runs from its lowest value to its highest, rounded out to whole steps, so lines far from zero keep
their shape. A bar's value axis starts at zero, as a bar's length is its value. `y_axis` can fix either: see
[Axes](#axes).

An SQL widget reads up to 5,000 rows for a line, 50 for a bar and 1,000 for a table. When the SQL returns more, a line
or bar draws the first rows and says under the chart that it is incomplete. A query widget asks for no more than that
in the first place: a line or bar whose query stops at that limit says the chart may be incomplete, unless the file set
the `limit`.

### Formats

An SQL widget's columns have no metric to say how they read, so `formats` says it, by column name, for up to 20
columns:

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
under the widget. A query widget's columns follow their metrics, so it takes no `formats`.

```yaml
- id: wait_times
  type: table
  title: Wait times
  sql: SELECT store, wait_time, share FROM sales.analytics.waits;
  formats:
    wait_time: {label: Wait time, format: duration, style: clock, decimals: 3}
    share: {format: percent, decimals: 1}
```

### Series styles

A line split by `series` draws its 8 largest series by total, each in a palette colour that follows the series' value.
`series_limit`, from 1 to 24, sets how many it draws. Past 8, the rest draw grey and the widget says so. A line with
more series than its limit draws the largest, and its table view has them all.

An SQL line can take each series' look from its rows instead:

| `columns` key | The column holds | Accepted values |
|---|---|---|
| `color` | Each series' colour | `#rrggbb` or `#rgb`, with or without the `#`, in either case |
| `dash` | Each series' line style | `solid` or `dotted`. `dashed` is reserved for a period the window holds only in part. |

A series draws in the first value its rows give. A series with its own colour takes no palette colour, so 22 stores in
their region colours all draw in colour, and two stores sharing a colour stay apart when one is `dotted`. Colours are
drawn as given, in both themes. While you preview a file or view its draft, the widget names any colour under 3:1
contrast on either theme's background. It also names two series in nearly one colour and the same line style. A value
that is not a colour, a style other than `solid` or `dotted`, and a series whose value changes are named under the
widget on every view.

```yaml
- id: wait_times
  type: line
  title: Wait times
  series_limit: 22
  sql: |
    SELECT week, store, seconds, region_colour, IF(rank_in_region = 1, 'solid', 'dotted') AS style
    FROM sales.analytics.waits;
  columns: {x: week, y: [seconds], series: store, color: region_colour, dash: style}
```

### Markers

An SQL line's `markers` list, of up to 4, marks points and names lines from result columns:

| Marker | Keys | Draws |
|---|---|---|
| A point layer | `when`, a `BOOLEAN` column; optional `label`, `size` (a number column) and `tooltip` (up to 5 columns) | A dot on each line wherever `when` is true, from 3 to 6 pixels across as `size` grows. The tooltip names the layer's `label`, or the column, and lists the `tooltip` columns. |
| An end label | `at: last` and `label`, a column; at most one, and the line needs `series` | Each series' first `label` value beside its last point, nudged apart so none overlap. The labels replace the legend, and the chart grows until they fit. |

A marker whose column the result lacks, or whose `when` is not `BOOLEAN`, is left out and named under the widget. A
query widget's line takes no markers.

```yaml
  markers:
    - {when: on_promotion, label: Promotion, size: discount, tooltip: [discount]}
    - {at: last, label: store_code}
```

### Axes

A `line` or `bar` can title its axes and fix its value axis:

| Key | On a line | On a bar |
|---|---|---|
| `x_axis.title` | Under the x axis | By the category axis |
| `x_axis.tick_interval` | The step between ticks on a number axis, such as `5` for every fifth week. SQL lines only. | Not taken |
| `y_axis.title` | Above the value axis | By the value axis |
| `y_axis.tick_interval` | The step between value ticks | The step between value ticks |
| `y_axis.min`, `y_axis.max` | Where the value axis starts and ends, instead of fitting the data. `min` must be below `max`. | `max` only, above zero, as a bar starts at zero |

A bar's `x_axis` is its category axis and its `y_axis` its value axis, whichever way the bars run. A point or bar past a
pinned end is cut off at the axis, and the widget says how many were. A `tick_interval` is left out, and the widget says
so, when its axis is not a number or when it would put more than 50 ticks on the axis. A single series of 12 bars or
fewer carries each value at its tip and draws no value axis, unless `y_axis` sets `max` or `tick_interval`.

```yaml
- id: wait_times
  type: line
  title: Wait times
  sql: SELECT week, wait_time FROM sales.analytics.waits;
  columns: {x: week, y: [wait_time]}
  x_axis: {title: Week, tick_interval: 5}
  y_axis: {title: Wait time, min: 75, max: 110}
```

### Text widgets

`markdown` is up to 4,000 characters. A text widget shows no images and no HTML. Links go to `https://` addresses or
to a page of this DuckHaven, written as a path such as `/acme/catalog`.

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

- [Semantic layer](../metadata/semantic-layer.md): the models, metrics and dimensions widgets read.
- [Dashboards](../querying/dashboards.md): what happens when a dashboard is viewed.
- [REST API](rest-api.md#dashboards): storing, editing, publishing and running dashboards.
- [Errors](errors.md#dashboards): `invalid_dashboard`, `unsupported_spec_version` and the rest.
