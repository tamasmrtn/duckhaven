---
type: how-to
---

# Import semantic definitions from dbt

Publish the semantic models and metrics defined in your dbt project to DuckHaven, so the assistant answers from them.

If your metrics are already defined in dbt's semantic layer, DuckHaven can import them, so you do not write them
twice. The artifact is `manifest.json`, the file `dbt parse` already produces, so publishing takes one CI step and dbt
stays the one place the definitions are edited.

See [Semantic layer](semantic-layer.md) for what these definitions
mean once they are in, and [Import lineage from dbt](import-dbt-lineage.md) for
the sibling importer that reads the same artifact for lineage.

## Before you begin

- A dbt project with `semantic_models:` and `metrics:` defined, and a
  [time spine model](https://docs.getdbt.com/docs/build/metricflow-time-spine)
  (dbt refuses to parse a semantic layer without one).
- **You need:** workspace `writer`, plus `metadata` access to every table the definitions bind.

## Publish

```bash
dbt parse                       # writes target/manifest.json
dh semantic import dbt target/manifest.json
```

`dh` prints ``Imported as drafts. Promote with `dh semantic validate` then `publish`.``, then what landed and what
did not, as a table.

Without the CLI, the endpoint takes the artifact as its body. Send it as raw bytes rather than re-encoded JSON, so a
parse error points at the line you wrote:

```bash
curl -s -X POST "$DH/api/workspaces/analytics/semantic/imports/dbt" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: text/plain" \
  --data-binary @target/manifest.json
```

For a project named `shop` with a ratio metric and a metric filtered on another semantic model's dimension, the
response is:

```json
{
  "provider": "dbt",
  "run_id": "73e670d8-38df-46af-a529-9465417b72ac",
  "dry_run": false,
  "created": 1,
  "updated": 0,
  "removed": 0,
  "removed_models": [],
  "removed_metrics": [],
  "removed_dimensions": [],
  "affected_dashboards": [],
  "skipped": [
    {"ref": "metric.shop.us_revenue", "reason": "untranslatable_filter", "detail": null},
    {"ref": "metric.shop.avg_order_value", "reason": "unsupported_metric_type_ratio", "detail": null}
  ]
}
```

A dbt project becomes **one** DuckHaven semantic model, named after the project: dbt has no grouping finer than the
project, so the project is the subject area.

## How it maps

| dbt | DuckHaven | Notes |
| --- | --- | --- |
| `semantic_models[]` | Dataset | Bound to the relation the model built, from `node_relation` |
| Entity, `type: primary` | Dataset `primary_key` | What makes the dataset safe to join *to* |
| Entity, `type: foreign` / `unique` | Relationship (`many_to_one`) | Joined to whichever dataset declares the matching primary entity |
| Dimension, `type: categorical` | Categorical dimension | Prefixed with the dataset name if two semantic models declare it; see below |
| Dimension, `type: time` | Time dimension | `time_granularity` becomes the supported grains, from that grain upward |
| `defaults.agg_time_dimension` | The dataset's default time axis | |
| Measure `agg` + `expr` | Metric aggregation and expression | dbt splits these across measure and metric; DuckHaven keeps them together |
| Measure `agg_time_dimension` | Metric's bound time axis | The field that decides whether "last month" is right |
| Metric `filter` | Metric filter | dbt's Jinja is translated to SQL; see below |
| Metric `label` / `description` | Display name / description | |
| Metric `meta.duckhaven` | Caveat and display settings | See below |

!!! note "A name two semantic models both use gets qualified"
    dbt scopes dimension names per semantic model; DuckHaven scopes them per
    model, and a dbt project becomes one model. So if both `orders` and
    `customers` declare `status`, they arrive as `orders_status` and
    `customers_status`. A name only one semantic model declares keeps its bare
    form, and metrics keep pointing at the right axis either way.

### Settings dbt has no field for

dbt has no field for a metric's caveat or for how its number is shown, so set them
under `meta.duckhaven` on the metric. The keys are the ones a DuckHaven metric
takes, described in [Define metrics](define-metrics.md#say-how-the-number-is-shown):

```yaml
metrics:
  - name: revenue
    type: simple
    type_params:
      measure: order_total
    config:
      meta:
        duckhaven:
          caveat: Excludes refunds, recorded as negative amounts.
          format: currency
          currency: USD
          polarity: up_good
```

Both `config.meta` and a `meta` beside `config` are read. Display settings that do
not fit together are dropped together and reported as `invalid_presentation`; the
metric still imports, as a plain number.

## What is skipped, and why

Anything that cannot be represented faithfully is skipped and reported rather than approximated. Each entry comes back
in `skipped` with a reason.

| Reason | Meaning |
| --- | --- |
| `unsupported_metric_type_*` | Ratio, derived, cumulative and conversion metrics. DuckHaven metrics do not compose out of other metrics, so there is nothing to map them onto. |
| `unsupported_aggregation_*` | `median`, `percentile` and `sum_boolean` have no DuckHaven equivalent. |
| `untranslatable_filter` | Part of the metric's filter could not be resolved to a column. A filter can name only dimensions of the metric's own semantic model; a dimension of another one, or an `Entity()`, is not translated. |
| `invalid_presentation` | The metric's `meta.duckhaven` display settings do not fit together. Only the settings are dropped; the metric imports. |
| `no_primary_entity` | A foreign entity nobody declares as a key: there is no provable unique side, so the join could multiply rows. |
| `unknown_catalog` | The relation lives in a catalog this workspace does not attach. |

!!! warning "A metric whose filter cannot be translated is dropped, not imported unfiltered"
    dbt writes filters as Jinja, such as `{{ Dimension('order__status') }} != 'test'`. DuckHaven resolves those
    references to columns. If any part of a filter cannot be resolved, the whole metric is skipped, since without its
    filter it would compute over more rows than it should and give no sign of it. Fix the filter in dbt and import
    again.

## After importing

Imported definitions arrive as a **draft**, and nothing answers a question until somebody publishes the model:

```bash
dh semantic validate <project>
dh semantic publish  <project>
```

Validation resolves every binding against the live catalog. Publishing needs the workspace `owner` role and is refused
while anything is broken. Publishing the model makes all its metrics usable; you do not publish them one by one.

## Re-publishing and retiring

By default a payload is treated as dbt's **complete** set for the workspace, and
models missing from it are retired. Pass `--reconcile none` when publishing
a subset (`?reconcile=none` over HTTP).

Once a model is published, only a workspace `owner` can change or retire it, by an import too: anyone else gets **403**
`published_model`, and nothing is imported. Importing unchanged definitions needs only `writer`, so a pipeline can
publish on every merge. When a merge does change a published model, have an owner run the import, or give the
pipeline's service account the `owner` role.

An import that drops a metric or dimension a published [dashboard](../querying/dashboards.md) reads, or retires a model
one reads, is refused with **409** `breaking_dashboards` and imports nothing. To see what an import would remove and
break first, make a dry run, which changes nothing:

```bash
dh semantic import dbt target/manifest.json --dry-run
```

```text
Dry run, nothing changed: it would create 0 models, update 1 and remove 0.
It would remove shop.gross_revenue.
  would break sales-overview (Sales overview): reads shop.gross_revenue
```

Change those dashboards first, or import with `--allow-breaking` to break them on purpose (`?dry_run=true` and
`?allow_breaking=true` over HTTP). `dh dashboard impact shop.gross_revenue` lists every dashboard that reads a model,
metric or dimension, including drafts for a writer.

An imported model is read-only in DuckHaven: `PATCH` returns 409. Change it in dbt and import again, so the two copies
never disagree.

To remove everything dbt published:

```bash
dh semantic purge --provider dbt
```

A purge is refused in the same way while a published dashboard reads one of the models, unless `--allow-breaking`.

## If it goes wrong

### "Could not parse the artifact as JSON: …"

The import is refused with 422, and the message goes on to say a YAML document belongs to the `duckhaven` provider.
The body is not a dbt `manifest.json`, such as a YAML file or an empty body. Send the file `dbt parse` writes.

### Publishing is refused

`This model cannot be published until its definitions resolve.` A binding names a table or column the catalog does
not have. Run `dh semantic validate`, fix the definition in dbt, and import again.

### "'shop' was imported from 'dbt', so it can only be edited there."

Every edit to an imported model is refused with 409: it is edited at its source, dbt. Change the dbt project and
import again.

### "This import breaks 1 published dashboard: …"

The import is refused with 409 `breaking_dashboards`: it removes a metric, dimension or model that a published
dashboard reads. `dh` lists each dashboard and what it reads, from the refusal's `details.affected_dashboards`. Change
those dashboards, then import again, or import with `--allow-breaking`.

### A dashboard says the model is still a draft

Dashboards read published models only, and an import arrives as a draft. Publish the model with
`dh semantic publish <project>`.

## Related

- [Command-line quickstart](../getting-started/cli-quickstart.md): installing and signing in `dh`
- [Semantic layer](semantic-layer.md): what the definitions mean once they are imported
- [Define metrics](define-metrics.md): authoring in DuckHaven instead
- [Import lineage from dbt](import-dbt-lineage.md): the importer that reads the same manifest for lineage
