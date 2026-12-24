---
type: how-to
---

# Define metrics

Create a semantic model, define a metric on it, and publish it so the AI assistant answers from your definition.

See [Semantic layer](semantic-layer.md) for what these definitions mean and why they are shaped this way. The example
builds a `sales` model over `sales.analytics.orders` and `sales.analytics.customers` in the `analytics` workspace.

## Before you begin

- **You need:** workspace `writer` to author definitions and `owner` to publish them, and at least `metadata` access
  to every table the model binds, the same access that reading the table's schema needs.
- **The tables.** `orders` is the table from the [Quickstart](../getting-started/quickstart.md). Create `customers`
  beside it, in a worksheet:

    ```sql
    CREATE TABLE sales.analytics.customers (customer VARCHAR, country VARCHAR);
    INSERT INTO sales.analytics.customers VALUES
        ('acme', 'United States'),
        ('globex', 'Canada'),
        ('initech', 'United States');
    ```

- **For the REST examples,** set `DH` to your DuckHaven's address and `DH_TOKEN` to a
  [personal access token](../access/service-accounts.md).

## 1. Create a model

A model is one subject area. Keep it focused: accuracy falls off noticeably past about ten tables, so split a model
rather than grow it past that.

=== "Web app"

    **Semantic models** → **New model**, then enter `sales` as the **Identifier** and `Sales` as the
    **Display name**.

=== "REST API"

    ```bash
    curl -s -X POST "$DH/api/workspaces/analytics/semantic/models" \
      -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
      -d '{"slug": "sales", "name": "Sales"}'
    ```

    The response is the empty model, as a draft:

    ```json
    {
      "id": "aaa2d10d-913b-4af8-8268-9d3fdba6edfb",
      "slug": "sales",
      "name": "Sales",
      "status": "draft",
      "provider": "native",
      "metric_count": 0,
      "published_metric_count": 0,
      "dimension_count": 0,
      "dataset_count": 0,
      "broken_count": 0,
      …
    }
    ```

The identifier is used in URLs and by the assistant. It can be renamed later without breaking anything, because the
model's identity is not its name.

In the web app, the model's page has a **Dataset**, **Join**, **Dimension** and **Metric** button, each opening a form
for one of the steps below. The steps show the REST request, which takes the same fields and can be scripted.

## 2. Bind datasets

A dataset is a logical table pointing at a physical one. Bind both tables:

```bash
curl -s -X POST "$DH/api/workspaces/analytics/semantic/models/sales/datasets" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "orders", "catalog": "sales", "schema_name": "analytics", "table_name": "orders",
       "primary_key": ["order_id"]}'
curl -s -X POST "$DH/api/workspaces/analytics/semantic/models/sales/datasets" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "customers", "catalog": "sales", "schema_name": "analytics", "table_name": "customers",
       "primary_key": ["customer"]}'
```

