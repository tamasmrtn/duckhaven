---
type: reference
---

# Workspace content endpoints

Endpoints for a workspace's metadata tree, your worksheets, finding things by name, and semantic models.

## Workspace metadata

`GET /api/workspaces/{workspace}/metadata` returns everything you may see in a workspace as one tree: catalogs with
their kind and access mode, schemas, tables, and with `columns=true`, each table's columns. Drivers and BI tools answer
their catalog listings from it.

```bash
curl -s -H "Authorization: Bearer $DH_TOKEN" "$DH/api/workspaces/analytics/metadata?catalog=sales&columns=true"
```

```json
{
  "catalogs": [{
    "name": "sales", "kind": "iceberg_polaris", "access_mode": "open",
    "schemas": [{"name": "analytics", "tables": [{
      "name": "orders", "table_type": "MANAGED",
      "columns": [
        {"name": "order_id", "type": "INTEGER", "nullable": true},
        {"name": "customer", "type": "VARCHAR", "nullable": true},
        {"name": "amount", "type": "DECIMAL(10,2)", "nullable": true},
        {"name": "ordered_on", "type": "DATE", "nullable": true}
      ]
    }]}]
  }]
}
```

- **Filtered by grant.** In a scoped catalog you see only what you hold a tier on, as in the catalog tree.
- **Narrowed by `catalog`, `schema` and `table`.** An unknown `catalog` is a **404**. A catalog whose listing fails is
  left out instead of failing the report.
- **Names need no compute.** They come from each catalog's metastore.
- **Columns come from the engine.** With `columns=true` an agent runs `DESCRIBE` on each table, so types are in
  DuckDB's spelling (`BIGINT`, not Iceberg's `long`). A table that cannot be described, such as one dropped since it
  was listed, has `columns: null`.
- **Columns are capped** at `METADATA_COLUMNS_MAX_TABLES` tables (1000) per request; more is a **422**
  `too_many_tables`.
