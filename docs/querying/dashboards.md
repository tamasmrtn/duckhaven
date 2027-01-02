---
type: concept
---

# Dashboards

A dashboard is a page of widgets, each showing a number, a chart or a table, written as one
[dashboard file](../reference/dashboard-spec.md). This page explains what happens when someone views one: whose data
each widget reads, where the queries run, and what the [result cache](result-cache.md) saves.

!!! info "Availability"
    Every deployment. A `writer` drafts dashboards and an `owner` publishes them, in the web app under **Dashboards**,
    the [REST API](../reference/rest-api/dashboards.md#dashboards), or [from git](manage-dashboards-in-git.md).

## Every widget runs as the viewer

A dashboard holds no data and no credentials of its own. When you view one, each widget's query runs as **you**, with
your [grants](../access/scoped-access.md), exactly as the same query would from a worksheet. Two people looking at one
dashboard can see different numbers, or one of them can see a widget that says only "You don't have access to the data
this widget reads". The message names no table. A metric from a semantic model you cannot see answers the same way.

There is no way to run a widget as its author. When a dashboard must show a figure that its viewers may not compute
themselves, publish the figure instead of the access: see [Showing an aggregate to people who may not read the
rows](#showing-an-aggregate-to-people-who-may-not-read-the-rows).

## What happens when a dashboard opens

1. **The parameters are resolved.** Each parameter takes the value in the request, or its default. A time window is
   worked out in the workspace's time zone, so "last 30 days" ends today there. A required select left empty takes its
   first option.
2. **Each widget's query is built.** A metric widget is compiled by the [semantic layer](../metadata/semantic-layer.md),
   as `POST …/semantic/compile` would. A dimension parameter filters every widget on its model, except a widget that
   lists it under `ignore`, plots that dimension itself, or holds a metric that cannot reach it. An SQL widget takes
   only the parameters its `params` binds.
3. **Questions are shared.** Widgets that ask one model the same question, with the same window and filters, are asked
   as one query with all of their metrics. Four numbers over one month of orders read the table once. Identical SQL is
   sent once too.
4. **Each query is submitted as yours**, through the checks, the result cache and the compute choice that a worksheet's
   run goes through. Each one is recorded in History with origin `dashboard`, tagged with the dashboard's name, the
   widgets or the filter it answers and the view it belongs to.
5. **Results stream back.** A result the cache holds comes back at once. The rest go to an agent, and each widget is
   sent the moment its queries finish, so the first numbers appear before the slowest table.

A dashboard with [tabs](../reference/dashboard-spec.md#tabs) does this for the open tab's widgets. Opening another tab
runs its widgets, and going back to one shows what it answered. A changed filter or **Refresh** runs the open tab at
once, and each other tab when you open it.

Closing the page, or the request, cancels every query of that view still waiting or running. Opening another tab does
the same for the tab you leave.

### Where the queries run

The queries the cache cannot answer go to an agent together. An agent that supports
[batches](query-execution.md#batches-of-reads) runs a batch's queries one after another on one connection, which saves
each query its own connection and catalog attach. A view sends its queries in as few batches as possible: a batch holds
at most `DASHBOARD_BATCH_MAX_QUERIES` (20), and past that up to `DASHBOARD_MAX_INFLIGHT` (4) batches run side by side.
Opening a connection costs the agent more CPU than a typical widget's query, so for a dashboard of small reads one
batch serves a view sooner than several, and an agent serves about twice as many views. An older agent gets the queries
one at a time, at most 4 of them running at once. See [Configuration](../reference/configuration/queries.md#dashboards).

A read that leaves its connection unusable fails, and the agent skips the reads after it in that batch with
`batch_aborted`. The view sends each skipped read once more, on its own, as a new query. History keeps the skipped run
as it failed, beside the one that answered the widget. A read that fails a second time shows the error in its widget.

When no compute is running, the queries wait for it as any query would, and the view says that compute is starting.
With [elastic compute](../compute/elastic-compute.md) that starts an agent.

### What the cache saves

A dashboard is the same queries again and again, which is what the [result cache](result-cache.md) is for. A widget
whose tables have not changed since anyone last ran its query is answered from the cache, without running anything.

**A view answered entirely from the cache starts no compute.** With elastic compute stopped, a dashboard whose data has
not changed opens without waking an agent. This holds only for results small enough to be kept in the control plane
(1 MiB by default, `RESULT_CACHE_INLINE_MAX_BYTES`). A larger result lives on the agent that produced it, and is gone
once that agent stops.

## What a widget says about itself

Each widget comes back with its rows and with what a reader needs to trust them:

- **Its state:** `ok`, `empty` (the query returned no rows), `error`, or `no_access`. One failing widget does not stop
  the others.
- **Its scope:** the window it covers, in words ("Last 30 days: 15 Oct – 13 Nov 2026"), which parameters filtered it,
  and which did not and why. The page shows only what differs from the filter bar. A bar chart of countries stays whole
  when a country is picked, and says so.
- **Its definitions:** for a metric widget, each metric's expression, description and caveat, as the semantic layer
  holds them.
- **Its chart:** what to draw, decided by the server from the widget's type and its metrics' formats, such as currency
  and percent. A series keeps its colour as filters change. A period the window holds only in part is drawn dashed and
  named in a note, because a sum there reads low though nothing fell. [Chart
  options](../reference/dashboard-chart-options.md) gives every drawing rule: colours, stacking, overlays, axes,
  markers and panels.
- **A comparison**, for a number with `compare`: the earlier value, the change, and whether the change is good, which
  follows the metric's `polarity`.
- **Where it came from:** whether the cache answered, the SQL that ran, and the query's id in History.

The event stream itself is described in the [REST API
reference](../reference/rest-api/dashboard-runs.md#running-a-dashboard).

## Filtering a dashboard in the app

A dashboard's [parameters](../reference/dashboard-parameters.md) appear as filters in a row above its widgets:

- A time window is picked from a list such as "Last 30 days" or "Month to date". **Custom range…** opens two date
  fields, whose days are both included; the dashboard runs when you leave a field or press Enter.
- A dimension's or a select's value is picked from a searchable list of what the data holds, read as you, or typed
  where you may not read it. Several values are ticked in a list that runs the dashboard when it closes.
- A range opens to **From** and **To** fields and a two-thumb slider, and runs the dashboard on Enter or when you let
  go.
- A boolean is a checkbox.

Every choice is kept in the page's address, such as `?p.period=last_7_days&p.amount=[0,200]` or
`?p.period=2026-01-01..2026-01-31`, so a filtered view can be bookmarked or shared. Whoever opens the link sees the
numbers their own access allows. Signed out, the link opens after sign-in. On a dashboard with tabs, the address holds
the open tab too. From the keyboard, the arrow keys move between tabs and Enter opens one.

Each widget's menu shows its rows as a table, shows the SQL it ran or opens it in a worksheet, and downloads its rows
as CSV, or the shown rows of one that holds only some of them. **Copy link** copies a link that opens the dashboard at
that widget. The info button beside the menu shows how the widget's metrics are defined. **Ask about this widget** opens
the [assistant](../ai/assistant.md#dashboards-and-charts) to ask about that widget, which it runs as you, with the
filters the page shows.

### Reading a table

Click a column heading to sort by it, again to reverse the order, and a third time to go back. Type in **Search** to
keep the rows that hold the text. Sorting, search and the page buttons cover every row, also of a table that shows only
a page of them: such a table runs its query again, as you. A changed filter keeps your sort and search and goes back to
the first page. They apply to your view only and are not part of the page's address. [Dashboard tables and
pivots](../reference/dashboard-tables.md) lists what a file can set for them.

### Reading a chart

Point at a chart to list every series' value at that point. From the keyboard, Tab to the chart, then read one point
after another with the arrow keys; Home and End jump to the first and last, and Enter filters by the one you are
on. On a sankey the keys step through the nodes and read each one's flows. Escape puts the reading away. A chart that
says **This chart could not be loaded.** did not receive its drawing code: press **Reload page**, or choose the table
view from the widget's menu.

**Treemaps and sunbursts.** Click a part that holds parts, or select it with the arrow keys and press Enter, to see it
alone. Click a name over the chart, or press Escape, to go back.

**Legend.** Click a name to hide its series, slice or shape, and click it again to show it. Ctrl+click (⌘+click on a
Mac) or double-click a name to show it alone; do it again to show them all. Lines named at their ends have no legend.

**Zoom.** A line or area of more than 10 points zooms, as does any chart whose file says `zoom: true`. Drag across it,
press **Zoom in**, pinch on a touch screen, or hold Ctrl (⌘ on a Mac) and turn the mouse wheel. The wheel alone scrolls
the page. While zoomed:

- Drag the chart, or press **Earlier** and **Later**, to pan. On a touch screen, drag sideways; dragging up or down
  scrolls the page.
- Press **Zoom out** to widen the view.
- Press **Reset zoom**, or double-click the chart, to show every point.

A scatter of more than 10 points zooms both axes: press **Zoom in**, pinch, or use Ctrl (⌘) and the wheel. Drag it, or
press **Pan left**, **Pan right**, **Pan up** and **Pan down**, to move. On a touch screen, dragging sideways pans and
dragging up or down scrolls the page. **Reset zoom** or a double-click shows every point.

Zoom and hidden series apply to your view only and are not part of the page's address.

### Filtering by clicking

In a metric widget, click a mark to filter the dashboard by what it stands for: a bar, a point, a slice, a box, a
cell, a sankey node or flow, a value in a table or a heading in a pivot. In a chart split into series, a click on one
segment or point filters by both its category and its series. A treemap or sunburst part that holds other parts opens
instead. Numbers, gauges, histograms, the **Other** category and a time axis filter nothing.

- Where a parameter filters on the same model and dimension, the click sets it, as if picked in the filter row.
- Otherwise the filter appears in the filter row as a removable label such as **channel: Web**, kept in the address as
  `?x.sales.channel=Web`.
- Click the chosen mark again to clear it. Ctrl+click (⌘+click on a Mac) adds a value or takes it out, where the filter
  can hold several.

The filter narrows every metric widget over the same model that can be sliced by that dimension. A widget that breaks
down by it keeps every value and marks the chosen ones. Other widgets, including SQL widgets, say under their title
that they are not filtered. A dashboard takes filters on up to 10 dimensions at once. An SQL widget's clicks work only
where its file says [what they set](../reference/dashboard-spec.md#clicks). A filter chosen again comes from the
[result cache](result-cache.md) while the data is unchanged.

### Selecting by dragging

**Select by dragging**, above a chart, turns a drag into a selection. Press it again to turn it off; while it is on,
a drag neither zooms nor pans and pointing shows no values.

| Chart | What a drag does |
|---|---|
| Categories | Filters by every category it covers. A parameter that holds one value has no button |
| Time, in a widget that reads a time range parameter | Offers **Filter to this period**, which sets that parameter from the first day covered to the last, and **Zoom here** on a chart that zooms |
| Scatter | Filters by the points inside the rectangle |

Without a pointer, **Custom range…** sets a period, and Ctrl+Enter on a point after point adds each category.

### Presenting a dashboard

**Present** shows the dashboard alone, over the whole screen, for a wall display or a meeting. Its address carries
`?present=true`, so a display can open straight into it, and **Exit**, Escape or the browser's back button leaves it.
While the arrow keys are reading a chart, the first Escape puts that away.
It leaves out what only editors need: the status labels beside the title, and the notes about a waiting draft or a
file managed in git.

Present mode can refresh the dashboard every 5, 15 or 30 minutes, or every hour, kept in the address as `?refresh=15`.
A refresh is a new view: widgets whose tables have not changed are answered from the cache without starting compute,
and the rest run. A dashboard over data that changes more often than compute's idle timeout keeps compute running for
as long as it refreshes. A browser tab that is hidden skips its refreshes.

## Editing a dashboard in the app

Writers make and edit dashboards in the app, in an editor that holds the file beside a preview of it, and workspace
owners publish them. The [assistant](../ai/assistant.md#dashboards-and-charts) can put a chart it drew on a dashboard,
or propose a change that you review, and an agent connected over [MCP](../ai/mcp-server.md#dashboards) can save a
draft. None of them publishes. [Create and edit a dashboard](edit-dashboards.md) covers each step.

Until a dashboard is first published, only writers see it. After that, readers see the published version while a
draft waits, and **Revisions** keeps every published version. A dashboard managed in git opens in the editor to be read
only.

## Trying out a file before saving it

A writer can run a dashboard file without saving it, as a
[preview](../reference/rest-api/dashboards.md#previewing-a-dashboard-file); the editor's preview is one. A preview runs
as the person who made it, exactly as a dashboard would, so it shows the numbers that person would see, not what its
eventual viewers will. Only they can see it. They replace its file as they edit it, and it expires two hours after it
was last changed or run. Each SQL widget and filter must be one `SELECT` statement, as for publishing; one that is not
shows an error in its place and does not run. A draft runs under the same rule. An AI agent connected over
[MCP](../ai/mcp-server.md#dashboards) can preview a file the same way.

The web app shows a preview on a page of its own, at `/{workspace}/dashboard-previews/{id}`, for a tool that sends the
file from where it is edited. The page runs the file as you and follows it: a couple of seconds after the preview's
file is replaced, it shows the new file and runs it again. Nothing on the page edits the file. When the preview
expires, the page keeps showing the file as it last was, and says so.

`dh dashboard preview FILE` is such a tool. It holds the file as a preview, prints the address of its page, and sends
the file again each time you save it. `dh dashboard test FILE` runs a file once, as a preview, and reports each widget;
see [Manage dashboards in git](manage-dashboards-in-git.md#check-a-file-as-you-write-it).

## Showing an aggregate to people who may not read the rows

Widgets always run as the viewer, so a dashboard cannot show people a total computed from rows they may not read. When
that is what you need, for example a company-wide revenue figure for people without access to individual orders, make
the aggregate its own table:

1. **Write the aggregate.** A [scheduled query](schedule-queries.md) runs with the grants of whoever saved it, so it
   can write the rollup, for example `CREATE OR REPLACE TABLE reporting.revenue_by_month AS SELECT …`, on whatever
   cadence the figure needs.
2. **Grant the aggregate, not the rows.** In a [scoped catalog](../access/scoped-access.md), give the dashboard's
   audience the `reader` tier on `reporting.revenue_by_month` and nothing on the rows it was computed from.
3. **Point the widget at the aggregate**, as an SQL widget or through a semantic model over the rollup table.

The audience then reads exactly the figure you chose to publish, the schedule's runs show when it was last
refreshed, and a grant change is a visible decision rather than a property of a dashboard.

## When the semantic layer changes

A dashboard reads published models and metrics. A change to the [semantic layer](../metadata/semantic-layer.md) that
removes one a published dashboard reads, such as deleting a metric, deprecating a model, or an import that drops a
dimension, is refused, and the refusal names the dashboards. Change them first, or make the change with
`allow_breaking=true`. See
[Changes that break a dashboard](../metadata/semantic-layer.md#changes-that-break-a-dashboard).
`dh dashboard impact orders.revenue` lists the dashboards that read a model, metric or dimension, and
`dh dashboard exposures` writes the published ones into a dbt project's lineage, as
[exposures](../metadata/import-dbt-lineage.md#show-the-dashboards-in-dbts-lineage).

## Limits

- A dashboard holds at most 40 widgets, or 100 across [tabs](../reference/dashboard-spec.md#tabs), and a view of more
  than 16 opens slowly.
- A timestamp with a time zone is truncated to its day, week or month in the agent's time zone, while windows are
  worked out in the workspace's. Where the two differ, a row near midnight can fall in a neighbouring period.
- A run waits for each query up to its 10-minute timeout, plus 5 minutes for compute to start.

## Related

- [Dashboard files](../reference/dashboard-spec.md): the file format.
- [REST API](../reference/rest-api/dashboards.md#dashboards): storing, publishing and running dashboards.
- [Result cache](result-cache.md): when a repeated query is answered without running.
- [Query execution](query-execution.md#batches-of-reads): how an agent runs a batch.
- [AI data assistant](../ai/assistant.md#dashboards-and-charts): asking about a number on a dashboard.
