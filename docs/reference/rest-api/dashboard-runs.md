---
type: reference
---

# Dashboard run endpoint

Running a dashboard executes each of its data widgets as you and streams every widget's result back as a server-sent
event.

## `POST /api/workspaces/{workspace}/dashboards/{dashboard}/run` {#running-a-dashboard}

Runs every data widget as you.

**Requires:** any member of the workspace, and `writer` for the draft. Each widget reads with your grants: one that
reads what you may not arrives with state `no_access`, and the others still run.

It answers with a stream of [server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html), one
JSON object per `data:` line. [Dashboards](../../querying/dashboards.md) explains whose data each widget reads and where
its queries run.

```json
{"params": {"period": "last_90_days", "country": "NL"}, "widgets": ["revenue"], "draft": false, "use_cache": true}
```

Every field is optional:

- `params` holds values by parameter name. A parameter left out takes its default. A `time_range` parameter takes a
  preset such as `last_30_days`, a window such as `{"kind": "trailing", "grain": "month", "n": 6}`, or two dates, both
  included, such as `"2026-01-01..2026-01-31"`. A `dimension`
  parameter takes one value, or `null` for every value; with `multiple: true` it takes a list of up to 100, such as
  `["acme", "globex"]`, where `[]` means every value. A `range` takes `[low, high]`, both inclusive. An end past the
  file's `min` or `max` is moved to it, and `[high, low]` is refused. A `boolean` takes `true` or `false`. A `select`
  takes one value as its options return them, or with `multiple: true` a list of up to 100.
- `filters` holds up to 10 filters on dimensions, such as
  `[{"model": "sales", "dimension": "channel", "values": ["web", "shop"]}]`, each with 1 to 100 values: text, numbers or
  booleans. It keeps the rows holding any of them, in every metric widget over that model which can be sliced by the
  dimension and does not break down by it. SQL widgets are not filtered. Two filters on one dimension are refused.