- **Columns may start compute.** With no agent running and elastic compute on, the call starts compute and waits, and
  answers **503** `compute_starting` if it is not up in time, as [describing a query](queries.md#describing-a-query)
  does.

## Worksheets

A worksheet is one editor tab: a private draft of its owner. Another member's worksheet answers **404**, like one that
does not exist. Every workspace member, readers included, can keep worksheets.

| Method and path | Does |
|---|---|
| `GET /api/workspaces/{workspace}/worksheets` | Your worksheets, as a [page](../rest-api.md#pagination) |
| `POST /api/workspaces/{workspace}/worksheets` | Create one (**201**). An open worksheet becomes the last tab |
| `GET /api/workspaces/{workspace}/worksheets/{worksheet_id}` | One worksheet, open or closed |
| `PATCH /api/workspaces/{workspace}/worksheets/{worksheet_id}` | Save content, or change other fields |
| `DELETE /api/workspaces/{workspace}/worksheets/{worksheet_id}` | Delete it (**204**). A linked saved query is kept |

The list takes `status` (`open` or `closed`, repeatable), `saved_query_id`, `q` (a case-insensitive title substring),
`sort` (`updated_at`, `title` or `position`) and `dir`. `updated_at` sorts newest first.

### Saving content without losing a concurrent edit

`sql` and `title` are versioned. Send the `version` you last read as `base_version`:

```json
{"sql": "SELECT 1", "base_version": 4}
```

If the worksheet is still at that version, the content is saved and `version` goes up by one. If another window saved
it first, the answer is **409** `worksheet_conflict` with the current worksheet in `details.current`, so a client can
offer to load it or to save over it. Content without `base_version` is a **422** `base_version_required`.

The other fields, `agent_id`, `catalog`, `timeout_s`, `saved_query_id`, `last_query_id`, `is_open` and `tab_position`,
are last-write-wins and need no version; changing them moves neither `version` nor `updated_at`. `saved_query_id` and
`last_query_id` must name a saved query or query in the same workspace, and `agent_id` an agent you may use.

## Search endpoint

`GET /api/workspaces/{workspace}/search?q=` finds catalogs, schemas, tables, saved queries, dashboards and semantic
models whose names contain `q`, ignoring case. It returns `{"items": […], "has_more": …}`. `limit` (default 20, at most
200) caps it, and there is no cursor: narrow the query instead.

You find only what you could open:

- Schemas, tables and semantic models are filtered by your grants. A model is hidden unless you can see every table it
  is built on.
- A reader finds only published dashboards; a writer also finds dashboards that were never published.

A dashboard matches on its name or its title, and a semantic model on its slug or its name. Their results carry the key
their page is addressed by in `name` (the dashboard's name, the model's slug) and the label to show in `title`.

Saved queries, dashboards and semantic models come first, so a term that matches many tables still returns them when
`has_more` is true.

`types` (repeatable: `catalog`, `schema`, `table`, `saved_query`, `dashboard`, `semantic_model`) limits the kinds
returned and skips the work the others need: asking for catalogs and schemas only never lists tables.

## Semantic layer

Define what business terms mean, and compile questions into SQL from those definitions. See
[Semantic layer](../../metadata/semantic-layer.md).

| Method and path | Purpose |
|---|---|
| `GET …/semantic/models` | List models. Optional `status`. A model that binds a table you cannot read is left out |
| `POST …/semantic/models` | Create a model. Workspace `writer` |
| `GET …/semantic/models/{model}` | One model with its datasets, dimensions, metrics and relationships |
| `PATCH …/semantic/models/{model}` | Rename or re-describe. **409** `imported_model` on an imported model |
| `DELETE …/semantic/models/{model}` | Delete. Workspace `owner` |
| `POST …/semantic/models/{model}/publish` | Make it authoritative to the assistant. Validates first; **422** if anything is broken. `owner` |
| `POST …/semantic/models/{model}/deprecate` | Retire it: still readable, left out of new answers. `owner` |
| `POST …/semantic/models/{model}/validate` | Resolve every binding against the live catalog and record the outcome |
| `POST …/semantic/models/{model}/{datasets,dimensions,metrics,relationships}` | Add a definition. `writer`, plus the `metadata` tier on any table a dataset binds. **409** if the name is taken |
| `PATCH …/semantic/models/{model}/metrics/{metric}` | Edit a metric. Its validation state returns to `unchecked` |
| `DELETE …/semantic/models/{model}/{metrics,dimensions,relationships}/{name}` | Remove one definition. `writer`. A dimension a metric is measured on answers **409** `dimension_in_use` |
| `DELETE …/semantic/models/{model}/datasets/{dataset}` | Remove a dataset. **409** `dataset_in_use`, naming the dependents, while anything binds it |
| `GET …/semantic/models/{model}/metrics/{metric}/dimensions` | The dimensions this metric can be sliced by |
| `GET …/semantic/search?q=` | Rank metrics and dimensions against a question. Returns `items`, `ambiguous` (equally good metrics) and `broken` (matches whose bindings fail to resolve) |
| `POST …/semantic/compile` | Compile a metric request to SQL. Does not run it: submit the SQL as a query |
| `POST …/semantic/imports/{provider}` | Publish definitions from a producer, as `text/plain`: a YAML document for `duckhaven`, a `manifest.json` for `dbt`. `?reconcile=provider_run` (the default) retires models missing from the payload. `?dry_run=true` reports what it would do and changes nothing. `writer` |
| `DELETE …/semantic/imports?provider=⟨name⟩` | Remove everything a provider published. `owner` |
| `GET …/catalogs/{catalog}/schemas/{schema}/tables/{table}/semantic` | The definitions that depend on this table. Optional `column`. `metadata` tier |

`…` stands for `/api/workspaces/{workspace}`.

`POST …/semantic/compile` takes structured input only: metric and dimension names, operators from a fixed set, values
as JSON, and a time window. No field accepts SQL. A refusal is a **422** that names the legal alternatives: the real
metrics for an unknown one, both candidates for an ambiguous join path, the supported grains for a dimension.

Time windows are stated explicitly, because "last month" means different windows to different people: `last_complete`
(the last N complete periods), `trailing` (a rolling window ending today), `to_date` (period start through today) or
`absolute` (explicit dates, end exclusive). "Today" is the date in the workspace's `timezone`. Add `compare`
(`previous_period` or `previous_year`) to also get `compare` in the response: `kind`, `start`, `end` (exclusive) and
the `sql` of the same question over that earlier window. It is `null` when not asked for, and needs a `time_range`.

A file the provider cannot read, such as YAML sent to `dbt` or an empty body, answers **422** naming the format that
provider expects. It is not a 5xx, because resending the same file will never work.

An import answers with what it did: `created`, `updated` and `removed` models, then what it took away by name, in
`removed_models`, `removed_metrics` and `removed_dimensions` (`model.name`), and `affected_dashboards`.

A change that removes something a published [dashboard](dashboards.md) reads breaks that dashboard, since dashboards
read published models and metrics only. Each of these answers **409** `breaking_dashboards` when it would:

- deleting or deprecating a model
- deleting a metric or a dimension, or setting a metric's `status` back to `draft`
- an import that drops a metric or dimension from a published model, or retires a model
- purging a provider's imports

`details.affected_dashboards` lists each dashboard with its `name`, `title` and what it `reads` of the change: a model
as its slug, a metric or dimension as `model.name`. Change those dashboards first, or repeat the request with
`allow_breaking=true`, which makes the change and, on an import, still lists the dashboards. A draft dashboard is not
counted: publishing it checks it again. An import with `dry_run=true` lists them too, and changes nothing.

## Related

- [REST API](../rest-api.md): authentication, pagination and the conventions every endpoint follows.
- [Semantic layer](../../metadata/semantic-layer.md): what a semantic model defines.
- [Errors](../errors.md): every error code.
