---
type: reference
---

# Lineage, migration & agent endpoints

Endpoints for a table's lineage graph and lineage import, moving a catalog to another storage backend, and per-agent
access and monitoring.

## Lineage

Read the [lineage](../../metadata/lineage.md) graph around a table, and import lineage produced elsewhere.

| Method and path | Purpose |
|---|---|
| `GET …/catalogs/{catalog}/schemas/{schema}/tables/{table}/lineage` | The graph around a table. `metadata` tier on the table |
| `POST …/lineage/imports` | Import edges from any producer. Workspace `writer`, plus `writer` on each target's catalog |
| `POST …/lineage/imports/{provider}` | Import a producer's own file: `dbt` takes a `manifest.json`, or `{"manifest": …, "catalog": …}` for column detail. Same access |
| `DELETE …/lineage/imports?provider=⟨name⟩` | Remove every edge a producer asserted. Workspace `owner` |

`…` stands for `/api/workspaces/{workspace}`.

The read takes `direction` (`upstream`, `downstream` or `both`, the default), `depth` (1–5, default 2), a repeatable
`provider` filter, and a repeatable `columns_for` of node keys. The response has `nodes`, `edges`, `truncated`, `hidden`
and `columns_truncated`:

- `truncated` is `true` when a limit stopped the walk early.
- `hidden` is `true` when the walk reached a catalog the workspace does not attach and dropped it. It is a bare flag,
  so you can tell "nothing here" from "something you may not see" without learning what was withheld.

A node's `kind` is `table`, `external` (an asset outside DuckHaven, named by whoever imported it) or `redacted` (a table
in a scoped catalog you hold no grant on, shown without names so the graph keeps its shape). Every node has
`column_count`, the number of its columns that take part in the lineage around it, so a client can decide whether a
node is worth opening; it is `0` for a redacted node.

Each edge has a `providers` list, one entry per producer with its own `first_seen_at`, `last_seen_at`,
`observation_count`, `stale` and `column_lineage`, plus edge totals and a `stale` that is `true` only when every
producer's claim is stale.

### Column detail

`columns` is filled only for edges that touch a node named in `columns_for`. Column detail grows with the tables'
width, not the number of nodes, so a client fetches it for the nodes it shows. `columns_truncated` is `true` when a
limit cut it short; the graph's shape is still complete. Each entry has `source_column`, `target_column`, the
`providers` that assert it and `stale`. Column detail is withheld when either end is `redacted`.

`column_lineage` says how to read an empty `columns`:

| Value | Meaning |
|---|---|
| `derived` | Worked out. With no columns listed, no value of the source reaches the target: it was joined or filtered on |
| `unsupported` | Something tried and could not establish it |
| `unknown` | Nothing tried |

On import, an edge takes a `columns` list of `{source_column, target_column}` and an optional `column_lineage`. Left
out, it is `derived` when columns were sent and `unknown` otherwise. Send `derived` with an empty list to state that
you checked and nothing flows; any other value is a **422**.

The provider name `execution` is reserved for lineage DuckHaven derives from SQL it ran: importing under it is a
**422**, and it cannot be removed. Imports are idempotent. Edges whose ends cannot be resolved are returned in
`skipped`, with a **200**, instead of failing the batch.

## Catalog storage migrations

