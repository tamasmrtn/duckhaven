---
type: reference
---

# Dashboard parameters

A dashboard parameter is a filter above a dashboard's widgets, which they read as `$name`. This page lists each kind,
its keys, where its choices come from, how an SQL widget binds it and how text shows its value.

A [dashboard file](dashboard-spec.md) declares up to 8 parameters under `parameters`. A name is lowercase letters,
digits and `_`, starting with a letter.

| Kind | Holds | Filters |
|---|---|---|
| [`time_range`](#time-range-parameters) | A window of days | Query widgets that say `time_range: $name`, and SQL widgets that bind its dates |
| [`dimension`](#dimension-parameters) | One value of a semantic model's dimension, or a list | Every query widget over its model, and SQL widgets that bind it |
| [`select`](#select-parameters) | One value, or a list, from the rows of a query | SQL widgets that bind it |
| [`range`](#range-parameters) | Two numbers, both ends inclusive | SQL widgets that bind its ends |
| [`boolean`](#boolean-parameters) | `true` or `false` | SQL widgets that bind it |

## Time range parameters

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

The page's address and a [run request](rest-api/dashboard-runs.md#running-a-dashboard) also take two dates, both
included, such as `2026-01-01..2026-01-31`.

A time range parameter applies only where a widget's query says `time_range: $name`. A six-month trend can sit beside a
month-to-date number on the same dashboard. Dates are worked out in the workspace's
[time zone](../access/workspaces.md#time-zone).

## Dimension parameters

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

Each value is at most 200 characters, and their order does not matter. Its filter lists the values the data holds:
see [where choices come from](#where-choices-come-from).

## Select parameters

```yaml
month:
  type: select
  label: Month
  required: true
  options:
    sql: |
      SELECT DISTINCT strftime(ordered_on, '%Y-%m') AS value,
             strftime(ordered_on, '%B %Y') AS label
      FROM sales.analytics.orders
      ORDER BY value DESC
```

A select holds one value from the rows of a query the file writes. It needs no semantic model.

| Key | Required | Meaning |
|---|---|---|
| `options` | Yes | `{sql, params}`: one `SELECT` with a `value` column, and a `label` column to show in its place if you like. `params` binds [other parameters](#where-choices-come-from). |
| `multiple` | No | Holds a list of up to 100 values instead of one. |
| `default` | No | One value, or with `multiple: true` a list of them. Left out, it holds none. |
| `required` | No | `true`: never empty. With no value chosen, the view takes the first option. Not with `multiple`. |
| `label` | No | The filter's name on the page, up to 80 characters. |

The options come in the query's order, so the example opens on the latest month. Everything that binds a required
select waits for its first option, then runs in the same view. If the query returns no rows or fails, the select holds
`NULL`. A row whose `value` is `NULL` is left out. A value the address holds that the options lack is applied as given,
and the list marks it **not offered**.

## Range parameters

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

When `min`, `max` and `step` are whole numbers, both ends are whole numbers too. A value past `min` or `max` is moved to
that end, and the dashboard says so above its widgets. A low end above the high end is refused.

`bounds` narrows the slider to what the data spans for the view, such as the amounts of the month chosen:

```yaml
amount:
  type: range
  label: Order amount
  min: 0
  max: 500
  bounds:
    sql: |
      SELECT min(amount) AS min, max(amount) AS max
      FROM sales.analytics.orders
      WHERE strftime(ordered_on, '%Y-%m') = $month
    params:
      month: $month
```

Its first row's `min` and `max` columns become the slider's ends, kept inside the file's `min` and `max`; a whole-number
range rounds them inward. The ends the SQL receives stay inside the file's `min` and `max`. A bounds query that returns
no row or a `NULL` end, or whose span lies wholly outside the file's, leaves the slider at the file's ends.

## Boolean parameters

```yaml
this_year:
  type: boolean
  label: This year only
  default: false
```

A boolean is a switch, `true` or `false`, shown as a checkbox. `default` is `false` if left out.

A query widget is never filtered by a range, a select or a boolean, and says so while one is set.

## Where choices come from

A filter's choices are read when the dashboard opens, as the viewer, with the widgets:

| Kind | Lists |
|---|---|
| `dimension` | The dimension's distinct values, in order, without `NULL` |
| `select` | The rows of its `options` query |
| `range` with `bounds` | The two ends of its `bounds` query |

- A list holds up to 1,000 choices. Past that it says so, and its search finds only those listed.
- The viewer's [grants](../access/scoped-access.md) apply, so each viewer sees the choices they may read. A viewer who
  may not read what a list reads types values instead.
- A dimension's list narrows to the other dimension parameters set on the same model, where its dataset reaches theirs:
  a status list on orders follows the country chosen, while a country list on customers does not follow a status. Its
  own value never narrows it.
- The SQL of `options` and `bounds` can bind other parameters, so a list can follow another. It waits for their
  values, and never binds its own, directly or through another's query. The customers of the month chosen:

  ```yaml
  customer:
    type: select
    multiple: true
    options:
      sql: |
        SELECT DISTINCT customer AS value
        FROM sales.analytics.orders
        WHERE strftime(ordered_on, '%Y-%m') = $month
        ORDER BY value
      params:
        month: $month
  ```

- When a filter changes, a list that follows it drops the chosen values it stops offering.

## Binding parameters in SQL

An [SQL widget](dashboard-spec.md#sql-widgets) uses `$name` placeholders, as [query
parameters](rest-api/queries.md#query-parameters) do, and `params` says which dashboard parameter each placeholder
takes. So do `options` and `bounds`.

| Binding | Value |
|---|---|
| `$region` | The dimension parameter's value, or `NULL` while it is unset |
| `$customers` | With `multiple: true`, the values as a `VARCHAR[]` list, or `NULL` while none is chosen |
| `$month` | A select's value, or `NULL` while none is chosen; with `multiple: true`, a `VARCHAR[]` list |
| `$period.start` | The first day of the window, a `DATE` |
| `$period.end` | The first day after the window, a `DATE`, so compare with `<` |
| `$amount.min`, `$amount.max` | A range's low and high ends, both inclusive and never `NULL`: a `BIGINT` for a whole-number range, a `DOUBLE` otherwise |
| `$this_year` | A boolean's value, a `BOOLEAN` |

While a time range is all time, both of its dates are `NULL`. Write the filter so that `NULL` means no filter. An SQL
widget is filtered only by what `params` binds, so it takes no `ignore`.

A list compares with `list_contains`. Its values are text, so compare a number column as `CAST(order_id AS VARCHAR)`.
With the parameters above:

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

## Parameter values in text

`$name` in these shows the parameter's value in the view on screen:

- the dashboard's `title` and `description`, which also name the browser tab;
- a widget's `title` and `description`;
- a [text widget's](dashboard-spec.md#text-widgets) `markdown`.

```yaml
title: Wait times, $season
```

With the season select on Summer, the page reads **Wait times, Summer**.

| Kind | Shows |
|---|---|
| `dimension`, `select` | The value, or its `label` where the `options` query has one. A list names three values, then how many more: `Berlin, Lisbon, Paris and 2 more`. `All` while nothing is chosen. |
| `range` | Both ends: `20–40` |
| `boolean` | `On` or `Off` |
| `time_range` | The window in words: `Last 30 days: 15 Oct – 13 Nov 2026` |

- A value longer than 80 characters is cut short with `…`. A required select shows `…` until its first option arrives.
- `$$` is a dollar sign: `$$5` shows `$5`. A `$` followed by anything but a lowercase letter shows as written.
- A `$name` that is not one of the file's parameters shows as written, and validation warns about it.
- In Markdown, code spans, code blocks and link targets show as written. A value is inserted as plain text, never as
  formatting or a link.
- Where no view runs, such as the list of dashboards, each `$name` shows as the parameter's `label`.

## Related

- [Dashboard files](dashboard-spec.md): the rest of the file format.
- [Dashboards](../querying/dashboards.md#filtering-a-dashboard-in-the-app): the filters as a viewer uses them.
- [REST API](rest-api/dashboards.md#dashboards): the `parameter` events a run streams.
