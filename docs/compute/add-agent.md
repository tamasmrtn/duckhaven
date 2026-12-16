---
type: how-to
---

# Add an agent

Run a static agent on another host: mint a bootstrap token, start the agent with Docker Compose, and watch it register.

The agent dials out to the control plane over a WebSocket, and the control plane reads each query's result back from
the agent's result server on port 8001. So the agent's host needs a route to the control plane, and the control plane
a route to port 8001 on the agent's host. For agents that DuckHaven starts and stops itself, see
[Elastic compute](elastic-compute.md).

## Before you begin

- **You need:** the `agents:manage` permission, which the `admin` role holds.
- **The host:** Linux with Docker Engine 24 or later, about 8 GB of memory for DuckDB, and a network path to the
  control plane, to Polaris and to the object store, such as Tailscale or a direct route. Port 8001 must be reachable
  from the control plane, and from nothing else.
- **Polaris and the object store:** the control plane sends each agent the Polaris address and credentials with every
  query, so the agent needs no Polaris settings. The address is `ELASTIC_AGENT_POLARIS_BASE_URL`, or
  `POLARIS_BASE_URL` when that is unset, and Polaris hands out the object store's address from `S3_ENDPOINT`. Set both
  to addresses the agent's host can reach; see [Compute settings](../reference/configuration/compute.md).

## 1. Mint a bootstrap token

A bootstrap token works once and expires after **24 hours**. The control-plane address in it comes from your request,
so a deployment behind TLS gets `wss://`.

=== "Web app"

    1. Open **Compute** and click **Generate bootstrap**.
    2. If the control plane offers more than one [runtime](runtimes.md), choose one; the default is preselected.
    3. Copy the `docker-compose.yml` snippet it shows.

=== "dh CLI"

    `dh` mints a token for the default runtime and prints it once, after a reminder on standard error that it cannot
    be listed again:

    ```bash
    dh admin agent bootstrap --format json
    ```

    ```json
    {
      "data": {
        "token": "dh_boot_…",
        "expires_at": "2026-12-13T15:24:23.720826Z",
        "control_plane_url": "ws://localhost:8000/agents/connect",
        "agent_image": "ghcr.io/tamasmrtn/duckhaven-agent:main-c9909ad5-duckdb2.0",
        "runtime_id": "2.0"
      },
      "cursor": null,
      "has_more": false
    }
    ```

    Put the values into the snippet in step 2.

=== "REST API"

    `runtime_id` picks a runtime from `dh agent runtimes`; leave the body out for the default:

    ```bash
    curl -s -X POST "$DH/api/admin/agents/bootstrap" \
      -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
      -d '{"runtime_id": "1.5"}'
    ```

    **201** with the token:

    ```json
    {"token": "dh_boot_…", "expires_at": "2026-12-13T15:27:58.063451Z",
     "control_plane_url": "ws://localhost:8000/agents/connect",
     "agent_image": "ghcr.io/tamasmrtn/duckhaven-agent:main-c9909ad5-duckdb1.5", "runtime_id": "1.5"}
    ```

The image is the runtime's, at the control plane's own version: `-duckdb2.0` is the DuckDB 2.0 runtime. An agent on a
runtime the control plane does not know is refused work, so upgrade the control plane before introducing a new runtime.

## 2. Start it on the host

Save the snippet as `docker-compose.yml` on the new host. It looks like this, and needs no edits:

```yaml
services:
  duckhaven-agent:
    image: ghcr.io/tamasmrtn/duckhaven-agent:0.11.0-duckdb2.0  # the agent_image step 1 printed
    restart: unless-stopped
    environment:
      CONTROL_PLANE_URL: wss://duckhaven.example.com/agents/connect
      BOOTSTRAP_TOKEN: dh_boot_…
      RESULTS_HTTP_HOST: 0.0.0.0
      SESSION_TOKEN_PATH: /var/duckhaven-agent/state/session-token
    ports:
      - "8001:8001"
    volumes:
      - agent_results:/var/duckhaven-agent/results
      - agent_state:/var/duckhaven-agent/state

volumes:
  agent_results:
  agent_state:
```

Then start it:

```bash
docker compose up -d
```

