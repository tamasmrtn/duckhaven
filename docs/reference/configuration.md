---
type: reference
---

# Configuration reference

Every DuckHaven setting is an environment variable, listed with its default and what it changes on the page for its
area.

The control plane reads the Compose stack's `.env` file. Every value is optional: with no `.env` at all, the stack
generates persistent secrets on first boot. Agents read their own environment. After changing `.env`, apply it with
`docker compose up -d`.

For task-oriented guidance see [Install](../deployment/install.md). An agent's own settings are in
[Agent configuration](agent-configuration.md).

## Settings by area

| Area | Settings for |
|---|---|
| [Core configuration](configuration/core.md) | Images, secrets, the control-plane database, Polaris, the bundled object store, browser security, sign-in (OIDC, LDAP), the audit log, high availability, metrics and tracing |
| [Catalog configuration](configuration/data.md) | DuckLake, the system catalog, the maintenance advisor, lineage ageing, catalog storage migrations |
| [Query configuration](configuration/queries.md) | SQL sessions, the result cache, the scheduler, dashboard queries |
| [Compute configuration](configuration/compute.md) | Agent images and runtimes, elastic compute on Docker or Azure |
| [AI assistant & MCP configuration](configuration/ai.md) | The AI assistant and the MCP server |

## Agent

Agents read their own environment, not the control plane's `.env`. Every agent setting is in
[Agent configuration](agent-configuration.md).

## Related

- [Agent configuration](agent-configuration.md): the settings each agent reads.
- [Permissions](permissions.md): the roles and permissions settings here refer to.
- [Docker Compose](../deployment/install.md): where the `.env` these settings go in lives.
