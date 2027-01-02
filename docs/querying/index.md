---
type: overview
---

# Querying

Write and run SQL in worksheets, save and schedule it, build dashboards, query from Python, dbt and dlt, and see what
each run did.

**Start here:** [Run queries](run-queries.md) · [Query execution](query-execution.md) · [Troubleshoot
queries](troubleshooting.md)

## In this section

<!-- section-index:start -->
<!-- vale off -->
| Page | What it covers |
|---|---|
| [Query execution](query-execution.md) | A query is checked by the API, sent to an agent, waits until the agent has memory to start it, runs, and is kept as a result file read a page at a time. |
| [Run queries](run-queries.md) | Write SQL in a worksheet, run it on an agent you choose, read the result, and find earlier runs in History. |
| [Saved queries](saved-queries.md) | Save a worksheet's SQL under a name so everyone in the workspace can open it, run it and schedule it. |
| [Schedule queries](schedule-queries.md) | Run a saved query automatically on a cron schedule, such as every night at 02:00, with every run recorded. |
| [Read query profiles](query-profiles.md) | Open a query's profile to see where its time and memory went, and whether it was slow because it waited or because it worked. |
| [Result cache](result-cache.md) | The result cache answers a repeated query from an earlier run's result when nothing it reads has changed, so it does not run again. |
| [Dashboards](dashboards.md) | A dashboard is a page of widgets, each showing a number, a chart or a table, written as one dashboard file. |
| [Explore a dashboard's data](explore-dashboards.md) | Click a dashboard's marks to filter by them, drag to select several, or drill into one and read the records behind it. |
| [Style a dashboard's charts](dashboard-charts.md) | A chart's colours, stacking, overlays and axes are keys of its widget in the dashboard file. |
| [Create and edit a dashboard](edit-dashboards.md) | Make a dashboard in the web app, edit its file beside a live preview, and save drafts that a workspace owner publishes. |
| [Manage dashboards in git](manage-dashboards-in-git.md) | Keep each dashboard's file in a git repository, review changes in pull requests, and let CI apply them to DuckHaven with dh. |
| [SQL sessions](sql-sessions.md) | A SQL session is a database connection that DuckHaven holds open on one agent, so a tool can run many statements that share state. |
| [Use Python data tools](use-python-data-tools.md) | Query DuckHaven from Python and read results into pandas, Polars or a marimo notebook with duckhaven-sql-connector. |
| [Connect dbt](connect-dbt.md) | Run a dbt project on DuckHaven with the dbt-duckhaven adapter, so models build in your catalogs on DuckHaven's agents. |
| [Load data with dlt](load-data-with-dlt.md) | Load data from any dlt source into DuckHaven tables with the dlt-duckhaven destination. |
| [Read the session audit trail](session-audit.md) | Use the Connections view of History to see which SQL sessions are holding agents, what a dbt or dlt run did, and why a session ended. |
| [System catalog](system-catalog.md) | The duckhaven catalog lets you query, read-only in SQL, what you can see in your catalogs and DuckHaven's own records of access, queries, compute, storage and the assistant. |
| [Troubleshoot queries](troubleshooting.md) | Find the message you see in the results pane, in History, or in a tool's error, then follow what to do. |
<!-- vale on -->
<!-- section-index:end -->