Each response is the dataset, with `validation_state` `unchecked` until you [validate](#6-validate):

```json
{
  "id": "b926f833-c921-4209-b1f3-96f16dd16b31",
  "name": "orders",
  "description": null,
  "synonyms": [],
  "catalog": "sales",
  "schema_name": "analytics",
  "table_name": "orders",
  "primary_key": ["order_id"],
  "validation_state": "unchecked",
  "validation_detail": null
}
```

Declare `primary_key` on any dataset you intend to join *to*. Without it, that dataset cannot be the unique side of a
relationship, because a join without a key cannot promise one match per row.

## 3. Declare joins

```bash
curl -s -X POST "$DH/api/workspaces/analytics/semantic/models/sales/relationships" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "orders_to_customers", "left_dataset": "orders", "right_dataset": "customers",
       "join_columns": [{"left": "customer", "right": "customer"}]}'
```

The response is the relationship, with `"cardinality": "many_to_one"`. `left` is the many side. Traversal always runs
left → right, so put the fact table on the left. `one_to_many` is not accepted: see
[why joins only point one way](semantic-layer.md#why-joins-are-declared-and-only-in-one-direction).

## 4. Add dimensions

At least one time dimension, marked as the dataset's default:

```bash
curl -s -X POST "$DH/api/workspaces/analytics/semantic/models/sales/dimensions" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "ordered_on", "dataset": "orders", "kind": "time",
       "time_grains": ["day", "week", "month", "quarter", "year"], "is_default_time": true}'
```

And the categorical ones people slice by. Give them synonyms and a few sample values:

```bash
curl -s -X POST "$DH/api/workspaces/analytics/semantic/models/sales/dimensions" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "country", "dataset": "customers", "display_name": "Country",
       "synonyms": ["nation", "market"], "sample_values": ["United States", "Canada"]}'
```

Each response is the dimension. Without an `expr`, a dimension reads the column of the same name, so the responses
carry `"expr": "ordered_on"` and `"expr": "country"`.

Sample values are what let "customers in the US" find rows stored as `United States` instead of returning an empty
result with no explanation.

## 5. Define the metric

```bash
curl -s -X POST "$DH/api/workspaces/analytics/semantic/models/sales/metrics" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{
        "name": "revenue",
        "dataset": "orders",
        "display_name": "Revenue",
        "description": "Booked revenue from placed orders.",
        "agg": "sum",
        "expr": "amount",
        "filter": "amount > 0",
        "time_dimension": "ordered_on",
        "synonyms": ["turnover"],
        "caveat": "Excludes refunds, recorded as negative amounts.",
        "format": "currency",
        "currency": "USD",
        "polarity": "up_good"
      }'
```

The response is the metric, as a draft, with the calculation it compiles to in `expression`:

```json
{
  "id": "3e8dd89b-4075-4654-932b-fdecb47366ed",
  "name": "revenue",
  "dataset": "orders",
  "agg": "sum",
  "expr": "amount",
  "filter": "amount > 0",
  "time_dimension": "ordered_on",
  "caveat": "Excludes refunds, recorded as negative amounts.",
  "status": "draft",
  "expression": "SUM(amount) FILTER (WHERE amount > 0)",
  "validation_state": "unchecked",
  …
}
```

Two fields do the most work here:

- **`filter`** applies every time this metric is computed. It is where "excluding refunds" belongs, so it can
  never be forgotten.
- **`time_dimension`** decides which column a time filter uses. Without it, a question about "last month" may silently
  measure on the wrong date.

`caveat` is surfaced with every answer the metric produces, so a reader sees it at the moment they see the number.

### Say how the number is shown

`format`, `unit`, `currency` and `polarity` say how the number reads: that 0.25 is 25%, that 1250 is US dollars, that
a fall in churn is good news. They never change the value, so the value has to be in the unit its format expects.

| Field | Values | Meaning |
| --- | --- | --- |
| `format` | `number`, `percent`, `currency`, `duration`, `bytes` | A percent is a ratio, so 0.25 shows as 25%. A duration is in seconds and bytes are bytes; convert in `expr` when the column holds something else, such as `latency_ms / 1000.0`. |
| `unit` | 1 to 32 characters | What a plain number counts, such as `orders`. Only with `number`, or with no format. |
| `currency` | An ISO 4217 code, such as `USD` | Required with `currency`, and allowed only with it. |
| `polarity` | `up_good`, `down_good`, `neutral` | Which direction of change is good news, such as `down_good` for churn. Unset means neutral. |

All four are optional; a metric without them is a plain, neutral number. A combination that does not fit, such as a
currency on a percent metric, is refused with a 422 that names the problem. They come back on the metric and in
`definitions_used` of every compiled query. The web app's semantic pages do not show them; set and read them through
the API or an import.

To change one later, send only that field. Unlike the other fields, `null` clears one of these four, so moving a
metric off currency drops its currency:

```bash
curl -s -X PATCH "$DH/api/workspaces/analytics/semantic/models/sales/metrics/revenue" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{"format": "number", "currency": null, "unit": "dollars"}'
```

The response is the metric with `"format": "number"`, `"unit": "dollars"` and `"currency": null`.

### The shortcut: save one from a worksheet

Most metrics are first written as SQL in a worksheet. Rather than retyping the calculation here, highlight the
expression and choose **Save as metric…** from the worksheet toolbar.

DuckHaven splits what it can prove: `SUM(amount) AS revenue` arrives as `agg: sum`, `expr: amount`, named `revenue`.
Anything it cannot split faithfully, such as an arithmetic expression or two aggregates added together, arrives whole
in the expression field with `sum` as a starting point, for you to correct. Both fields are on the form, so a wrong
reading is visible before you save.

You still choose the model and the dataset, because a worksheet cannot know which subject area a calculation belongs
to. The metric is created as a **draft**, like any other.

## 6. Validate

```bash
curl -s -X POST "$DH/api/workspaces/analytics/semantic/models/sales/validate" \
  -H "Authorization: Bearer $DH_TOKEN"
```

```json
{"ok": true, "errors": [], "warnings": [], "checked_at": "2026-12-12T18:23:35.899210Z"}
```

Validation resolves every binding against the live catalog: that the tables exist, that every column an expression
names is still there, and that each declared join actually joins on a primary key. A failure lists each definition
with the reason, such as `Metric 'net' expression references column(s) that no longer exist: net_amount.`

In the web app, **Validate** does the same and lists whatever failed.

## 7. Check the SQL

Open the model and look at the **Preview** under each metric. It shows the SQL that definition compiles to, generated
by the same endpoint the assistant uses, so it is the SQL that will run.

Compile without executing at any time; `published_only=false` includes drafts:

```bash
curl -s -X POST "$DH/api/workspaces/analytics/semantic/compile?published_only=false" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{"model": "sales", "metrics": ["revenue"], "dimensions": ["country"], "grain": "month",
       "time_range": {"kind": "last_complete", "grain": "month", "n": 3}}' \
  | jq -r .sql
```

```sql
SELECT
  customers.country AS country,
  DATE_TRUNC('MONTH', orders.ordered_on) AS month,
  SUM(orders.amount) FILTER(WHERE
    orders.amount > 0) AS revenue
FROM sales.analytics.orders AS orders
LEFT JOIN sales.analytics.customers AS customers
  ON orders.customer = customers.customer
WHERE
  orders.ordered_on >= CAST('2026-09-01' AS DATE)
  AND orders.ordered_on < CAST('2026-12-01' AS DATE)
GROUP BY
  customers.country,
  DATE_TRUNC('MONTH', orders.ordered_on)
LIMIT 500
```

The whole response also carries `definitions_used`, and the caveat in `warnings`. Run the SQL in a worksheet to see
the numbers it gives:

| country | month | revenue |
|---|---|---|
| United States | 2026-10-01 00:00:00 | 472.25 |
| Canada | 2026-10-01 00:00:00 | 75.50 |

Add `"compare": "previous_year"` to compile the same question over the same dates a year earlier. The response then
carries `compare`, with that statement in `sql` and its window in `start` and `end`, beside the statement for the
window you asked for.

## 8. Publish

Publishing is two steps: the model, then each metric the assistant and dashboards should use. Publishing a model
validates it and leaves its metrics as they are, so a metric stays a draft until you publish it, including one added
to the model later. The model needs `owner`; a metric needs `owner` once its model is published, and `writer` before.

=== "Web app"

    Open the model and choose **Publish**. The message says how many metrics are still drafts, and a notice above the
    tabs names them. On the **Metrics** tab, choose **Publish** on each one. Its status changes to `published` and the
    notice goes. **Back to draft** takes a published metric back after a confirmation.

=== "REST API"

    ```bash
    curl -s -X POST "$DH/api/workspaces/analytics/semantic/models/sales/publish" \
      -H "Authorization: Bearer $DH_TOKEN"
    curl -s -X PATCH "$DH/api/workspaces/analytics/semantic/models/sales/metrics/revenue" \
      -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
      -d '{"status": "published"}'
    ```

    The first response is the model with `"status": "published"`, the second the metric with `"status": "published"`.

Until both are published, the assistant does not see the metric. Dashboards cannot read it either. Metrics in an
[imported](#importing-instead-of-authoring) model arrive published, so publishing the model is enough there.

## Importing instead of authoring

A whole model can be published from a YAML document, which is the right route when definitions live in version
control. This one, saved as `semantic.yaml`, describes the same model:

```yaml
version: 1
models:
  - slug: sales
    name: Sales
    datasets:
      - name: orders
        catalog: sales
        schema: analytics
        table: orders
        primary_key: [order_id]
      - name: customers
        catalog: sales
        schema: analytics
        table: customers
        primary_key: [customer]
    relationships:
      - name: orders_to_customers
        left: orders
        right: customers
        join: [{ left: customer, right: customer }]
    dimensions:
      - name: ordered_on
        dataset: orders
        kind: time
        default_time: true
      - name: country
        dataset: customers
        synonyms: [nation]
        sample_values: ["United States", "Canada"]
    metrics:
      - name: revenue
        dataset: orders
        agg: sum
        expr: amount
        filter: "amount > 0"
        measured_on: ordered_on
        synonyms: [turnover]
        caveat: Excludes refunds, recorded as negative amounts.
        format: currency
        currency: USD
        polarity: up_good
```

```bash
curl -s -X POST "$DH/api/workspaces/analytics/semantic/imports/duckhaven" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: text/plain" \
  --data-binary @semantic.yaml
```

```json
{
  "provider": "duckhaven",
  "run_id": "6ac60d6c30ae43fe83bd991b3491a466",
  "dry_run": false,
  "created": 1,
  "updated": 0,
  "removed": 0,
  "changed_published_models": [],
  "removed_models": [],
  "removed_metrics": [],
  "removed_dimensions": [],
  "affected_dashboards": [],
  "skipped": []
}
```

Notes on importing:

- By default the payload is treated as the **complete** set for that provider, and models missing from it are
  retired. Pass `?reconcile=none` when publishing a subset.
- A typo in one metric costs that metric, not the whole file. Anything unusable comes back in `skipped` with a reason.
- Display settings that do not fit together, such as `format: percent` with a `currency`, are dropped together and
  reported as `invalid_presentation`. The metric itself still imports, as a plain number.
- Imported models are read-only in the UI. A model has exactly one owner, so edit it at the source and import
  again.
- Imports arrive as drafts. Publishing the model stays a person's decision, and once it is published, an import that
  changes it needs the workspace `owner` role.

## Removing a definition

Removing a definition needs the same workspace `writer` role as adding one, and never touches the table underneath:

```bash
curl -s -X DELETE "$DH/api/workspaces/analytics/semantic/models/sales/metrics/revenue" \
  -H "Authorization: Bearer $DH_TOKEN"
```

It returns `204` with no body.

Two removals are refused while something depends on what they remove.

**Deleting a dimension is refused while a metric is measured on it.** Rebind the metric to another time dimension, or
remove it, and the delete succeeds. With the binding cleared, the metric would look like one that never had a time
axis, and the compiler would measure it on the dataset's default date: the same question would return a different
number, with no error. The metric is never deleted as a side effect either way.

<!-- vale DuckHaven.Dashes = NO -->
**Deleting a dataset is refused while anything still binds it.** The 409, with the error code `dataset_in_use`, names
every dimension, metric and relationship in the way, and lists them again in `details.dependents`: "'orders' still has
dimension 'ordered_on', metric 'revenue', relationship 'orders_to_customers'. Remove them first — deleting the dataset
would delete them too."
<!-- vale DuckHaven.Dashes = YES -->

The bindings cascade in the database, so allowing this would quietly destroy every definition on the dataset.

Reusing a name is refused the same way: each of `datasets`, `dimensions`, `metrics` and `relationships` is unique
within a model, and a repeat comes back as **409**, such as `This model already has a dataset called 'orders'.`

!!! note "Imported models are removed at their source"
    `DELETE` on a definition in an imported model returns **409**, like every
    other edit. Deleting it here would only last until the next import.

## Testing that it works

Ask the assistant a question the model covers:

> What was revenue in October 2026, by country?

**Activity** under the answer should show `search_semantic`, then `query_metric` naming the `sales` model and the
`revenue` metric, and the answer quotes the caveat. If it shows `run_sql` with hand-written aggregation instead, the
model or the metric is not published, or its synonyms do not include the words being used.

## If it goes wrong

### "This model cannot be published until its definitions resolve."

Validation found a binding that does not resolve, and the 422 lists each one. Open the model, fix each definition
marked `broken`, validate, and publish again.

### "Metric 'revenue' is a draft in 'sales' …"

The model is published but the metric is not. Publish it as in [step 8](#8-publish).

### "revenue is measured on 'ordered_on'. Rebind or remove it first …"

You tried to delete a dimension a metric is measured on. Point the metric at another time dimension first, or delete
the metric.

### "'sales' was imported from 'duckhaven' and is edited there, not here."

The model came from an import, so every edit and every definition delete is refused with 409. Edit it where it came
from, then import again; a model has one owner.

### An import skips a model with `slug_owned_by_other_provider`

A model with that slug already exists from another source, such as one built by hand, and the import returns 200 with
the model in `skipped`. Delete the other model, or give the imported one a different slug.

## Related

- [Semantic layer](semantic-layer.md): what models, metrics and dimensions mean, and their lifecycle.
- [Import dbt semantic models](import-dbt-semantics.md): the same definitions, from a dbt project.
- [Use the AI assistant](../ai/use-the-assistant.md): asking questions the model answers.
- [How access works](../access/how-access-works.md): the roles that author and publish.