Move a catalog to another [storage backend](../../data/storage-backends.md). Every endpoint needs the catalog's creator,
or an admin with `catalogs:admin`; starting one also needs `storage:manage`. See
[Migrate a catalog's storage](../../data/migrate-catalog-storage.md).

| Method and path | Purpose |
|---|---|
| `POST /api/catalogs/{catalog_id}/migrations` | Start one. Body: `{"target_storage_backend_id": "⟨uuid⟩"}`. **202** with the migration, `pending` |
| `GET /api/catalogs/{catalog_id}/migrations` | The catalog's migrations, newest first |
| `GET /api/catalogs/{catalog_id}/migrations/{migration_id}` | Status and progress: phase, table counts, bytes, per-table state |
| `GET /api/catalogs/{catalog_id}/migrations/{migration_id}/logs` | The log. `?after=⟨seq⟩` returns only newer events, for polling |
| `POST /api/catalogs/{catalog_id}/migrations/{migration_id}/cancel` | Cancel, before cutover only |

While a migration runs, the catalog is read-only: writes in any workspace that attaches it answer **409**
`catalog_read_only`. Reads work.

## Agents

### Per-agent access

Every endpoint under `/api/admin/agents/{agent_id}` checks your [tier](../../access/agent-access.md) on that agent,
`use`, `operate` or `admin`. The `agents:manage` permission gives `admin` on every agent.

| Tier | Endpoints |
|---|---|
| `use` | `GET …/{agent_id}`, `GET …/{agent_id}/monitoring`, and `GET …/{agent_id}/queries`, which also needs `queries:admin` |
| `operate` | `POST …/{agent_id}/restart`, `/terminate` and `/disconnect`, and `DELETE …/{agent_id}/credential` |
| `admin` | `DELETE …/{agent_id}`, and the access endpoints below |

`POST /api/admin/agents/elastic`, `POST /api/admin/agents/bootstrap` and `GET /api/admin/agents/compute-options` need
the `agents:manage` permission, because they concern the fleet, not one agent. `POST …/elastic` takes an optional
`access_mode` (`open`, the default, or `restricted`), applied before the agent is provisioned.

An agent you hold no tier on is invisible: it is left out of `GET /api/agents`, `GET /api/admin/agents` and
`GET /api/admin/agents/metrics`, and its own routes answer **404**. A tier that is too low answers **403**
`agent_forbidden`. The `use` check also applies wherever you name an agent for work: a query or SQL session with
`agent_id`, a schedule's `agent_id`, or a saved query's `default_agent_id`.

Every agent object has `access_tier`, your tier on it, and `access_mode`, `open` or `restricted`.

| Method and path | Purpose |
|---|---|
| `GET /api/admin/agents/{agent_id}/access` | The access mode, the grants, and the people and workspaces you could grant to |
| `PATCH /api/admin/agents/{agent_id}/access-mode` | Body `{"access_mode": "open"}` or `"restricted"`. Returns the full access payload |
| `PUT /api/admin/agents/{agent_id}/grants` | Add or change a grant. Body: a `user_id` or a `workspace_id`, and a `tier`. **201** on create, **200** on change. **422** for neither or both principals, or `admin` for a workspace |
| `DELETE /api/admin/agents/{agent_id}/grants/{grant_id}` | Revoke a grant. **204** |

### Agent monitoring

The two endpoints behind an agent's [Monitoring tab](../../compute/agent-monitoring.md):

| Method and path | Purpose |
|---|---|
| `GET /api/admin/agents/{agent_id}/monitoring` | Every series for one time range on a shared bucket grid: `buckets`, lifecycle `spans` and a `summary`. Takes `window` (`1h`, `3h`, `8h`, `12h`, `24h`, `3d`, `7d`; default `8h`, up to the present) **or** `start` and `end` (at least 5 minutes, clamped to the present and to retention). **422** for both, an unknown window, only one of `start` and `end`, or too short a range |
| `GET /api/admin/agents/{agent_id}/queries` | The runs that were running or waiting between `start` and `end` (both required), as a page. `sort` by `started_at`, `duration`, `wait`, `peak_memory`, `cpu_time`, `spill` or `bytes_read`, with `dir`; runs without a value sort last. Optional `status`, `cursor` and `limit` (at most 200). Needs `use` and `queries:admin`, because it lists other workspaces' SQL |

## Related

- [REST API](../rest-api.md): authentication, pagination and the conventions every endpoint follows.
- [Lineage](../../metadata/lineage.md): what the lineage graph records.
- [Agent access](../../access/agent-access.md): the tiers the agent endpoints check.
