---
type: reference
---

# Distribution, grid and flow charts

A `histogram` or `boxplot` widget shows how values spread, a `heatmap` colours a grid or a calendar, a `treemap` or
`sunburst` nests parts in a whole, and a `sankey` draws flows.

DuckDB counts, summarises and links the rows in the widget's own query, so these charts read every row of it. Each
example below is a whole widget that runs without tables: put it under `rows:` → `- widgets:` in a dashboard file.

## Shared keys

| Key | `histogram` | `boxplot` | `heatmap` | `treemap`, `sunburst` | `sankey` |
|---|---|---|---|---|---|
| `colors` | `color` instead | By category, or `color` | `color_scale` instead | By outermost part | By node |
| `palette` | No | No | No | Yes | Yes |
| `color_rules` | Yes | Yes | Yes | Yes | No |
| `labels` | `show` | No | `show` | `show`, `content` | `show` |
| `tooltip` | `mode` | `mode` | `mode`, `columns` | `mode` | `mode` |
| `reference_lines`, `reference_bands` | A `value` | A `value` | No | No | No |
| `height`, `formats` | Yes | Yes | Yes | Yes | Yes |

A query widget takes no `query.limit`, since each of these charts adds up or counts every group, and only a heatmap
takes `query.order_by`. [Chart options](dashboard-chart-options.md#options-every-chart-takes) says what the shared keys
hold. **View as table** in the widget's menu lists what the chart draws: the bins, the quartiles, the cells, the parts
or the flows. The arrow keys read a focused chart mark by mark.

## Histogram

**Draws:** a bar over each range of values, as high as the number of values in it.

**Query:** one metric, with a dimension or a `grain` to take a value each of, such as revenue per customer. Two
dimensions give a value per combination.

**SQL `columns`:** `{value}`, one row per value.

| Key | Value |
|---|---|
| `bins` | The number of bins between the smallest and largest value, 1 to 100 |
| `bin_width` | How wide each bin is, in place of `bins` |
| `cumulative` | `true` adds to each bar those before it |
| `percent` | `true` draws shares of the values in place of counts |
| `color` | The bars' colour |
| `x_axis` | `title`, `rotate`, `grid` |
| `y_axis` | `title`, `tick_interval`, `max`, `grid` |

Without `bins` or `bin_width`, a histogram picks 5 to 50 bins of a round width (1, 2, 2.5 or 5 times a power of ten, and
at least 1 for whole numbers). A bin holds its lower edge and not its upper one, apart from the last, which holds both.
A `bin_width` that needs more than 200 bins is widened, and the widget says so. Missing and infinite values are not
counted, and the widget says how many. A `color_rules` condition reads `bin_start`, `bin_end`, `count`, `share`,
`cumulative` or `cumulative_share`, and a reference line takes `axis: x` for a value or `y` for a count.

```yaml
- id: order_sizes
  type: histogram
  title: Order sizes
  sql: SELECT (i * 37) % 400 AS amount FROM range(500) AS t(i);
  columns: {value: amount}
  bin_width: 50
  reference_lines:
    - {axis: x, value: 150, label: Target}
```

## Boxplot

**Draws:** for each category, a box from the lower to the upper quartile with a line at the median, whiskers, and a dot
for each outlier.

**Query:** one metric. The last dimension, or the `grain`, is what each value is one of. A dimension before it makes a
box per value.

**SQL `columns`:** `{value, category}`, one row per value. Leave out `category` for one box.

| Key | Value |
|---|---|
| `style` | `box` (the default) or `violin`, which also draws the outline of each spread |
| `outliers` | `false` stretches the whiskers to the smallest and largest values and draws no dots |
| `sort` | `category_asc` (the default), `category_desc`, `value_asc` or `value_desc`, by median |
| `orientation` | `vertical` (the default) or `horizontal` |
| `x_axis` | The category axis: `title`, `rotate`, `date_format` |
| `y_axis` | The value axis, as a [line's](dashboard-chart-options.md#axes) |

An outlier lies more than 1.5 times the box's height past the box, and a box lists its 100 furthest. A boxplot draws up
to 50 boxes. A `color_rules` condition reads the category, `count`, `min`, `q1`, `median`, `q3` or `max`.

```yaml
- id: delivery_time
  type: boxplot
  title: Delivery time by region
  sql: |
    SELECT ['North', 'South', 'West'][1 + i % 3] AS region, 20 + (i * 13) % 45 + i % 3 * 5 AS minutes
    FROM range(300) AS t(i);
  columns: {value: minutes, category: region}
  reference_lines:
    - {value: 60, label: Promise}
```

## Heatmap

**Draws:** a cell for each pair of values, or a day in a calendar, coloured by a number.

**Query:** one metric over two dimensions, across then down, or over a `grain` and one dimension. With
`layout: calendar`, one metric over `grain: day`.

**SQL `columns`:** `{x, y, value}`, or `{x, value}` for a calendar, where `x` is a date.

| Key | Value |
|---|---|
| `layout` | `grid` (the default) or `calendar`, which lays days out in weeks, a row per year |
| `color_scale` | The colours values read as: see [colour scales](#colour-scales) |
| `x_axis` | `title`, `rotate`, `date_format`. A calendar takes none. |
| `y_axis` | `title`. A calendar takes none. |

Cells say their values up to 100 cells, or as `labels: {show: ...}` asks, where the value fits. A heatmap draws up to
10,000 cells and a calendar its last 5 years. A pair with no row is left empty.

```yaml
- id: visits
  type: heatmap
  title: Visits by day and hour
  sql: |
    SELECT d.day, h.hour, (d.n * 7 + h.hour * 13) % 90 AS visits
    FROM (VALUES (1, 'Mon'), (2, 'Tue'), (3, 'Wed')) AS d(n, day), range(9, 18) AS h(hour)
    ORDER BY d.n, h.hour;
  columns: {x: hour, y: day, value: visits}
```

## Treemap and sunburst

**Draws:** a `treemap` as nested rectangles and a `sunburst` as nested rings, each part as large as its value.

**Query:** one metric over 1 to 3 dimensions, the outermost first. The metric has to add up, a `sum` or a `count`, since
a part is the sum of what it holds.

**SQL `columns`:** `{levels, value}`, with 1 to 3 level columns.

| Key | Value |
|---|---|
| `color_scale` | Colours each innermost part by its value, in place of a hue per outermost part |
| `colors`, `palette` | The outermost parts' colours. Not with `color_scale`. |

Click a part that holds parts, or select it with the arrow keys and press Enter, to draw that part alone. The names over
the chart, or Escape, lead back. A chart draws up to 2,000 innermost parts and sums the rest into **Other**. A value at
or below 0 takes no area, and the widget says how many there are. A `color_rules` condition reads a level or the value.

```yaml
- id: revenue_by_place
  type: treemap
  title: Revenue by place
  sql: |
    SELECT * FROM (VALUES
      ('Europe', 'Berlin', 510), ('Europe', 'Paris', 390), ('Asia', 'Tokyo', 450), ('Asia', 'Pune', 160)
    ) AS t(continent, city, revenue);
  columns: {levels: [continent, city], value: revenue}
```

## Sankey

**Draws:** a node for each thing and a band for each flow between two, as wide as the flow.

**Query:** one metric that adds up, over 2 to 4 dimensions. Each dimension is a stage, so one name in two stages is two
nodes.

**SQL `columns`:** `{source, target, value}`, a row per flow, or `{levels, value}` with 2 to 4 stage columns.

| Key | Value |
|---|---|
| `orientation` | `horizontal` (the default) or `vertical` |
| `align` | `justify` (the default), `left` or `right`: where nodes that start or end nothing sit |
| `link_color` | The colour a flow takes: `gradient` (the default), `source` or `target` |

A sankey draws up to 500 flows, the largest first. A flow at or below 0 is not drawn, and with `source` and `target`
neither is one that would loop back; the widget says how many were left out.

```yaml
- id: signups
  type: sankey
  title: From channel to plan
  sql: |
    SELECT * FROM (VALUES
      ('Ads', 'Trial', 'Paid', 320), ('Ads', 'Trial', 'Lost', 540), ('Search', 'Demo', 'Paid', 260)
    ) AS t(channel, step, outcome, users);
  columns: {levels: [channel, step, outcome], value: users}
```

## Colour scales

A `heatmap`, `treemap` or `sunburst` takes `color_scale`. The chart shows the scale under the plot.

| Key | Value |
|---|---|
| `type` | `sequential` (the default), one hue from little to much, or `diverging`, two hues about a middle |
| `colors` | 2 to 7 stops from lowest to highest; a diverging scale needs at least 3 |
| `min`, `max` | The values the first and last colours stand for. By default the data's own. |
| `mid` | The value a diverging scale's middle stands for. The default is 0. |
| `show` | `false` leaves the scale out |

A diverging scale with neither `min` nor `max` runs the same distance either side of `mid`.

## Related

- [Pie, scatter and other chart types](dashboard-chart-types.md): the other charts drawn as shapes.
- [Chart options](dashboard-chart-options.md): the shared keys, and those of lines, areas, bars and combos.
- [Dashboard files](dashboard-spec.md): the rest of the file format.
- [Dashboards](../querying/dashboards.md#reading-a-chart): tooltips, the legend and zoom for readers.
