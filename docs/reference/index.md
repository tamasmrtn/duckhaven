---
type: overview
---

# Reference

Exact values for everything: settings, permissions, SQL support, the REST and SQL sessions APIs, the CLI, errors,
metrics and system tables.

**Start here:** [Configuration](configuration.md) · [Permissions](permissions.md) · [SQL support](sql-support.md) ·
[Errors](errors.md)

## In this section

<!-- section-index:start -->
<!-- vale off -->
| Page | What it covers |
|---|---|
| [Configuration reference](configuration.md) | Every DuckHaven setting is an environment variable, listed with its default and what it changes on the page for its area. |
| [Core configuration](configuration/core.md) | Settings for the control plane itself: images, secrets, its database, Polaris, the bundled object store, browser security, sign-in, the audit log, high availability and telemetry. |
| [Catalog configuration](configuration/data.md) | Settings for DuckLake catalogs, the system catalog, the maintenance advisor, lineage ageing and catalog storage migrations. |
| [Query configuration](configuration/queries.md) | Settings for SQL sessions, the result cache, the scheduler and how a dashboard's queries reach an agent. |
| [Compute configuration](configuration/compute.md) | Settings for the agent image each runtime runs, and for elastic compute on a Docker host or in Azure Container Instances. |
| [AI assistant & MCP configuration](configuration/ai.md) | Settings for the AI assistant's model and limits, and for the MCP server that lets an external AI agent work with DuckHaven. |
| [Metrics](metrics.md) | Every Prometheus metric the API serves at GET /api/metrics. |
| [SQL support](sql-support.md) | DuckHaven runs DuckDB SQL, checked against an allowlist before an agent runs it; statements such as ATTACH, INSTALL and SET are rejected. |
| [Dashboard files](dashboard-spec.md) | A dashboard is one YAML file, &lt;name&gt;.dashboard.yml, that lists parameters and rows of widgets. |
| [Chart options](dashboard-chart-options.md) | A line, area, bar or combo widget takes the keys on this page to set its colours, stacking, overlays and axes. |
| [Other chart types](dashboard-chart-types.md) | A pie, scatter, funnel, waterfall, gauge or radar widget draws what a line or a bar does not, and a kpi can add a target and its history. |
| [Distribution and flow charts](dashboard-distribution-charts.md) | A histogram or boxplot widget shows how values spread, a heatmap colours a grid or a calendar, a treemap or sunburst nests parts in a whole, and a sankey draws flows. |
| [Tables and pivots](dashboard-tables.md) | A table widget lists rows that readers sort, search and page, and a pivot widget adds metrics up in a grid of rows and columns. |
| [Drill through](dashboard-drill-through.md) | A data widget's drill_through sets what lies behind its marks: the records that add up to one, and links to other dashboards or addresses. |
| [Dashboard parameters](dashboard-parameters.md) | A dashboard parameter is a filter above a dashboard's widgets, which they read as $name. |
| [Permissions](permissions.md) | Every global permission, workspace role, data-grant tier and agent tier in DuckHaven, and what each one allows. |
| [Audit events](audit-events.md) | Every action the access audit log records, the fields each event carries, and what each action puts in before, after and details. |
| [System catalog tables](system-catalog.md) | Every table of the duckhaven system catalog: what it holds, the permission it needs, how often it is refreshed and how long it keeps its rows. |
| [info_schema tables](system-catalog-info-schema.md) | Every column of the duckhaven.info_schema tables, which any member of a workspace queries in SQL to list its catalogs, schemas, tables, columns, macros and semantic models. |
| [Access and lineage tables](system-catalog-access.md) | Every column of the duckhaven.access and duckhaven.lineage tables: the audit log, current access, accounts, tokens, which tables each query used, and lineage. |
| [Operations tables](system-catalog-operations.md) | Every column of the duckhaven tables of queries, SQL sessions, schedules, compute, storage and the assistant: the query, jobs, compute, storage and ai schemas. |
| [Agent configuration](agent-configuration.md) | Every environment variable an agent reads; the compute backend sets the ones an agent needs to start, such as CONTROL_PLANE_URL and BOOTSTRAP_TOKEN. |
| [CLI reference](cli.md) | Every dh command, its summary and its flags. |
| [REST API](rest-api.md) | DuckHaven's REST API, under /api, does everything the web UI does, so any task can be scripted with a token. |
| [Query endpoints](rest-api/queries.md) | Endpoints that run a query, describe it, read its results as JSON, Arrow or Parquet, list query history and save queries. |
| [Workspace content endpoints](rest-api/workspace.md) | Endpoints for a workspace's metadata tree, your worksheets, finding things by name, and semantic models. |
| [Dashboard endpoints](rest-api/dashboards.md) | Endpoints that store dashboard files, edit and publish drafts, apply a file from git, preview a file and propose changes. |
| [Dashboard run endpoint](rest-api/dashboard-runs.md) | Running a dashboard executes each of its data widgets as you and streams every widget's result back as a server-sent event. |
| [Lineage, migration & agent endpoints](rest-api/lineage-and-agents.md) | Endpoints for a table's lineage graph and lineage import, moving a catalog to another storage backend, and per-agent access and monitoring. |
| [SQL sessions API](sql-sessions-api.md) | The endpoints a driver uses to open a SQL session, run statements in it, stage files and close it. |
| [API versions](api-versions.md) | GET /api/version reports api_version, an integer that changes only when a change breaks existing API clients. |
| [Errors](errors.md) | Every API error has an HTTP status and a stable error code; this page lists each code, what causes it and what to do. |
| [Operator scripts](operator-scripts.md) | The helper scripts under scripts/ back up Postgres, check DuckLake catalogs and stored SQL, review the assistant's answers and wait for the stack to start. |
<!-- vale on -->
<!-- section-index:end -->
