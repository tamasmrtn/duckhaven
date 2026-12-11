---
type: overview
---

# Metadata & lineage

See who owns a table and when it was last written, trace where its data came from, and define the metrics the assistant
answers from.

**Start here:** [Lineage](lineage.md) · [Semantic layer](semantic-layer.md) · [Define metrics](define-metrics.md)

## In this section

<!-- section-index:start -->
<!-- vale off -->
| Page | What it covers |
|---|---|
| [Metadata](table-metadata.md) | Each catalog's own metastore owns its tables' structure; DuckHaven's database adds only facts the metastore does not track, such as owner and last write. |
| [Lineage](lineage.md) | DuckHaven's lineage graph shows where a table's data came from and what depends on it, from the SQL it runs and from tools such as dbt. |
| [Import lineage from dbt](import-dbt-lineage.md) | Publish your dbt project's manifest.json so DuckHaven's lineage graph shows the dependencies your models declare. |
| [Semantic layer](semantic-layer.md) | A semantic model records what your business terms mean and how they are calculated, so the AI assistant answers metric questions from agreed definitions. |
| [Define metrics](define-metrics.md) | Create a semantic model, define a metric on it, and publish it so the AI assistant answers from your definition. |
| [Import semantics from dbt](import-dbt-semantics.md) | Publish the semantic models and metrics defined in your dbt project to DuckHaven, so the assistant answers from them. |
<!-- vale on -->
<!-- section-index:end -->
