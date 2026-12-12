---
type: concept
---

# Agents

An agent is a process running DuckDB on its own host that connects out to the control plane and runs the queries it is
sent.

!!! info "Availability"
    Every deployment; the stack ships one agent. Adding an agent, or creating compute, needs `agents:manage`.

Agents are DuckHaven's unit of compute and the only component that executes user SQL. Each one dials home over a
WebSocket, and the control plane reads query results back from the agent's result server on port 8001, so that port
must be reachable from the control plane.

## Transparent compute

Users pick **which agent runs each query** from the worksheet's engine picker. Work that names no agent, such as the
assistant, MCP and SQL sessions, runs on the workspace's
[default compute](elastic-compute.md#a-workspaces-default-compute) when its owner set one. There is no distributed
query planner and no cost-based routing — compute is explicit and transparent. Add an agent host when you need more
capacity; see [Scaling compute](scaling.md).

## Cattle that dial home

An agent needs only a control-plane URL and a one-time [bootstrap token](add-agent.md). It registers
itself, advertises its capabilities, and holds one outbound WebSocket open. The control plane keeps no static
inventory of agent addresses and never dials an agent's control channel.

Agents can be run by an operator (static) or provisioned automatically and torn down when idle — see
[Elastic compute](elastic-compute.md).

## Capabilities and backend compatibility

On connect (and on every heartbeat) an agent advertises its capabilities: DuckDB version, loaded extensions, memory
ceiling, cores, and host. DuckHaven matches agents to a workspace's [storage backend](../data/storage-backends.md) by
required extension (for example, `azure` for ADLS), and incompatible agents are shown disabled before a query is sent.
An agent's **Overview** tab (Compute → *an agent*) lists what it reported, with an ⓘ beside each item that explains it.

An agent also reports its **[runtime](runtimes.md)**: the DuckDB line and extension set its image was built as.
Work goes only to agents on a runtime DuckHaven trusts. When nobody names an agent, the server prefers the default
runtime and never picks a beta one. Nothing is routed on an agent's report until it has made one on the current
connection, so an agent that comes back re-imaged is judged by what it runs after the change.

## Extensions

Each agent image is built for one [runtime](runtimes.md), with its DuckDB extensions installed in the image. The agent
has no internet access, so it can use only those. The `2.0` and `1.5` runtimes both include:

| Extension | Needed for |
|---|---|
| `httpfs` | S3 and the bundled object store |
| `azure` | ADLS Gen2 |
| `iceberg` | Iceberg tables and the Polaris catalog (brings in `avro`) |
| `ducklake` | DuckLake catalogs |
| `postgres` | A DuckLake catalog's metadata database (reported as `postgres_scanner`) |

An agent missing an extension a workspace's catalogs need is shown as **Can't serve this workspace** in the agent
picker, and is never sent that work.

## Who can use an agent

By default any signed-in user can run work on any agent — agents are shared infrastructure, and the workspace and
catalog layers already decide what data a query may touch.

That default is per agent, not per deployment. Set an agent to **restricted** (Compute → *an agent* → Access)
and using it requires an explicit grant, which you give to a person or to a whole workspace. The grant also carries a
level: `use` runs work on it, `operate` adds restarting, terminating, disconnecting and revoking it, `admin` adds
deleting it and managing its access. A restricted agent is invisible to anyone without a grant — it never
appears in the engine picker.

When you provision [elastic compute](elastic-compute.md), the **New compute** dialog asks who can use it before it is
created — choose *Only people I grant access* for an agent meant to be reserved, rather than restricting it after the
fact.

This is what makes a shared elastic fleet workable: an expensive agent, or one sitting close to sensitive data, can be
reserved for the team that owns it while the rest of the fleet stays open. Deployment-wide `agents:manage` holders keep
full access to everything regardless. See [Per-agent access](../access/agent-access.md).

## Live utilization and history

Every 2 seconds an agent reports its CPU and memory use, how many queries it is executing and queueing, and how many
SQL sessions it holds idle. The Compute list shows those figures live for every connected agent. Each agent also has its
own **Monitoring** page (Compute → *an agent*) covering up to a week: where its time went (busy, idle, starting, not
running), the queries it finished by outcome, how many were running and waiting, and CPU and memory with their peaks —
each chart leading to the queries behind it. See [Agent monitoring](agent-monitoring.md).

The Compute page opens on the **active** agents — running, or on their way up or down — with **Stopped** (terminated,
failed, or an offline operator-run host) and **All** one click away, and a search by name or host. A fleet that has
run for a while accumulates stopped agents; they stay listed, not deleted, but out of the way. Last ping reads in
seconds, minutes, hours or days.

In a worksheet the agent picker groups agents the same way — see
[Pick an agent](../querying/run-queries.md#pick-an-agent-and-a-catalog).

**Compute** sits in the main navigation rather than under Admin, because watching an agent is not an administrative
act: anyone granted `use` on an agent is entitled to its status and monitoring page, and needs no global permission to
see them. The list shows only the agents you can see, and the fleet-level actions inside it — **New compute** and
**Generate bootstrap** — remain gated on `agents:manage`.

## Related

- [Add an agent](add-agent.md) — register a new agent.
- [Runtimes](runtimes.md) — which DuckDB and extensions an agent runs.
- [Agent configuration](../reference/agent-configuration.md) — every agent setting.
- [Troubleshoot compute](troubleshooting.md) — agents that will not connect or run work.
- [Query execution](../querying/query-execution.md) — how an agent admits and runs a query.