- `widgets` runs only these widgets, by id, such as those of one [tab](../dashboard-spec.md#tabs).
- `view` holds, by widget id, `drill` and, for [table widgets](../dashboard-tables.md#sorting-searching-and-pages),
  `sort`, such as `{"column": "revenue", "descending": true}`, `search`, up to 200 characters, and `page`, from 1. The
  last three apply in SQL to all of the table's rows. A `sort` column the result lacks fails that widget.
- `view.<id>.drill` holds up to five steps
  [into a metric widget](../../querying/explore-dashboards.md#drill-into-a-widget), outermost first, such as
  `[{"value": "NL"}, {"value": "Utrecht", "by": "channel"}]`. `value` is the category picked, `null` for a missing one,
  or a period's first day. `by` names the dimension to break down by in place of the next `drill_down` level. A step
  that cannot be taken fails that widget.
- `view.<id>.records` asks for the [rows behind a mark](../dashboard-drill-through.md#records) in place of the widget:
  `{"values": {"country": "NL"}, "metric": "revenue"}`. `values` holds up to 20 values by breakdown column (or, for an
  SQL widget, by the columns `drill_through.params` names), and `{}` asks for every row. `metric` narrows to one of the
  widget's metrics. `sort`, `search` and `page` apply to the records, 100 to a page.
- `list_parameters` says whether to read what fills the filters, in `parameter` events. Left out, a run of every widget
  does and a run of named `widgets` does not. A required `select` with no value is read either way.
- `draft: true` runs the draft, and needs `writer`.
- `use_cache: false` runs every query even when the [result cache](../../querying/result-cache.md) holds its answer.
- `compare` is `previous_period` or `previous_year`. Every `kpi` widget with a `query` and a time window then makes
  that comparison, in place of the one its file sets. Other widgets are unchanged.

A request that cannot run is refused before the stream starts: **422** `invalid_parameters` for a value that does not
fit its parameter or a parameter the dashboard lacks, with its name under `details.parameter`, and **422**
`unknown_widget` for an id in `widgets` that is not a data widget.

Run the `sales-overview` dashboard from [Applying a file from git](dashboards.md#applying-a-file-from-git), which has
one table widget and no parameters:

```bash
curl -s -N -X POST "$DH/api/workspaces/analytics/dashboards/sales-overview/run" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" -d '{}'
```

The stream, one event per `data:` line, shortened here with `…` and one event wrapped:

```text
data: {"type": "start", "run_id": "099fefd7-…", "dashboard": {"name": "sales-overview", …}, "widgets": […]}

data: {"type": "widget", "id": "revenue_by_customer", "state": "ok", "rows": {"columns": […], "data":
  [["initech", "310.00"], ["acme", "162.25"], ["globex", "75.50"]], …}, "cache": "hit", "sql": "SELECT …", …}

data: {"type": "done", "elapsed_ms": 42, "widgets": {"ok": 1}, "statements": 1, "cache_hits": 1, …}
```

The events, in order:

| `type` | When | Holds |
|---|---|---|
| `start` | First | `run_id`; `dashboard` with its `name`, `version`, `spec_hash`, `draft` and `preview`; `today` and `timezone`; each parameter's `value` and resolved `window`, with a `note` when its value was moved, such as a range end past `max`; the `widgets` that will be answered |
| `compute` | When some queries wait for compute to start | `state` (`starting`) and the `widgets` waiting |
| `parameter` | Once per filter whose choices the run lists, as soon as they are read | See below |
| `widget` | Once per data widget, as soon as it is answered | See below |
| `done` | Last | `elapsed_ms`, a count of widgets by state, the number of `statements` run, `cache_hits`, and `batch` with `used` and the number of `batches` |
| `error` | Instead of `done`, when the run could not go on | `message` |

A line that is only `: ping` arrives every 15 seconds while nothing else does, so proxies keep the stream open.

A `parameter` event fills one filter, read as you: a `dimension`'s values, a `select`'s options, or a `range`'s
`bounds`. A run of some `widgets` sends none, except for a required select it needs. The event holds:

| Field | Value |
|---|---|
| `name` | The parameter |
| `state` | `ok`, `error`, or `no_access` when you may not read what it reads |
| `options` | For a list, up to 1,000 objects in order, each with a `value` and, from a select's `label` column, a `label`; otherwise `null` |
| `bounds` | For a range, `{"min": 1, "max": 44}` inside the file's `min` and `max`; otherwise `null` |
| `truncated` | `true` when there were more than 1,000 options |
| `value` | Only for a required select sent no value: the first option, which the run took, or `null` when there is none |
| `error` | With `error` or `no_access`, why; a `no_access` one names nothing it would have read |

```json
{
  "type": "parameter", "name": "season", "state": "ok",
  "options": [{"value": 9165, "label": "Spring"}, {"value": 9158, "label": "Autumn"}],
  "bounds": null, "truncated": false, "value": 9165
}
```

A widget that binds a required select sent no value is answered after that select's `parameter` event, with the value
it took.

A `widget` event has the widget's `id` and `state`: `ok`, `empty`, `error` or `no_access`. An `error` or `no_access`
widget has an `error` message and no rows; a `no_access` one names nothing it would have read. Every widget has a
`scope`: its `window` and `compare_window`, each with `start`, `end` (the first day not included) and `text`, the
parameters it `applied`, and the ones `skipped`, each with a `reason`:

| `reason` | The parameter did not filter it because |
|---|---|
| `ignored` | The widget lists it under `ignore` |
| `own_dimension` | The widget plots that dimension itself |
| `other_model` | The widget reads another model |
| `unreachable` | A metric of the widget cannot be sliced by that dimension |
| `not_bound` | An SQL widget's `params` does not bind it |
| `sql_only` | It is a `range`, `boolean` or `select`, which only an SQL widget can bind |

An entry of `filters` appears as `x.<model>.<dimension>`: in `applied` where it narrowed the widget, and in
`skipped` with `own_dimension` or `unreachable` where the widget reads its model and could not take it.

A parameter that filters nothing is not listed in `skipped`: a dimension or select left unset, or a range or boolean at
its default.

A widget event has `records: true` when `view.<id>.records` can be asked of it. The answer to that request is a
`widget` event with `records: true`, `rows`, `table`, `cache`, the `sql` of the records without the page's limit, and no
`chart`. Records that match nothing have `state` `ok` and no rows.

An answered widget also has:

- `rows`: its `columns`, each with a `name`, a `type`, a `role` (`time`, `dimension` or `measure`) and, for a measure,
  its `label`, `format`, `unit` and `currency`; `data`, one array per row in column order; `truncated`, `true` when the
  query returned more rows than the widget reads; and the `query_id` that answered it, in History. A line's rows come
  oldest first on a time axis and smallest first on a number axis, with a missing value last. Other rows come in the
  order their query returned them. A column an SQL widget's `formats` names carries what the file sets; `decimals` and
  `style` appear only when set.
- `chart`: what to draw. `type`, the `x` axis, the `y` measures, the `series` field with the `keys` to draw in name
  order, `stack`, `orientation` and `limits`. `colors` maps each key to a colour slot from 0 to 7. `styles` maps a key
  to the `color` (`#rrggbb`) and `dash` (`solid` or `dotted`) its rows gave, and a key in neither draws grey. `markers`
  lists point layers and end labels, each naming its columns. `facet`, for a line split into panels, has the `field`,
  `per_row` and the `keys` to draw a panel each, in name order. The `x` axis has a `kind`: `time`, `number` or
  `category`, which for an SQL line follows its column's type. It also has the `partial` time values, whose period the
  window holds only in part, and a partial period is also named in `warnings`. The `x` axis's `title` and
  `tick_interval`, and `y_axis` with its `title`, `tick_interval`, `min` and `max`, are what the file set; a
  `tick_interval` the run left out is `null`.
- `table`, for a table: `matched`, the rows holding the search, and `total`, all rows; `page` and `page_size`;
  `viewed`, `true` when the request sent a `view`; `totals`, by column name, or `null`; and `stats`, the lowest and
  highest value of each column drawn with a bar or a colour scale, over all rows.
- `pivot`, for a pivot: the `rows`, `across` and `values` column names; `columns`, the values heading each column;
  `lines`, each with its `keys`, its `cells` (one list of values per column, or `null`) and its `total`, where a line
  with fewer keys than `rows` is a subtotal; and `totals`, with `cells` and `total`, or `null`.
- `drill`, for a metric widget that can be drilled into: `kind` (`category` or `time`); the result `column` whose
  values are drilled into; the `dimensions` and `grain` the widget reads; the `trail` of steps taken, each with its
  `name`, `label` and `value`; `next`, the level below, or `null`; and `by`, the dimensions it can be broken down by.
  A widget with `state` `error` keeps it.
- `compare`, for a `kpi` with `compare`: `current`, `previous`, `delta`, `delta_pct`, `good` (`true`, `false`, or
  `null` when the metric's polarity is neutral or nothing changed) and `window_text`.
- `cache` (`hit`, `miss`, `bypass` or `ineligible`), the `sql` that ran, `warnings`, `timing` with `elapsed_ms`
  since the request and the query's `query_ms`, and for a metric widget its `definitions`.

Values of `DECIMAL` and 64-bit or wider integer columns arrive as strings, as [query results](queries.md#result-values)
do, so `delta` is a string when its values are.

Closing the stream cancels the view's queries still waiting or running.

**Errors:** before the stream starts, `invalid_parameters` and `unknown_widget`. After it starts, a widget that fails
reports its error in its own event. See [Errors](../errors.md).

## Related

- [Dashboard endpoints](dashboards.md): store, publish, preview and propose dashboard files.
- [Dashboard parameters](../dashboard-parameters.md): the parameter values a run takes.
- [Dashboards](../../querying/dashboards.md): whose data each widget reads.
