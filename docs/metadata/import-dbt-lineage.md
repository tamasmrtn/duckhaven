---
type: how-to
---

# Import lineage from dbt

Publish your dbt project's `manifest.json` so DuckHaven's lineage graph shows the dependencies your models declare.

If your transformations already live in a dbt project, its DAG is a description of your lineage that somebody has
already written down. DuckHaven can import it, so the catalog shows the relationships your project declares alongside
the ones DuckHaven [observes for itself](lineage.md).

## Before you begin

- **You need:** the `target/manifest.json` your project writes, and a token with workspace `writer` access — see
  [Service accounts](../access/service-accounts.md). Where a target table's catalog is attached `scoped`, the token
  also needs `writer` on that catalog.

## Publishing the manifest

Send the artifact exactly as dbt wrote it. There is nothing to extract or transform first:

```sh
dh lineage import dbt target/manifest.json
```

It says what changed. For a project with one model, `revenue_by_country`, that reads two sources, `orders` and
`customers`:

```text
created 2, updated 0, removed 0, skipped 0
field    value
created  2
updated  0
removed  0
skipped  []
```

Adding `--catalog-json target/catalog.json` also imports
[column-level lineage](#column-level-lineage); the manifest alone gives you table-to-table.

### Without the CLI

The endpoint takes the artifact as its body, so `curl` works too. The
[two-file form](#column-level-lineage) goes under one object, which is the part worth getting right:

```sh
curl -fsS -X POST "$DH/api/workspaces/analytics/lineage/imports/dbt" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  --data @target/manifest.json
```

```json
{"created": 2, "updated": 0, "removed": 0, "skipped": []}
```

Open any imported table in the catalog explorer and the Lineage tab shows the graph, with each edge labelled `dbt`.

### When to publish

**Publish when the project changes, not when it runs.** The manifest describes the dependencies your *code* declares,
so it changes when someone edits a model — not when a schedule fires. Re-posting an unchanged manifest is harmless but
achieves nothing.

The natural home is therefore the pipeline that deploys the project — a merge to your main branch — rather than the
job that runs it:

```yaml
# CI, on merge. `dbt parse` needs no warehouse: it reads the project and
# writes target/manifest.json without connecting or executing anything.
# DH_HOST, DH_TOKEN and DH_WORKSPACE come from the job's environment.
- run: pip install duckhaven-cli
- run: dbt parse --target prod
- run: dh lineage import dbt target/manifest.json
```

!!! note "Publish once per environment"
    A node's `database` and `schema` come from the dbt target, so `dev` and `prod` produce different manifests
    describing different tables. Publish each one against the workspace that owns those catalogs, using the matching
    `--target`. Publishing a developer's local target into a shared workspace would add that developer's personal
    schema to everyone's graph.

Keep publishing an explicit step rather than something a `dbt run` does implicitly. Lineage is a governance side
effect: if the API is unreachable, that should fail a small visible CI step, not the pipeline that moves your data.

!!! tip "Credentials for CI"
    `dh` reads `DH_HOST`, `DH_TOKEN` and `DH_WORKSPACE` from the environment, so no config file is
    needed in a pipeline. Use a [service-account token](../access/service-accounts.md) rather than a personal
    one: a token tied to a person expires and disappears when they leave.

## How your project maps onto the catalog

DuckHaven reads the physical relation behind each dbt resource rather than its model name, so a model with a
configured `alias` points at the table it actually writes. Which field carries that name depends on the resource: a
model, seed or snapshot uses `alias`; a **source** has no `alias` and names its table with `identifier`, where `name`
is only the handle `source('crm', 'customers')` uses.

| In dbt | In DuckHaven |
|---|---|
| `database` | the catalog slug |
| `schema` | the schema |
| `alias` for a model/seed/snapshot, `identifier` for a source | the table |
| `ref()` / `source()` dependencies | edges into that model |
| `invocation_id` | the import batch |

**Models, seeds, snapshots and sources** become part of the graph. **Tests, analyses, operations, macros and metrics**
do not — they produce no persistent dataset, so a model depending on a test says nothing about where its data came
from. Disabled resources are skipped.

### Sources outside DuckHaven

A dbt `source` whose `database` is not one of the workspace's catalogs is kept as an **external asset**, labelled with
that database name. This is the usual case for a source that lands in your warehouse from somewhere else: the graph
keeps its roots instead of starting halfway through the pipeline.

A *model* targeting an unknown catalog is treated differently — it is skipped and reported in `skipped`, because
DuckHaven cannot be building a table in a catalog it does not attach. Usually this means the workspace is missing a
catalog attachment, or the project's `database` does not match the catalog's slug.

## Re-publishing

Publishing is idempotent: posting the same manifest twice changes nothing except when each relationship was last
seen. Posting a *changed* manifest removes the **dbt** edges missing from it, scoped to the models the payload actually
mentions — so a manifest covering part of a project will not delete lineage for the rest of it.

Reconciliation never touches edges from another producer. Lineage DuckHaven derived itself always survives an import,
which is what makes the two comparable: if dbt stops declaring a dependency that execution-derived lineage still shows,
the graph keeps both and labels them, and that disagreement is usually worth a look.

## Retiring the integration

If you stop running dbt, remove its edges so the graph stops claiming relationships nothing will refresh:

```sh
dh lineage purge --provider dbt
```

This requires workspace **owner**.

## Column-level lineage

Publishing `catalog.json` alongside the manifest gets you [column-level
lineage](lineage.md#column-level-lineage) for your dbt models as well as table-level.

Generate both, then send them together:

```sh
dbt docs generate                      # writes manifest.json *and* catalog.json
dh lineage import dbt target/manifest.json --catalog-json target/catalog.json
```

The endpoint takes both artifacts under one object, so without the CLI you assemble that yourself. Pipe it into
`curl` rather than passing it as an argument: a manifest is hundreds of kilobytes, more than a shell accepts on one
command line.

```sh
jq -n --slurpfile m target/manifest.json --slurpfile c target/catalog.json \
    '{manifest: $m[0], catalog: $c[0]}' \
  | curl -fsS -X POST "$DH/api/workspaces/analytics/lineage/imports/dbt" \
      -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
      --data @-
```

The response has the same counts as for the manifest alone.

Publishing the manifest on its own still works and still gives you table-level lineage; nothing about the existing
request shape changed.

**Why two artifacts.** dbt does not publish column-to-column derivation — `manifest.json` records column *definitions*,
and column-level lineage is a hosted-platform feature rather than something in the artifacts. What dbt *does* publish is
each model's `compiled_code`: the exact SQL it ran, with every `ref()` and `source()` already resolved. DuckHaven reads
the columns out of that with the same analysis it applies to SQL it runs itself, which needs each upstream relation's
column list — and that is what `catalog.json` carries.

Two things follow from that:

- **`dbt docs generate` is what produces `catalog.json`.** A `dbt compile` or `dbt run` alone writes the manifest but
  not the catalog, so column detail needs the extra step.
- **Only compiled models get column detail.** A model dbt parsed but never compiled has no SQL to read. Its table-level
  edges are unaffected.

Sources outside DuckHaven are a known gap: a model reading a database DuckHaven does not manage keeps its table-level
edge, but the columns coming from it cannot be tied to an asset, so that edge reports column detail as unavailable
rather than claiming nothing flows.

## Check that it worked

The response counts what changed, such as `{"created": 2, "updated": 0, "removed": 0, "skipped": []}` for one model
that reads two sources; publishing the same manifest again counts them as `updated`. Open a model's table in the
catalog explorer: on the **Lineage** tab its upstream edge lists `dbt` among its producers. If the model has also run
through DuckHaven, the same edge lists `execution` too, with column detail from the SQL.

## Show the dashboards in dbt's lineage

Lineage can also run the other way. `dh dashboard exposures`, in `dh` 0.5.0 or later, writes the workspace's published
[dashboards](../querying/dashboards.md) as dbt [exposures](https://docs.getdbt.com/docs/build/exposures), so dbt's
lineage shows which dashboards read a model before someone changes it:

```bash
dh --output models/duckhaven_exposures.yml dashboard exposures target/manifest.json
```

Each published dashboard that reads a model, seed, snapshot or source in the manifest becomes an exposure of type
`dashboard`, with its title, description and link. A query widget reads the tables of its metrics and dimensions, and
an SQL widget the tables in its SQL. A table matches a dbt resource by catalog, schema and table, as
[the import maps one](#how-your-project-maps-onto-the-catalog). A dashboard that reads nothing in the manifest is
left out, and `dh` names it.

- dbt requires an owner for each exposure: `--owner-name`, `DuckHaven` by default, and `--owner-email`.
- An exposure's name takes letters, digits and underscores, so `sales-overview` becomes `sales_overview`.
- Write the file again when the dashboards change, rather than editing it.

## If it goes wrong

### Everything comes back 0, and no edges appear

The manifest declares no dependencies DuckHaven can map. dbt records an edge only for `ref()` and `source()`, so a
model that names its tables directly (`from sales.analytics.orders`) has none. Declare the table as a source and read
it with `{{ source('analytics', 'orders') }}`.

### A model is listed in `skipped` with `unknown_catalog`

The entry names the relation, such as `{"ref": "warehouse.analytics.elsewhere", "reason": "unknown_catalog"}`: the
model's `database` is not a catalog the workspace attaches. Attach the catalog, or make the dbt target's `database`
match the catalog's slug.

### `403` on publish

The token's account is not a `writer` in the workspace, or lacks `writer` on a scoped catalog a model targets.

## Notes

- Very large projects: a single import is capped at 5,000 edges. Beyond that, use the generic
  `POST /api/workspaces/{workspace}/lineage/imports` endpoint and send edges in batches.
- If your dbt project runs *against* DuckHaven through a [SQL session](../querying/sql-sessions.md), you will also get
  execution-derived lineage for free — no import needed for the models that actually ran. Publishing the manifest is
  still worth it: it covers models a given run did not build, and it is what makes "declared" and "observed"
  comparable. The two agree most of the time; where they do not, both are shown.

## Related

- [Lineage](lineage.md) — how the graph works and what it means.
- [SQL sessions](../querying/sql-sessions.md) — connecting dbt to DuckHaven.
- [Service accounts](../access/service-accounts.md) — minting a token for automation.
- [Manage dashboards in git](../querying/manage-dashboards-in-git.md) — applying dashboard files from CI.