The agent connects, exchanges the bootstrap token for a long-lived credential it keeps in its `agent_state` volume, and
registers. Restarts reuse that credential; the bootstrap token is not needed again. If the control plane reaches the
agent at an address other than the one the agent connects from, such as across NAT, set `RESULT_ADVERTISE_HOST`. Other
settings go in the same `environment:` block; see [Agent configuration](../reference/agent-configuration.md).

## Check that it worked

Within about ten seconds the agent appears in **Compute** as `healthy`, named after its host unless you set
`AGENT_NAME`, and its **Overview** tab lists its runtime, DuckDB version and extensions. It then appears in the
worksheet's agent picker for anyone who may use it. From the command line:

```bash
dh admin agent list --format csv | cut -d, -f1-3
```

```text
id,name,status
65b5a591-c997-4b00-9bd2-1e23e7b2bf15,bd5fd8986152,healthy
```

(Other agents omitted.)

Run a query on it by name or id:

```bash
dh sql --agent 65b5a591-c997-4b00-9bd2-1e23e7b2bf15 \
  -q "SELECT customer, sum(amount) AS revenue FROM sales.analytics.orders GROUP BY 1 ORDER BY 2 DESC;"
```

```text
customer  revenue
initech   310.00
acme      162.25
globex    75.50
```

## Run more than one agent on a host

Give each agent its own compose project, result port and volumes, and its own bootstrap token, since each token works
once:

```bash
docker compose -p agent-b up -d
```

Each agent sizes itself from its container's memory limit, so give each container the memory you want its queries to
use, plus room for the operating system.

## Run an agent without Docker

From a checkout of the repository:

```bash
cd agent
uv sync
export CONTROL_PLANE_URL=wss://duckhaven.example.com/agents/connect
export BOOTSTRAP_TOKEN=dh_boot_…
uv run python -m agent.main
```

It runs the DuckDB version in `uv.lock`, the default runtime's line. The extensions in
[Agents](agents.md#extensions) must be installed in `~/.duckdb`, for example with `make build-agent` or an `INSTALL`
for each.

## Remove an agent

1. Revoke its credential: open **Compute**, click the agent, and click **Revoke credential**, or run
   `dh admin agent revoke-credential ⟨agent id⟩`, which prints `Revoked the credential for agent ⟨agent id⟩.` The
   agent is disconnected at once and shows as `unavailable`.
2. Stop its container and delete its volumes: `docker compose down -v`.
3. Delete the registration from the agent's page, or with `dh admin agent delete ⟨agent id⟩`.

## If it goes wrong

The agent's own log says why it cannot connect:

```bash
docker compose logs duckhaven-agent
```

### "Disconnected (received 1008 (policy violation) Invalid token …)"

The bootstrap token was used, expired, or the agent's credential was revoked. Mint a new token and start the agent
with an empty `agent_state` volume. An agent that registered once keeps working without the token.

### "Could not get token from `http://localhost:8181/api/catalog/v1/oauth/tokens` …"

The agent cannot reach the Polaris address the control plane sends with each query, so its queries on Iceberg
catalogs fail. A query that reads no table still succeeds, so a `SELECT 1` hides the problem. From the agent's host,
`curl` the address in `ELASTIC_AGENT_POLARIS_BASE_URL` (or `POLARIS_BASE_URL` when that is unset); if it does not
answer, set `ELASTIC_AGENT_POLARIS_BASE_URL` on the control plane to an address the host can reach. A control plane
that sends no address leaves the agent on its own `POLARIS_BASE_URL`, `POLARIS_CLIENT_ID` and `POLARIS_CLIENT_SECRET`;
set those on the agent for it.

### Queries finish but their results fail to load

The control plane cannot reach port 8001 on the agent. Open it to the control plane, and set `RESULT_ADVERTISE_HOST`
if the agent is reached at another address. See
[Troubleshoot compute](troubleshooting.md#results-of-a-finished-query-fail-to-load).

### The agent never appears

From the host, `curl -I https://duckhaven.example.com` must answer, and nothing between them may block the WebSocket
at `/agents/connect`. Other cases are in [Troubleshoot compute](troubleshooting.md).

## Related

- [Agents](agents.md): what an agent reports and who may use it.
- [Scaling compute](scaling.md): when to add agents.
- [Agent configuration](../reference/agent-configuration.md): every setting.
