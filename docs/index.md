---
title: A self-hosted data lakehouse for DuckDB
description: >-
  DuckHaven is a self-hosted data lakehouse: browser worksheets, governed Iceberg and DuckLake catalogs, and DuckDB
  compute that scales to zero, on your own infrastructure.
template: home.html
hide:
  - navigation
  - toc
---

## What do you want to do?

<div class="grid cards" markdown>

-   :material-rocket-launch:{ .lg .middle } __Run your first query__

    ---

    - [Quickstart](getting-started/quickstart.md): install the stack and query a table in fifteen minutes
    - [Run queries](querying/run-queries.md): worksheets, agents and History
    - [Command line (dh)](getting-started/cli-quickstart.md): query from a terminal or a script

-   :material-connection:{ .lg .middle } __Query from your tools__

    ---

    - [Connect dbt](querying/connect-dbt.md)
    - [Use Python data tools](querying/use-python-data-tools.md): pandas, Polars, marimo
    - [Load data with dlt](querying/load-data-with-dlt.md)
    - [Connect an MCP client](ai/connect-mcp-client.md): Claude Code, Cursor

-   :material-shield-account:{ .lg .middle } __Control who sees what__

    ---

    - [How access works](access/how-access-works.md): the four layers
    - [Manage users & access](access/manage-users.md)
    - [Connect an IdP (SSO)](access/connect-idp.md)
    - [Scoped access](access/scoped-access.md): grants down to one table

-   :material-database:{ .lg .middle } __Store and keep data__

    ---

    - [Catalogs](data/catalogs.md): Iceberg or DuckLake
    - [Configure storage](data/configure-storage.md): your own S3 or ADLS bucket
    - [Snapshots & time travel](data/snapshots-time-travel.md)
    - [Lakehouse maintenance](data/maintenance.md)

-   :material-server-network:{ .lg .middle } __Run and scale compute__

    ---

    - [Agents](compute/agents.md)
    - [Elastic compute](compute/elastic-compute.md): agents that start on demand
    - [Scaling compute](compute/scaling.md)

-   :material-lifebuoy:{ .lg .middle } __Fix a problem__

    ---

    - [Troubleshoot queries](querying/troubleshooting.md)
    - [Troubleshoot sign-in and access](access/troubleshooting.md)
    - [Troubleshoot compute](compute/troubleshooting.md)
    - [Troubleshoot the deployment](operations/troubleshooting.md)

</div>

## Browse by section

[Get started](getting-started/index.md) · [Querying](querying/index.md) · [Data & storage](data/index.md) ·
[Metadata & lineage](metadata/index.md) · [AI assistant & MCP](ai/index.md) · [Access](access/index.md) ·
[Compute](compute/index.md) · [Deploy](deployment/index.md) · [Operate](operations/index.md) ·
[Reference](reference/index.md) · [Contributing](developer/contributing.md)
