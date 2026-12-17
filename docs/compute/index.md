---
type: overview
---

# Compute

Run queries on DuckDB agents that DuckHaven starts on demand and stops when idle, choose their DuckDB runtime, and size
them.

**Start here:** [Agents](agents.md) · [Elastic compute](elastic-compute.md)

## In this section

<!-- section-index:start -->
<!-- vale off -->
| Page | What it covers |
|---|---|
| [Agents](agents.md) | An agent is a container running DuckDB that DuckHaven starts on demand, which connects out to the control plane and runs the queries it is sent. |
| [Runtimes](runtimes.md) | A runtime is the DuckDB an agent runs, together with the extensions baked into its image. |
| [Elastic compute](elastic-compute.md) | Elastic compute starts agents when work arrives and none is running, and stops them after they sit idle, so nothing runs, or is billed, between queries. |
| [Elastic compute on a single Docker host](elastic-docker.md) | The bundled Docker Compose stack starts agent containers on the host running your stack when work arrives, and removes them when idle. |
| [Elastic compute on Azure](elastic-azure.md) | Run compute with the Azure Container Instances backend, so DuckHaven starts agents in your Azure subscription when work arrives and stops them when idle. |
| [Scaling compute](scaling.md) | Add agents for more capacity, give an agent more memory for heavier queries, or change how one agent shares its memory between queries. |
| [Agent monitoring](agent-monitoring.md) | An agent's Monitoring tab shows whether it was saturated, how its memory and CPU behaved, and which queries it ran, over up to a week. |
| [Troubleshoot compute](troubleshooting.md) | Find the message you see in an agent's log, on the Compute page, or in a query's error, then follow what to do. |
<!-- vale on -->
<!-- section-index:end -->
