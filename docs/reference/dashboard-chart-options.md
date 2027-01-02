---
type: reference
---

# Chart options

A `line`, `area`, `bar` or `combo` widget takes the keys on this page to set its colours, stacking, overlays and axes.
[Style a dashboard's charts](../querying/dashboard-charts.md) shows the common ones in use.
[Pie, scatter and other chart types](dashboard-chart-types.md) and
[Distribution, grid and flow charts](dashboard-distribution-charts.md) cover the other charts.

## Options every chart takes

| Key | Value |
|---|---|
| `colors` | A colour by name, up to 200: a series value, a metric or `y` column, or a category of a single-series bar |
| `palette` | 1 to 24 colours that series take in turn, in place of the built-in eight |
| `color_rules` | Up to 10 of `{when: {column, op, value}, color}`, colouring the bars and points of rows that match. The first that matches wins. |
| `legend` | `{show, position, hidden}`. `position` is `top` (the default), `bottom` or `right`. `hidden` lists series that start off. |
| `labels` | `{show, position, content, totals}`: values written on the chart. `position` is `auto`, `inside` or `outside`. `content` is `value`, `percent` (the share of the x, or of a lone series) or `name`. `totals: true` writes the total past each stack of bars. |
| `tooltip` | `{mode, columns, sort}`. `mode` is `axis` (every series at the point, the default), `item` (the one pointed at) or `none`. `columns` lists up to 5 more result columns. `sort` is `value` or `series`; lines and areas default to `value`. |
| `reference_lines` | Up to 10 lines: `value`, or `stat` (`avg`, `median`, `min`, `max`) with `of` naming one measure; `axis` (`y`, `x`, or `y2` on a combo), `label`, `color`, `dash` (`dashed`, `solid`, `dotted`) |
| `reference_bands` | Up to 5 shaded stretches: `start`, `end`, `axis`, `label`, `color` |
| `annotations` | Up to 20 notes: `x`, `label`, optional `y` to pin a point, `color` |
| `height` | The plot's height, 160 to 800 pixels |
| `zoom` | `true` or `false`. By default a line, area or time combo of more than 10 points zooms. |
| `x_axis`, `y_axis` | See [Axes](#axes) |
| `formats` | How columns read: see [Formats](dashboard-spec.md#formats) |

A colour is `#rrggbb`, or `{light: "#rrggbb", dark: "#rrggbb"}` for one of each theme. A single colour that does not
read at 3:1 on a theme is drawn in the nearest shade of it that does; a pair draws as given. A `stat` follows the
series shown, so hiding one in the legend moves the line.

## Options by type

| Key | `line` | `area` | `bar` | `combo` | Value |
|---|---|---|---|---|---|
| `curve` | Yes | Yes | No | Per measure | `linear`, `smooth` or `step` |
| `points` | Yes | Yes | No | No | `true` dots every point |
| `missing` | Yes | Yes | No | No | An x with no value: `gap` (the default), `zero` or `connect` |
| `trend` | Yes | Yes | No | Yes | `{type: linear}` or `{type: moving_average, window: 3}`, window 2 to 100 |
| `stack` | No | Yes | Yes | No | `none`, `stack` or `percent` |
| `opacity` | No | Yes | No | No | The fill's strength, above 0 up to 1 |
| `orientation` | No | No | Yes | No | `auto`, `vertical` or `horizontal` |
| `sort` | No | No | Yes | No | `value_desc`, `value_asc`, `category_asc` or `category_desc` |
| `top`, `other` | No | No | Yes | No | Keep the 1 to 50 largest categories; `other: true` sums the rest |
| `series_limit` | Yes | Yes | Yes | No | The most series drawn, 1 to 24, 8 if left out |
| `facet` | Yes | Yes | No | No | See [Facets](#facets) |
| `markers` | SQL only | SQL only | No | No | See [Markers](#markers) |
| `measures`, `y2_axis` | No | No | No | Yes | See [Combo measures](#combo-measures) |

An `area` and a split `bar` stack by default when their series add up: SQL series, or a `sum` or `count` metric. `other`
defaults to `true` for a metric that adds up and `false` otherwise, since a sum of averages means nothing. A query
widget with `top` takes no `query.limit`.

## Dashboard style

`style` at the top of the file sets what every chart starts from:

| Key | Value |
|---|---|
| `palette` | As a widget's `palette`, for every chart without its own |
| `colors` | As a widget's `colors`, so one value keeps one colour in every chart |

A series takes the first of: the widget's `colors`, its SQL [colour column](#series-styles), the dashboard's `colors`,
a palette colour that follows the series' value, then grey.

## Combo measures

A combo draws several measures on one x: a `grain`, or one dimension. `measures` says how each metric or `y` column
draws. The first measure is bars and the rest are lines if left out.

| Key | Value |
|---|---|
| `type` | `bar`, `line` or `area` |
| `axis` | `left` (the default) or `right`, with its range and title in `y2_axis` |
| `dash` | `solid` or `dotted`, for a line |
| `curve` | `linear`, `smooth` or `step`, for a line |

Two axes are scaled on their own, so where their series cross has no meaning. The preview advises this.

## Axes

| Key | Value |
|---|---|
| `x_axis.title` | Under the x axis, or by a bar's category axis |
| `x_axis.rotate` | Degrees the labels turn, -90 to 90 |
| `x_axis.grid` | `true` draws grid lines at the labels |
| `x_axis.date_format` | How a time reads, in `strftime` letters: `%Y %y %m %d %-d %b %B %H %M` |
| `x_axis.tick_interval` | The step between ticks on a number axis, such as `5` for every fifth week. SQL lines only. |
| `y_axis.title` | Above or beside the value axis |
| `y_axis.tick_interval` | The step between value ticks |
| `y_axis.min`, `y_axis.max` | Where the value axis starts and ends, instead of fitting the data. `min` must be below `max`. A bar takes `max` only, above zero, as a bar starts at zero. |
| `y_axis.scale` | `linear`, or `log` on a line. A log axis has no zero: values of 0 or below are not drawn, and the widget says how many. |
| `y_axis.grid` | `false` leaves out the grid lines |

A combo's `y2_axis` takes the same keys as a line's `y_axis`. A bar's `x_axis` is its category axis and its `y_axis`
its value axis, whichever way the bars run. A line's value axis runs from its lowest value to its highest, rounded out
to whole steps. A bar's and an area's start at zero. When an axis starts above zero the widget says where, as "Axis
starts at 80".

A point or bar past a pinned end is cut off at the axis, and the widget says how many were. A `tick_interval` is left
out, and the widget says so, when its axis is not a number or when it would put more than 50 ticks on the axis. A
single series of 12 bars or fewer carries each value at its tip and draws no value axis, unless the file sets `labels`,
`y_axis.max` or `y_axis.tick_interval`.

```yaml
- id: wait_times
  type: line
  title: Wait times
  sql: SELECT week, wait_time FROM sales.analytics.waits;
  columns: {x: week, y: [wait_time]}
  x_axis: {title: Week, tick_interval: 5}
  y_axis: {title: Wait time, min: 75, max: 110}
```

## Series styles

A line, area or bar split into series draws its 8 largest by total, each in a palette colour that follows the series'
value. `series_limit`, from 1 to 24, sets how many it draws. Past 8, the rest draw grey and the widget says so. A line
with more series than its limit draws the largest, and its table view has them all.

An SQL line or area can take each series' look from its rows instead:

| `columns` key | The column holds | Accepted values |
|---|---|---|
| `color` | Each series' colour | `#rrggbb` or `#rgb`, with or without the `#`, in either case |
| `dash` | Each series' line style | `solid` or `dotted`. `dashed` is reserved for a period the window holds only in part. |

A series draws in the first value its rows give. A series with its own colour takes no palette colour, so 22 stores in
their region colours all draw in colour, and two stores sharing a colour stay apart when one is `dotted`. A colour
that reads at 3:1 on a theme's background draws as given. Where it does not, the widget draws the nearest lighter or
darker shade of it, so a navy chosen on a white page is still seen in the dark theme; the legend and end labels take
that shade too. While you preview a file or view its draft, the widget names any colour under 3:1 contrast on either
theme's background. It also names two series in nearly one colour and the same line style. A value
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

## Markers

An SQL line's or area's `markers` list, of up to 4, marks points and names lines from result columns:

| Marker | Keys | Draws |
|---|---|---|
| A point layer | `when`, a `BOOLEAN` column; optional `label`, `size` (a number column) and `tooltip` (up to 5 columns) | A dot in the line's colour, ringed in ink, wherever `when` is true, from 3 to 6 pixels across as `size` grows; a second layer draws hollow rings. The tooltip names the layer's `label`, or the column, and lists the `tooltip` columns. |
| An end label | `at: last` and `label`, a column; at most one, and the line needs `series` | Each series' first `label` value right of the plot, level with the series' last value and nudged apart so none overlap. A line that stops early, such as a store that closed, is named at the same edge. Each name takes its line's colour, deepened where text would not read it, and pointing at a name fades the other lines. The labels replace the legend, and the chart grows until they fit. |

A marker whose column the result lacks, or whose `when` is not `BOOLEAN`, is left out and named under the widget. A
query widget's line takes no markers.

```yaml
  markers:
    - {when: on_promotion, label: Promotion, size: discount, tooltip: [discount]}
    - {at: last, label: store_code}
```

## Facets

A line's or area's `facet` draws a panel per value of a result column, such as one per region, in place of one crowded
chart:

| Key | Required | Meaning |
|---|---|---|
| `by` | Yes | The column whose values each get a panel. |
| `per_row` | No | Panels side by side on a wide page, 1 to 6, 3 if left out. A phone shows one a row. |

The panels come in name order, with a missing value last, up to 24. Past that, the widget says so and its table view
has every row. All panels share the x axis and the value range, so their lines compare by eye. Each panel draws its own
series in colour, and the other panels' lines thin and faint grey behind them; its tooltip lists only its own. With an
`at: last` marker each panel names its own lines, and otherwise one legend serves every panel. A drag across any panel
zooms them all. A `by` column the result
lacks draws the line whole, and the widget says so. A query widget facets by one of its `dimensions`.

```yaml
- id: by_region
  type: line
  title: Wait times by region
  sql: SELECT week, store, region_name, wait_time FROM sales.analytics.waits;
  columns: {x: week, y: [wait_time], series: store}
  facet: {by: region_name, per_row: 4}
```

## Related

- [Style a dashboard's charts](../querying/dashboard-charts.md): a complete example to paste.
- [Dashboard files](dashboard-spec.md): the rest of the file format.
- [Pie, scatter and other chart types](dashboard-chart-types.md): the other types and their keys.
- [Dashboards](../querying/dashboards.md#reading-a-chart): tooltips, the legend and zoom for readers.
