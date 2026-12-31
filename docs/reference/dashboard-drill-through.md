---
type: reference
---

# Dashboard drill through

A data widget's `drill_through` sets what lies behind its marks: the records that add up to one, and links to other
dashboards or addresses.

Readers reach both from the [menu of a mark](../querying/explore-dashboards.md#see-what-is-behind-a-mark). Each example
below is a whole widget: put it under `rows:` → `- widgets:` in a dashboard file.

## Keys

| Key | Widgets | Value |
|---|---|---|
| `records` | Query widgets | `false` turns records off. They are on by default. |
| `columns` | Query widgets | Up to 50 columns of the metrics' table that records show, in order. All of them by default. |
| `sql` | SQL widgets | One `SELECT` returning the rows behind a mark. An SQL widget without it has no records. |
| `params` | SQL widgets | What each `$name` in `sql` takes: a column of the widget's result, or a `$parameter`. |
| `links` | All data widgets | Up to five [links](#links). |

## Records

The records of a query widget are rows of the table its metrics are defined on. They take the widget's filters and time
window, the values of the mark, the steps drilled and the metric's own filter, so a `sum` or a `count` over them equals
the number on the mark. Where a mark stands for one of several metrics, they are that metric's rows.

Records show 100 rows to a page, newest first where the table has a time dimension, and sort and search every row. They
run as the person asking, under the same grants and in the same History as the widget. A column of the table that no
dimension or metric names shows too: name `columns` to leave some out.

```yaml
id: by_country
type: bar
title: Revenue by country
query: {model: sales, metrics: [revenue], dimensions: [country]}
drill_through:
  columns: [order_id, customer, amount]
```

An SQL widget writes the query for its records. In this one, a click on a customer's bar offers that customer's orders:

```yaml
id: spend
type: bar
title: Spend by customer
sql: SELECT customer, sum(amount) AS spend FROM sales.analytics.orders GROUP BY ALL ORDER BY spend DESC
columns: {x: customer, y: [spend]}
drill_through:
  sql: SELECT * FROM sales.analytics.orders WHERE customer = $who ORDER BY order_id
  params: {who: customer}
```

A widget with `params` from a column offers records from a mark only, not from the widget's own menu.

## Links

Each entry of `links` has a `label`, up to 60 characters, and one of `dashboard` or `url`.

| Key | Value |
|---|---|
| `label` | What the menu calls the link. |
| `dashboard` | The `name` of a dashboard in the same workspace. |
| `params` | With `dashboard`: that dashboard's parameters, each from a result column or a `$parameter` of this one. |
| `url` | An `https://` address or a DuckHaven path, with `{column}` standing for the mark's value of a column. |

A column is a dimension, a `drill_down` level, a metric or the grain of a query widget, and a result column of an SQL
widget. A link that names a column the mark has no value for is not offered. A link that names no column is also in the
widget's own menu.

A link to a dashboard opens it with a **Back to …** button. A period, such as a month, arrives as its first and last
day, which a `time_range` parameter takes. A `$parameter` passes the value it holds, and an unset one leaves the other
dashboard's default.

A `url` takes `{column}` in its path and query, and each value is encoded into its place. An `https://` address opens in
a new tab, and a DuckHaven path in the same one.

```yaml
id: by_country
type: bar
title: Revenue by country
query: {model: sales, metrics: [revenue], dimensions: [country]}
drill_through:
  links:
    - {label: Country report, dashboard: country-report, params: {country: country}}
    - {label: Look up, url: "https://en.wikipedia.org/wiki/{country}"}
```

## Related

- [Explore a dashboard's data](../querying/explore-dashboards.md): the menu that offers records and links.
- [Dashboard files](dashboard-spec.md): widgets, parameters and what a click does.
- [Dashboard run endpoint](rest-api/dashboard-runs.md): asking for records over the API.
