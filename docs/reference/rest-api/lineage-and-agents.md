---
type: reference
---

# Lineage, migration & agent endpoints

Endpoints for a table's lineage graph and lineage import, moving a catalog to another storage backend, and per-agent
access and monitoring.

## Lineage

Read the [lineage](../../metadata/lineage.md) graph around a table, and import lineage produced elsewhere.

| Method and path | Requires | Purpose |
|---|---|---|
| `GET …/catalogs/{catalog}/schemas/{schema}/tables/{table}/lineage` | Any member, with the `metadata` tier on the table | [The graph around a table](#lineage-graph) |
| `POST …/lineage/imports` | `writer`, plus the `writer` tier on each target table | [Import edges](#importing-lineage) from any producer |
| `POST …/lineage/imports/{provider}` | `writer`, plus the `writer` tier on each target table | Import a producer's own file: `dbt` takes a `manifest.json`, or `{"manifest": …, "catalog": …}` for column detail |
| `DELETE …/lineage/imports?provider=⟨name⟩` | `owner` | Remove every edge a producer asserted for tables in the workspace's catalogs |

`…` stands for `/api/workspaces/{workspace}`.

### `GET /api/workspaces/{workspace}/catalogs/{catalog}/schemas/{schema}/tables/{table}/lineage` {#lineage-graph}

Returns the lineage graph around a table.

**Requires:** any member of the workspace, with the `metadata` tier on the table. Without it the table answers
**404**, as one that does not exist.

```bash
curl -s -H "Authorization: Bearer $DH_TOKEN" \
  "$DH/api/workspaces/analytics/catalogs/sales/schemas/analytics/tables/orders/lineage?direction=upstream&depth=1"
```

With the edge from [Importing lineage](#importing-lineage) in place (edge totals and timestamps omitted):

```json
{
  "root": "cat:ecdd66cf-26b8-45cd-ab42-c224a5d60d00/analytics/orders",
  "nodes": [
    {"key": "ext:shopify/public/orders", "kind": "external", "catalog": null, "schema_name": "public",
     "table": "orders", "system": "shopify", "distance": -1, "column_count": 1},
    {"key": "cat:ecdd66cf-26b8-45cd-ab42-c224a5d60d00/analytics/orders", "kind": "table", "catalog": "sales",
     "schema_name": "analytics", "table": "orders", "system": null, "distance": 0, "column_count": 1}
  ],
  "edges": [{
    "source_key": "ext:shopify/public/orders",
    "target_key": "cat:ecdd66cf-26b8-45cd-ab42-c224a5d60d00/analytics/orders",
    "providers": [{"name": "shop-sync", "observation_count": 1, "stale": false, "column_lineage": "derived"}],
    "stale": false,
    "columns": [],
    "column_lineage": "derived"
  }],
  "truncated": false,
  "hidden": false,
  "columns_truncated": false
}
```

It takes `direction` (`upstream`, `downstream` or `both`, the default), `depth` (1–5, default 2), a repeatable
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

**Errors:** only the [general codes](../errors.md#general-codes).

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

### `POST /api/workspaces/{workspace}/lineage/imports` {#importing-lineage}

Imports lineage edges from any producer; `POST …/lineage/imports/{provider}` takes a producer's own file instead.

**Requires:** `writer` in the workspace, plus the `writer` tier on each target table. A target you may not write
answers **404**, and nothing is imported. A producer's own file also needs `writer` on every table it builds, unless
`reconcile=none`, because an import removes the edges missing from the file.

This records that `amount` in `sales.analytics.orders` comes from `total` in an outside system's `orders` table:

```bash
curl -s -X POST "$DH/api/workspaces/analytics/lineage/imports" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{"provider": "shop-sync", "edges": [{
        "source": {"system": "shopify", "schema": "public", "table": "orders"},
        "target": {"catalog": "sales", "schema": "analytics", "table": "orders"},
        "columns": [{"source_column": "total", "target_column": "amount"}]}]}'
```

```json
{"created": 1, "updated": 0, "removed": 0, "skipped": []}
```

A `source` or `target` names a DuckHaven table by `catalog`, or something outside DuckHaven by `system`.

An edge takes a `columns` list of `{source_column, target_column}` and an optional `column_lineage`. Left
out, it is `derived` when columns were sent and `unknown` otherwise. Send `derived` with an empty list to state that
you checked and nothing flows; any other value is a **422**.

The provider name `execution` is reserved for lineage DuckHaven derives from SQL it ran: importing under it is a
**422**, and it cannot be removed. Imports are idempotent. Edges whose ends cannot be resolved are returned in
`skipped`, with a **200**, instead of failing the batch.

**Errors:** `unprocessable_content` for the reserved `execution` provider, a `column_lineage` other than `derived` with
an empty `columns`, or a file the provider cannot read. See [Errors](../errors.md).

## Catalog storage migrations

Move a catalog to another [storage backend](../../data/storage-backends.md). See
[Migrate a catalog's storage](../../data/migrate-catalog-storage.md).

**Requires:** the catalog's creator, or the `catalogs:admin` permission; starting one also needs `storage:manage`.

| Method and path | Purpose |
|---|---|
| `POST /api/catalogs/{catalog_id}/migrations` | Start one. Body: `{"target_storage_backend_id": "⟨uuid⟩"}`. **202** with the migration, `pending` |
| `GET /api/catalogs/{catalog_id}/migrations` | The catalog's migrations, newest first |
| `GET /api/catalogs/{catalog_id}/migrations/{migration_id}` | Status and progress: phase, table counts, bytes, per-table state |
| `GET /api/catalogs/{catalog_id}/migrations/{migration_id}/logs` | The log. `?after=⟨seq⟩` returns only newer events, for polling |
| `POST /api/catalogs/{catalog_id}/migrations/{migration_id}/cancel` | Cancel, before cutover only |

While a migration runs, the catalog is read-only: writes in any workspace that attaches it answer **409**
`catalog_read_only`. Reads work.

**Errors:** starting one, `conflict` while another migration of the catalog runs, and `unprocessable_content` when
the target backend cannot take it; cancelling after cutover, `conflict`. See [Errors](../errors.md).

## Agents

### Per-agent access

Every endpoint under `/api/admin/agents/{agent_id}` checks your [tier](../../access/agent-access.md) on that agent,
`use`, `operate` or `admin`. The `agents:manage` permission gives `admin` on every agent.

| Tier | Endpoints |
|---|---|
| `use` | `GET …/{agent_id}`, `GET …/{agent_id}/monitoring`, and `GET …/{agent_id}/queries`, which also needs `queries:admin` |
| `operate` | `POST …/{agent_id}/restart`, `/terminate` and `/disconnect`, and `DELETE …/{agent_id}/credential` |
| `admin` | `DELETE …/{agent_id}`, and the access endpoints below |

`POST /api/admin/agents/elastic` and `GET /api/admin/agents/compute-options` need
the `agents:manage` permission, because they concern the fleet, not one agent. `POST …/elastic` takes an optional
`access_mode` (`open`, the default, or `restricted`), applied before the agent is provisioned.

`DELETE …/{agent_id}/credential` also destroys a running agent's container and leaves the agent `terminated`, so
the history of what it ran stays. `POST …/{agent_id}/restart` starts a fresh container with a new token.

An agent you hold no tier on is invisible: it is left out of `GET /api/agents`, `GET /api/admin/agents` and
`GET /api/admin/agents/metrics`, and its own routes answer **404**. A tier that is too low answers **403**
`agent_forbidden`. The `use` check also applies wherever you name an agent for work: a query or SQL session with
`agent_id`, a schedule's `agent_id`, or a saved query's `default_agent_id`.

Every agent object has `access_tier`, your tier on it, and `access_mode`, `open` or `restricted`.

**Requires:** the `admin` tier on the agent.

| Method and path | Purpose |
|---|---|
| `GET /api/admin/agents/{agent_id}/access` | The access mode, the grants, and the people and workspaces you could grant to |
| `PATCH /api/admin/agents/{agent_id}/access-mode` | Body `{"access_mode": "open"}` or `"restricted"`. Returns the full access payload |
| `PUT /api/admin/agents/{agent_id}/grants` | Add or change a grant. Body: a `user_id` or a `workspace_id`, and a `tier`. **201** on create, **200** on change. **422** for neither or both principals, or `admin` for a workspace |
| `DELETE /api/admin/agents/{agent_id}/grants/{grant_id}` | Revoke a grant. **204** |

### `POST /api/workspaces/{workspace}/compute/start` {#starting-compute}

Starts compute for a workspace and returns at once, before the agent has connected. The web app's **Start compute**
dialog calls it.

**Requires:** membership of the workspace. With `agent_id`, also the `use` tier on that agent.

The body is optional. Without `agent_id`, the server picks what a query in the workspace would run on: the
workspace's default compute when one is set, otherwise an automatic compute agent for the workspace, started only
if none is running or starting. With `agent_id`, it starts that agent when it is stopped or failed. An agent that
is already running or starting is returned as it is.

```bash
curl -s -X POST "$DH/api/workspaces/analytics/compute/start" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{}'
```

The response is **202** with the agent object:

```json
{
  "id": "54549bb9-df90-40bf-9aa1-e48c254d6149",
  "name": "elastic-0fd06e7a",
  "status": "unavailable",
  "capabilities": null,
  "provider": "docker",
  "lifecycle": "provisioning",
  "requested_cpu": 2.0,
  "requested_memory_gb": 4.0,
  "access_tier": "use",
  "access_mode": "open",
  "automatic": true
}
```

The object is shortened here; it has the same fields as in `GET /api/agents`. `automatic` is `true` for an agent
that automatic compute started. Poll `GET /api/agents` until the agent's `status` is `healthy` and `capabilities`
is not `null`: only then does it take work. For the workspace's default compute, `GET /api/workspaces/{workspace}`
gives the same answer as `default_agent.ready`.

**Errors:**

| Status | Code | When |
|---|---|---|
| 403 | `forbidden` | You are not a member of the workspace |
| 404 | `not_found` | `agent_id` names an agent you hold no tier on |
| 409 | `not_startable` | The agent is shutting down. Retry shortly |
| 409 | `runtime_retired` | The agent's runtime is retired |
| 502 | `provision_failed` | The compute backend could not start the agent |
| 503 | `default_compute_unavailable` | The workspace's default compute is shutting down, runs a retired runtime, or failed to start. `details.reason` says which |

See [Errors](../errors.md).

### Agent monitoring

The two endpoints behind an agent's [Monitoring tab](../../compute/agent-monitoring.md).

**Requires:** the `use` tier on the agent; the list of runs also needs `queries:admin`.

| Method and path | Purpose |
|---|---|
| `GET /api/admin/agents/{agent_id}/monitoring` | Every series for one time range on a shared bucket grid: `buckets`, lifecycle `spans` and a `summary`. Takes `window` (`1h`, `3h`, `8h`, `12h`, `24h`, `3d`, `7d`; default `8h`, up to the present) **or** `start` and `end` (at least 5 minutes, clamped to the present and to retention). **422** for both, an unknown window, only one of `start` and `end`, or too short a range |
| `GET /api/admin/agents/{agent_id}/queries` | The runs that were running or waiting between `start` and `end` (both required), as a page. `sort` by `started_at`, `duration`, `wait`, `peak_memory`, `cpu_time`, `spill` or `bytes_read`, with `dir`; runs without a value sort last. Optional `status`, `cursor` and `limit` (at most 200). It needs `queries:admin` because it lists other workspaces' SQL |

## Related

- [REST API](../rest-api.md): authentication, pagination and the conventions every endpoint follows.
- [Lineage](../../metadata/lineage.md): what the lineage graph records.
- [Agent access](../../access/agent-access.md): the tiers the agent endpoints check.
