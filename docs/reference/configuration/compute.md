---
type: reference
---

# Compute configuration

Settings for the agent image each runtime runs, and for elastic compute on a Docker host or in Azure Container
Instances.

The control plane reads these from the Compose stack's `.env`, and every one is optional. After changing one, apply it
with `docker compose up -d`. Agents read their own settings, in [Agent configuration](../agent-configuration.md).

## Agent images and runtimes

Which agent image runs where. Every [runtime](../../compute/runtimes.md) is its own image,
`<AGENT_IMAGE_REPOSITORY>:<AGENT_IMAGE_TAG>-duckdb<runtime>`. The API uses it to start elastic compute and to fill in
the *Add an agent* snippet, and the bundled compose agent runs the default runtime's image.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `DEFAULT_RUNTIME` | `2.0` | `1.5`, `2.0` | The runtime auto-provisioned compute runs, the one the create-compute dialog preselects, and the one the server prefers when it picks an agent itself. The API refuses to start if this names an unknown, beta or retired runtime. In the compose stack it also picks the bundled agent's image, so the two change together. |
| `AGENT_IMAGE_REPOSITORY` | `ghcr.io/tamasmrtn/duckhaven-agent` | An image repository | Where agent images are pulled from. Point it at a private registry (for example your ACR) that holds every runtime you offer. |
| `AGENT_IMAGE_TAG` | the API's own version | An image tag | The release tag agent images are resolved at, so agents match the API that starts them. A development build (`0.0.0-dev`) uses `latest`. The compose stack sets it to `DUCKHAVEN_IMAGE_TAG`. |
| `AGENT_IMAGE` | – | An image reference | **Deprecated.** A full image reference that replaces the *default* runtime's image only, which was how a local or benchmark build was run before runtimes existed. Other runtimes always resolve from the two settings above. Empty means unset. |

## Elastic compute

Lets the control plane provision [agents](../../compute/agents.md) on demand instead of requiring them to be run by an
operator; see [Elastic compute](../../compute/elastic-compute.md) for the concept and
[Elastic compute on Azure](../../compute/elastic-azure.md) for the cloud setup. Off by default and purely
additive: static agents behave the same whether or not this is enabled. The scale-in reaper is leader-elected via a
Postgres advisory lock, like the scheduler, so leave it enabled on every replica.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `ELASTIC_COMPUTE_ENABLED` | `false` | `true`, `false` | Master switch. When `false`, the admin *New compute* action and elastic-pool query dispatch return 422 and no reaper runs. |
| `ELASTIC_PROVIDER` | `null` | `null`, `docker`, `azure_aci` | Compute backend: `null` is a no-op used in tests, `docker` starts agents as containers on the API's own Docker host (see [Elastic compute on a single Docker host](../../compute/elastic-docker.md)), `azure_aci` provisions Azure Container Instances. |
| `ELASTIC_CONTROL_PLANE_URL` | – | A URL | The `wss://…/agents/connect` URL a provisioned agent dials home to. Required: unlike the interactive add-agent flow there is no HTTP request to derive it from. |
| `ELASTIC_AGENT_POLARIS_BASE_URL` | `POLARIS_BASE_URL` | A URL | Catalog endpoint every agent attaches against, static or provisioned, when it differs from the control plane's own (a remote agent usually cannot use an in-cluster address). The control plane sends it to each agent with every query, so it has to be reachable from every agent's host: an agent on the bundled stack's internal network cannot use a public address. |
| `ELASTIC_IDLE_TIMEOUT_S` | `900` | A number of seconds | Terminate an agent after this long with no work dispatched, and only when it has no in-flight queries or open SQL sessions. |
| `ELASTIC_MAX_LIFETIME_S` | `14400` | A number of seconds | Hard lifetime backstop, applied once the agent's work drains. |
| `ELASTIC_PROVISIONING_DEADLINE_S` | `300` | A number of seconds | Fail an agent that never dials home within this window and clean up its instance. |
| `ELASTIC_REAPER_TICK_S` | `30` | A number of seconds | How often the scale-in and leak-reconciliation loop runs. |
| `ELASTIC_MAX_AGENTS_PER_POOL` | `1` | An integer | Cap on concurrent elastic agents per storage shape. A cost guardrail. |
| `COMPUTE_QUEUE_MAX_PER_WORKSPACE` | `100` | An integer ≥ 0 | Most queries one workspace may have waiting for compute to start. Past it a new query is refused with `compute_queue_full` (429). `0` is unlimited. Scheduled runs are exempt. |
| `COMPUTE_QUEUE_MAX_TOTAL` | `500` | An integer ≥ 0 | The same cap across the whole deployment, answered with 503. `0` is unlimited. Counted without a lock, so replicas can overshoot slightly. |
| `COMPUTE_QUEUE_WAIT_TIMEOUT_S` | unset | A number of seconds > 0 | How long a waiting query may wait before it is failed with "No compute became available for this run." Unset, it is `ELASTIC_PROVISIONING_DEADLINE_S`. Below that, a query can fail while its agent is still starting. |
| `COMPUTE_BIND_BATCH_SIZE` | `50` | An integer ≥ 1 | How many waiting queries are read per pass when an agent registers. They are dispatched oldest first whatever the size. |
| `ELASTIC_DEFAULT_CPU` | `2` | A number of vCPUs | vCPU per agent when nothing names a size: pool-triggered provisioning, and restarting an agent whose row predates per-agent sizing. Provider-independent; the admin UI picks explicitly per agent. |
| `ELASTIC_DEFAULT_MEMORY_GB` | `4` | A number of gigabytes | Memory (GiB) per agent, same. Becomes a real limit the agent reads from its own cgroup to advertise capacity. Fractional values are exact. |
| `ELASTIC_AGENT_ENV` | `{}` | A JSON object | JSON object of extra environment for every provisioned agent. A static agent's environment is written by whoever runs it; a provisioned one gets only what the backend sets, so this is how you carry over something you tuned, such as `{"SANDBOX_DISABLED_FILESYSTEMS": "HTTPFileSystem"}`. Applied last, so it can override the backend's own variables. Agent tracing is forwarded automatically from `OTEL_EXPORTER_OTLP_ENDPOINT` and needs no entry here. |

