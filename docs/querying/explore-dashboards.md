---
type: how-to
---

# Explore a dashboard's data

Click a dashboard's marks to filter by them, drag to select several, or drill into one and read the records behind it.

What you explore is your view only: it changes no file, and every query runs as you.

## Before you begin

- **You need:** the workspace `reader` role and a published dashboard.
- **Applies to:** filtering works on metric widgets, and on SQL widgets whose file says
  [what a click sets](../reference/dashboard-spec.md#clicks). Drilling works on metric widgets only.

## Filter by clicking

Click a mark to filter the dashboard by what it stands for: a bar, a point, a slice, a box, a cell, a sankey node or
flow, a value in a table or a heading in a pivot. In a chart split into series, a click on one segment or point filters
by both its category and its series. A treemap or sunburst part that holds other parts opens instead. Numbers, gauges,
histograms and the **Other** category filter nothing.

- Where a parameter filters on the same model and dimension, the click sets it, as if picked in the filter row.
- Otherwise the filter appears in the filter row as a removable label such as **channel: Web**, kept in the address as
  `?x.sales.channel=Web`.
- Click the chosen mark again to clear it. Ctrl+click (⌘+click on a Mac) adds a value or takes it out, where the filter
  can hold several.

The filter narrows every metric widget over the same model that can be sliced by that dimension. A widget that breaks
down by it keeps every value and marks the chosen ones. Other widgets, including SQL widgets, and a widget that cannot
mark the choice, such as a histogram, say at their foot that they are not filtered. A dashboard takes filters on up to
10 dimensions at once. A filter chosen again comes from the [result cache](result-cache.md) while the data is unchanged.

## Select by dragging

**Select by dragging**, above a chart, turns a drag into a selection. Press it again to turn it off; while it is on,
a drag neither zooms nor pans and pointing shows no values.

| Chart | What a drag does |
|---|---|
| Categories | Filters by every category it covers. A parameter that holds one value has no button |
| Time, in a widget that reads a time range parameter | Offers **Filter to this period**, which sets that parameter from the first day covered to the last, and **Zoom here** on a chart that zooms |
| Scatter | Filters by the points inside the rectangle |

Without a pointer, **Custom range…** sets a period, and Ctrl+Enter on a point after point adds each category.

## Drill into a widget

1. Right-click a mark or a table value. From the keyboard, reach the point with the arrow keys and press Shift+F10 or
   the menu key. On a touch screen, press **Choose what a click does** above the widget, then tap the mark.
2. Pick what to do:

| Menu item | What the widget then shows |
|---|---|
| **Drill down to …** | What is under the value: the next dimension of the widget's [`drill_down`](../reference/dashboard-spec.md#clicks), or the next finer period |
| **Drill by** | What is under the value, broken down by a dimension you pick from those the widget's metrics can be sliced by |

The same menu offers **Filter by …** and **Copy value**. A click also opens it on a mark that filters nothing, such as a
point of a line over time.

| Widget | Drills |
|---|---|
| `bar`, `pie`, `funnel`, `waterfall`, `radar`, `combo` or `table` over dimensions | Into the first dimension, by **Drill down** and **Drill by** |
| `line`, `area`, or a `combo`, `waterfall` or `table` over time only | Year to quarter to month to day, and week to day, among the grains the time dimension offers |

The line under the widget's title shows the steps taken, such as **All › NL**. Click a step to go back to it. A widget
takes up to five steps.

Only the drilled widget runs again. The rest of the dashboard is not filtered by a drill, and filters still apply to the
drilled widget. A drilled table starts over at its first page, without your sort or search. The steps are kept in the
page's address, so the view can be bookmarked or shared.

## See what is behind a mark

Open a mark's menu, as for [drilling](#drill-into-a-widget), and pick:

| Menu item | What happens |
|---|---|
| **View records** | A panel lists the rows that add up to the mark, 100 to a page, with a search box and sortable headings. **Open in worksheet** takes a metric widget's query to a worksheet |
| A link's name | The widget's file leads to another dashboard, with **Back to …** to return, or to an address |

**View records** in the widget's own menu lists every row the widget reads. Metric widgets offer records unless their
file turns them off, and SQL widgets where the file [writes their query](../reference/dashboard-drill-through.md).
Records show the columns of the table behind the metric, including columns no dimension names, and only to someone who
may read that table. A mark that stands for **Other** has no records.

## If it goes wrong

### "There is nothing below '…' to drill into."

The link or the last step goes further than the widget's `drill_down` does, often because the file changed. Click
**All** under the widget's title.

### "There is no grain finer than … to drill into."

The time dimension offers no finer period. The grains it declares in the
[semantic model](../metadata/semantic-layer.md) set which periods exist.

### "The period drilled into is outside what this widget reads now."

A filter changed the window after you drilled. Click **All** under the widget's title, or set the period back.

### "Nothing was picked for '…', which these records need."

An SQL widget's records take a value from a column the mark does not stand for. Open the menu on a mark that does, such
as a row of the widget's table view, or change `drill_through.params` in the file.

## Related

- [Dashboards](dashboards.md): what a widget says about its numbers, and reading charts and tables.
- [Dashboard files](../reference/dashboard-spec.md#clicks): `drill_down` and what a click does.
- [Dashboard drill through](../reference/dashboard-drill-through.md): the file's records and links.
- [Semantic models](../metadata/semantic-layer.md): the metrics, dimensions and time grains widgets read.
