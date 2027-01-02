---
type: reference
---

# Pie, scatter and other chart types

A `pie`, `scatter`, `funnel`, `waterfall`, `gauge` or `radar` widget draws what a line or a bar does not, and a `kpi`
can add a target and its history.

Each example below is a whole widget that runs without tables: put it under `rows:` → `- widgets:` in a dashboard file.
[Chart options](dashboard-chart-options.md#options-every-chart-takes) says what the shared keys hold.

## Shared keys

| Key | `pie` | `scatter` | `funnel` | `waterfall` | `gauge` | `radar` |
|---|---|---|---|---|---|---|
| `colors` | By slice | By series | By stage | `increase`, `decrease`, `total` | `color` instead | By series or column |
| `palette` | Yes | Yes | Yes | For `total` | No | Yes |
| `color_rules` | Yes | Yes | Yes | Yes | No | No |
| `legend` | Yes | Yes | No | `show`, `position` | No | Yes |
| `labels` | Yes | Point names | Yes | `show` | No | `show` |
| `tooltip` | `mode`, `columns` | `mode`, `columns` | `mode`, `columns` | `mode`, `columns` | No | `mode` |
| `reference_lines`, `reference_bands`, `annotations` | No | Yes | No | Yes | No | No |
| `zoom` | No | Yes | No | No | No | No |
| `height`, `formats` | Yes | Yes | Yes | Yes | Yes | Yes |

`tooltip: {mode: none}` turns the tooltip off. Every value a chart draws is also in the widget's table view, under
**View as table** in its menu, and the arrow keys read a focused chart mark by mark, apart from a gauge, whose text
alternative says its value.

## Pie

**Draws:** a slice for each category, sized by its share of the whole.

**Query:** one metric and one dimension, with no `grain` and no `limit`.

**SQL `columns`:** `{label, value}`

| Key | Value |
|---|---|
| `donut` | `true` leaves the middle open |
| `total` | `true` writes the sum in the hole. Needs `donut: true`. |
| `top` | The slices drawn, the largest first, 1 to 24. The default is 8. |
| `other` | `true` sums the rest into an **Other** slice. The default is `true` for a metric that adds up and for SQL. |
| `sort` | `value_desc` (the default), `value_asc`, `category_asc` or `category_desc` |

Without `labels`, each of up to 8 slices says its share. With it, `content` is `value` (the default), `percent` or
`name`. A value below 0 has no slice, and the widget says so.

```yaml
- id: revenue_share
  type: pie
  title: Revenue by product
  sql: |
    SELECT * FROM (VALUES ('Desks', 420), ('Chairs', 380), ('Lamps', 160), ('Rugs', 40))
      AS t(product, revenue);
  columns: {label: product, value: revenue}
  donut: true
  total: true
  colors: {Desks: "#2563eb"}
```

## Scatter

**Draws:** a point for each row or dimension value, placed by two numbers.

**Query:** `metrics` are x, then y, then optionally the size of a point. The first dimension gives a point per value,
and a second one colours them.

**SQL `columns`:** `{x, y, size, series, label}`, of which `x` and `y` are required. `x` is a number, a time or text.

| Key | Value |
|---|---|
| `x_axis` | `title`, `rotate`, `grid`, `date_format` for a time, and `tick_interval`, `min`, `max` and `scale` for a number |
| `y_axis` | As a [line's](dashboard-chart-options.md#axes) |
| `trend` | `{type: linear}` or `{type: moving_average, window: 3}`, fitted per series. Not for a text x. |
| `series_limit` | The series drawn, the largest by total y first, 1 to 24. The default is 8. |
| `zoom` | `true` or `false`. By default a scatter of more than 10 points zooms. |

A larger `size` draws a point of larger area. `labels: {show: true}` writes each point's `label` beside it, leaving out
those that would overlap. An SQL scatter reads up to 10,000 rows and a query one up to 5,000.

```yaml
- id: spend_and_sales
  type: scatter
  title: Spend and sales by shop
  sql: |
    SELECT * FROM (VALUES
      ('Harbour', 'North', 20, 45, 6), ('Station', 'North', 55, 96, 12),
      ('Market', 'South', 30, 41, 5), ('Old Town', 'South', 70, 88, 9)
    ) AS t(shop, region, spend, sales, staff);
  columns: {x: spend, y: sales, series: region, size: staff, label: shop}
  trend: {type: linear}
  x_axis: {title: Marketing spend}
  y_axis: {title: Sales}
  reference_lines:
    - {stat: avg}
```

## Funnel

**Draws:** a stage for each step of a process, narrowing with its count, with each stage's share.

**Query:** several metrics and no dimension, one stage each in the order listed, or one metric and one dimension,
largest first.

**SQL `columns`:** `{stage, value}`, with stages in the order of the rows.

| Key | Value |
|---|---|
| `percent_of` | What a share is of: the `first` stage (the default) or the `previous` one |
| `orientation` | `vertical` (the default) narrows downwards, `horizontal` to the right |

A funnel draws up to 50 stages. A value below 0 has no stage, and the widget says so.

```yaml
- id: checkout
  type: funnel
  title: Checkout
  sql: |
    SELECT * FROM (VALUES ('Visit', 12000), ('Cart', 2100), ('Paid', 610)) AS t(stage, users);
  columns: {stage: stage, value: users}
  percent_of: previous
```

## Waterfall

**Draws:** a bar for each change, starting at the level the one before it reached.

**Query:** one metric over a `grain` or one dimension.

**SQL `columns`:** `{x, y}`, where `y` is each step's change and the steps are in the order of the rows.

| Key | Value |
|---|---|
| `totals` | Up to 20 steps whose value is a level, such as an opening balance. Their bars start at zero. |
| `total` | `true` adds a last bar with the running total |
| `total_label` | What that bar is called. The default is `Total`. |
| `orientation` | `vertical` (the default) or `horizontal` |
| `x_axis` | `title`, `rotate`, `grid`, `date_format` |
| `y_axis` | `title`, `tick_interval`, `max`, `grid` |

Rises draw green and falls red, the other way round for a metric whose polarity is `down_good`. A waterfall shows up to
50 steps of a query's dimension, and up to 1,000 from a `grain` or SQL. A step with no value counts as 0, and the
widget says so.

```yaml
- id: cash
  type: waterfall
  title: Cash over the quarter
  sql: |
    SELECT * FROM (VALUES ('Opening', 1000), ('Sales', 640), ('Refunds', -120), ('Salaries', -380))
      AS t(step, amount);
  columns: {x: step, y: amount}
  totals: [Opening]
  total: true
  total_label: Closing
```

## Gauge

**Draws:** one number as an arc along a scale.

**Query:** one metric, with no dimension and no `grain`.

**SQL `columns`:** `{value}`

| Key | Value |
|---|---|
| `min` | Where the scale starts. The default is 0. |
| `max` | Where the scale ends. Required. |
| `target` | A mark on the scale, between `min` and `max` |
| `bands` | Up to 10 of `{start, end, color}`, drawn as a ring around the arc |
| `color` | The arc's colour |

A value past either end draws at that end; its figure is unchanged, and the widget says so.

```yaml
- id: score
  type: gauge
  title: Service score
  sql: SELECT 72 AS score;
  columns: {value: score}
  max: 100
  target: 80
  bands:
    - {start: 0, end: 40, color: "#dc2626"}
    - {start: 40, end: 70, color: "#d97706"}
```

## Radar

**Draws:** a shape for each series, with a corner on an axis for each value of one column.

**Query:** one dimension gives the axes. A second one gives a shape per value, and takes one metric.

**SQL `columns`:** `{axis, y, series}`: a shape per `y` column, or one `y` column split by `series`.

| Key | Value |
|---|---|
| `max` | Where every axis ends. By default, a round number at or above the largest value. |
| `axis_max` | Where one axis ends, by its name, when the axes measure different things |
| `fill` | `false` leaves the shapes unfilled |
| `series_limit` | The series drawn, the largest first, 1 to 24. The default is 8. |

A radar needs 3 axes to make a shape and draws up to 24. A value below 0 draws at the centre.

```yaml
- id: comparison
  type: radar
  title: How we compare
  sql: |
    SELECT * FROM (VALUES
      ('Speed', 'Ours', 8), ('Price', 'Ours', 6), ('Quality', 'Ours', 9),
      ('Speed', 'Theirs', 6), ('Price', 'Theirs', 8), ('Quality', 'Theirs', 5)
    ) AS t(trait, team, score);
  columns: {axis: trait, y: [score], series: team}
  max: 10
```

## KPI target and history

**Draws:** under a `kpi` number, a progress bar towards a target and a small chart of its history.

| Key | Value |
|---|---|
| `target` | A number to measure against, or `columns: {target: <column>}` for an SQL widget |
| `sparkline` | `{grain, type}`: a query widget's history, one point per `grain` over its `time_range`. `type` is `line` (the default) or `bar`. |
| `columns.sparkline` | An SQL widget's history: a column holding a list, oldest first |
| `color_rules` | Up to 10 of `{when: {column, op, value}, color}`, colouring the number |

The bar runs to the number or the target, whichever is larger, and a mark shows where the target is. It turns green
once the number reaches its target, or red for a metric whose polarity is `down_good`.

A sum or a count is measured against its `target` only in the view the dashboard opens with. Once a filter or a period
changes what the widget reads, the card says **Target 10,000 applies to the unfiltered view** and draws no bar. A
metric that averages, or takes a minimum or a maximum, and a target read from a column, are measured in every view. An
SQL widget with a number as its `target` counts as a sum.

A history needs 2 points and draws its latest 200.

```yaml
- id: revenue
  type: kpi
  title: Revenue
  sql: SELECT 8200 AS revenue, [3100, 4200, 5600, 7400, 8200] AS history;
  columns: {value: revenue, sparkline: history}
  target: 10000
```

For a metric, the same is:

```yaml
- id: revenue
  type: kpi
  title: Revenue
  query:
    model: orders
    metrics: [revenue]
    time_range: {kind: last_complete, grain: month, n: 12}
  target: 100000
  sparkline: {grain: month}
```

## Related

- [Distribution, grid and flow charts](dashboard-distribution-charts.md): histograms, heatmaps, treemaps and more.
- [Chart options](dashboard-chart-options.md): the shared keys, and those of lines, areas, bars and combos.
- [Dashboard files](dashboard-spec.md): the rest of the file format.
- [Style a dashboard's charts](../querying/dashboard-charts.md): a complete dashboard to paste.
- [Dashboards](../querying/dashboards.md#reading-a-chart): tooltips, the legend and zoom for readers.