### Azure Container Instances backend

Used when `ELASTIC_PROVIDER=azure_aci`. Credentials come from the ambient identity
(`DefaultAzureCredential`): a managed identity in Azure, or `AZURE_*` variables elsewhere.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `ELASTIC_AZURE_SUBSCRIPTION_ID` | – | An Azure subscription ID | Subscription agent container groups are created in. Required. |
| `ELASTIC_AZURE_RESOURCE_GROUP` | – | A resource group name | Resource group they are created in. Required, and it must be dedicated: the reaper terminates every `duckhaven-managed` container group there that has no live agent row. |
| `ELASTIC_AZURE_SUBNET_ID` | – | An Azure resource ID | Resource id of a subnet delegated to `Microsoft.ContainerInstance/containerGroups`. Required. Agents are injected into it with private addresses and no public DNS name, so the subnet needs its own outbound route and the control plane must be able to route to it. |
| `ELASTIC_AZURE_LOCATION` | `eastus` | An Azure region name | Region the container groups are created in. |
| `ELASTIC_AZURE_PRICE_VCPU_HOUR` | `0.0486` | A number | Per-vCPU hourly rate, used only to show a size's cost in the admin UI. Despite the name it applies to **whichever provider is configured**; zero it on a Docker host, where the marginal hourly cost is nil. |
| `ELASTIC_AZURE_PRICE_MEMORY_GB_HOUR` | `0.0054` | A number | Per-GiB hourly rate, same. |
| `ELASTIC_AZURE_PRICE_CURRENCY` | `USD` | A currency code | The currency the two rates above are quoted in. Azure publishes retail prices per billing currency, so set this to whichever one you copied the figures from. It sits with the rates because it describes them: a provider that prices nothing reports no currency, and the UI then shows no cost at all. |
| `ELASTIC_REGISTRY_SERVER` | – | A registry host name | Registry host for a private agent image. Leave unset for a public image. |
| `ELASTIC_REGISTRY_IDENTITY_ID` | – | An Azure resource ID | Resource id of a user-assigned managed identity holding `AcrPull` on that registry. It is attached to each container group, which then pulls its image as itself, so no registry password exists. Container Instances supports user-assigned identities only for image pull, never system-assigned. |

### Docker host

Used when `ELASTIC_PROVIDER=docker`, which provisions agents as containers on the single host
already running the stack. Enable it with `deploy/docker-compose.elastic.yml` and read
[Elastic compute on a single Docker host](../../compute/elastic-docker.md) first. Giving the
control plane a path to the Docker daemon is the most privileged grant in the stack, and the socket
proxy narrows it without making container creation unprivileged.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `ELASTIC_DOCKER_HOST` | `tcp://docker-socket-proxy:2375` | A Docker daemon address | Where the daemon is reached. Point it at a `docker-socket-proxy` rather than a mounted socket, so the API container never holds the socket itself. |
| `ELASTIC_DOCKER_NETWORK` | `duckhaven_internal` | A Docker network name | User-defined network agents are attached to. The bundled one is `internal: true`, which is what keeps an agent's result server reachable from the control plane and from nowhere off the host. |
| `ELASTIC_DOCKER_RESERVE_CPU` | `1` | A number of vCPUs | vCPU held back from agent sizing for the rest of the stack. The API, Postgres, Polaris and the object store share the machine every agent is provisioned onto, so the maximum the UI offers is the host's capacity **minus** this. |
| `ELASTIC_DOCKER_RESERVE_MEMORY_GB` | `2` | A number of gigabytes | Memory (GiB) held back, same reasoning. |

Provisioned agents reproduce the static agent's sandbox (read-only root, `no-new-privileges`, all
capabilities dropped, a pids cap), so a provisioned agent is contained as tightly as one you start
by hand.

## Related

- [Runtimes](../../compute/runtimes.md): what each runtime's image holds.
- [Elastic compute](../../compute/elastic-compute.md): how agents start and stop on demand.
- [Agent configuration](../agent-configuration.md): the settings an agent reads itself.
