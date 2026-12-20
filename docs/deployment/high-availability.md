---
type: concept
---

# High availability

The highly-available topology runs Postgres as a Patroni cluster and several API replicas, so the control plane
survives losing a database node or an API container.

By default DuckHaven runs a **single-node control plane** (one Postgres, one
Polaris, one API container), which is simple to operate and fine for most
installs. The trade-off is a single failure domain: if that Postgres or API
container goes down, everyone is down until it comes back.

This page describes the **opt-in highly-available topology**: HA Postgres plus
multiple API replicas behind a load balancer, so the control plane survives the
loss of a database node or an API container. It runs entirely on Docker Compose
(no Kubernetes). Compute [agents](../compute/agents.md) already scale
horizontally and are unaffected.

!!! info "Availability"
    Opt-in, on Docker Compose. HA lives in a separate file, `deploy/docker-compose.ha.yml`; the single-node
    `deploy/docker-compose.yml` is unchanged. Nothing here is required for a normal install.

## What becomes highly available

| Tier | Single-node | HA topology |
|---|---|---|
| Postgres | one container | Patroni cluster (streaming replication + automatic failover) behind HAProxy, **or** a managed database |
| API | one uvicorn process | N replicas behind Caddy, health-checked on `/api/readyz` |
| Agents | already horizontal | unchanged |
| Polaris | one container | one container (stateless on Postgres; replicate the same way if needed) |

## How it works

The API keeps little state of its own: user sessions and agent credentials live
in Postgres, and query results are fetched directly from the executing agent over
HTTP. Running more than one replica needs two things coordinated:

**Agent dispatch.** An agent's WebSocket is pinned to whichever replica it dialed,
but a query can be created on any replica. Each replica records, on the agent's
row, that it owns that socket (`owner_url`). When a replica needs to send a frame
to an agent it doesn't hold locally, it forwards the frame over the private
`/internal` API to the owning replica, which puts it on the socket. Result frames
already flow back through Postgres, so only this outbound hop is added. No Redis
or other broker is involved.

**Background work.** The maintenance scanner and database migrations would
otherwise run on every replica at once. Both are serialized with Postgres
advisory locks: the scanner elects one leader per tick, and `alembic upgrade head`
takes a lock so concurrent replicas migrate one-at-a-time (the rest find the
database already at head). This is why you can leave
`MAINTENANCE_SCANNER_ENABLED=true` on every replica.

**Draining.** On shutdown a replica stops accepting connections, lets in-flight requests finish, and closes its
agent sockets so those agents reconnect to a live replica immediately. The load balancer retries a request that
cannot reach the stopped replica on another one (see [API replicas behind Caddy](#api-replicas-behind-caddy)).
A query those agents were running or holding fails, because an agent answers a
query only on the connection it arrived on. Run it again.

## Configure it

Set a few values in `deploy/.env` (see [Configuration](../reference/configuration/core.md#high-availability)):

```bash
# A fixed app secret shared by every replica (so cookies/tokens verify anywhere):
SECRET_KEY=<long-random-string>
# Shared secret for the private cross-replica dispatch API:
INTERNAL_API_SECRET=<another-long-random-string>
# Postgres cluster passwords:
DUCKHAVEN_DB_PASSWORD=<app-db-password>
POSTGRES_SUPERUSER_PASSWORD=<superuser-password>
POSTGRES_REPLICATION_PASSWORD=<replication-password>
```

`DUCKHAVEN_DB_PASSWORD` becomes the `duckhaven` database role's password when the cluster first initializes, so set it
before the first `up`. To change it later, see [Change the app database password](#change-the-app-database-password).

Then bring up the HA stack:

```bash
docker compose -f deploy/docker-compose.ha.yml --env-file deploy/.env up -d
```

This starts: `etcd` + `patroni-1/2` + `pg-haproxy` (HA Postgres), `polaris` +
`objectstore`, `api-1` + `api-2`, `caddy` (load balancer on `:8000`), and the `docker-socket-proxy` the replicas
start agents through. The API is reachable on `http://localhost:8000`.

### First-admin onboarding under HA

The one-time setup token that gates first-admin creation (`POST /api/setup/admin`)
is written to **each replica's own data volume** and checked against the local
file. Because Caddy round-robins, the browser setup flow can land on the replica
whose token you didn't read. The reliable path is to create the admin against one
replica directly, bypassing the load balancer:

```bash
docker compose -f deploy/docker-compose.ha.yml exec -T api-1 python - <<'PY'
import httpx
token = open("/var/duckhaven/setup_token").read().strip()
r = httpx.post("http://localhost:8000/api/setup/admin",
    json={"email": "admin@example.com", "password": "<password>", "name": "Admin"},
    headers={"X-Setup-Token": token}, timeout=30)
print(r.status_code, r.text[:200])
PY
```

The user database is shared, so once created the admin can sign in through Caddy
on any replica.

### API replicas behind Caddy

Caddy is the single entrypoint and load balancer. It round-robins across the API
replicas and actively health-checks `/api/readyz`, so a replica that has lost a dependency or stopped answering is
pulled out of rotation:

```caddyfile
:80 {
    @internal path /internal/*
    respond @internal 404            # never expose the private dispatch API

    reverse_proxy api-1:8000 api-2:8000 {
        lb_policy round_robin
        lb_try_duration 5s           # retry a request that cannot reach a replica
        lb_try_interval 250ms
        fail_duration 10s            # skip a replica right after a failed attempt
        health_uri /api/readyz
        health_interval 5s
        health_timeout 2s
    }
}
```

Stopping or restarting one replica, for example during a rolling upgrade, does not fail client requests. A request
that cannot connect to the stopped replica is retried on the other one, and Caddy stops sending requests to the
stopped replica after the first failed attempt. A request the replica had already received is never repeated, so
a request that was running on a replica when it was killed fails. If every replica is down, a request waits
5 seconds and then fails with `503`.

No session affinity is needed: browser sessions are validated against Postgres on
every request, and agent dispatch is routed by ownership rather than stickiness.
WebSocket upgrades (agents dial `/agents/connect`) are proxied transparently. Each
replica gets a unique `REPLICA_ID` and `REPLICA_INTERNAL_URL` so peers can reach
it; the `/internal` endpoints are refused at the load balancer and only used
replica-to-replica on the private network.

Every replica runs with `TRUSTED_PROXY_INGRESS=true`, which the HA compose file sets, so client addresses come from
the load balancer's `X-Forwarded-For` header. Caddy sets it automatically; on nginx, add
`proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`. Keep the load balancer the replicas' only ingress:
with the setting on, a client that reaches a replica directly can name any address in the header. An agent's
result-server address never comes from the header: the control plane takes it from the compute backend.

To add a third replica, copy the `api-2` service to `api-3` (its own
`REPLICA_ID`/`REPLICA_INTERNAL_URL` and data volume) and add `api-3:8000` to the
Caddy upstream list.

### Replicas that cannot be configured individually

Some platforms give every replica of an app the same configuration and no
individually addressable hostname; Azure Container Apps is one. A static
`REPLICA_INTERNAL_URL` is then actively wrong: every replica records the *same*
`owner_url` on the agents it holds, each one sees its own URL as the recorded owner,
and rather than forwarding it concludes the socket is gone. Queries that land on a
replica not holding the agent's socket fail, and they fail silently.

Set either value to `auto` there and the replica works it out at startup:

```bash
REPLICA_ID=auto             # the platform's replica name, else the hostname
REPLICA_INTERNAL_URL=auto   # http://<this container's address>:8000
```

The resolved URL is the container's own address, which is what peers need. An
ingress hostname would load-balance the forward back to an arbitrary replica and
reintroduce the same bug. `INTERNAL_API_SECRET` is still required; without it peer
forwarding stays off and an agent held elsewhere is treated as unreachable.

### HA Postgres with Patroni + HAProxy

[Patroni](https://patroni.readthedocs.io/) runs Postgres with streaming
replication and automatic failover, using `etcd` to elect the primary. HAProxy
sits in front and exposes one read-write endpoint (`pg-haproxy:5432`) by
health-checking each node's Patroni REST API, where only the current leader answers
`GET /primary` with `200`:

```
listen postgres_write
    bind *:5432
    option httpchk OPTIONS /primary
    http-check expect status 200
    default-server inter 3s fall 3 rise 2 on-marked-down shutdown-sessions
    server patroni-1 patroni-1:5432 check port 8008
    server patroni-2 patroni-2:5432 check port 8008
```

Because the API connects to `pg-haproxy`, its `database_url` never changes when
the primary moves. The API's connection pool uses `pool_pre_ping`, so a pooled
connection to a demoted primary is discarded and re-opened against the new
primary on the next checkout, so failover is transparent to application code.

The Patroni nodes accept connections from other hosts only over TLS. A client that sets `sslmode=disable` is rejected.

#### Change the app database password

Editing `DUCKHAVEN_DB_PASSWORD` in `deploy/.env` after the cluster has started does not change the role. Set the new
password on the primary first, then update `.env` and restart what connects with it:

```bash
docker compose -f deploy/docker-compose.ha.yml exec patroni-1 \
  sh -c 'PGPASSWORD=$PGPASSWORD_SUPERUSER psql -h pg-haproxy -U postgres -c "\password duckhaven"'
# Edit DUCKHAVEN_DB_PASSWORD in deploy/.env to the same value, then:
docker compose -f deploy/docker-compose.ha.yml --env-file deploy/.env up -d
```

`psql` prompts twice for the new password. Until the restart, `polaris` and both API replicas keep their open
connections and fail on the next new one.

!!! warning "Quorum in production"
    The bundled HA file uses a single `etcd` and two Patroni nodes to stay light
    enough to run on one host for evaluation. A real deployment should use **3
    etcd** and **3 Postgres** nodes across separate hosts/AZs so a single node
    loss still leaves a quorum, and should spread services with an overlay
    network or per-host compose files.

### Or: a managed database

If you run on a cloud, the simplest HA Postgres is a managed one. Point
`database_url` (via `POSTGRES_HOST`) at the managed endpoint and drop the
`etcd`/`patroni`/`pg-haproxy` services entirely:

| Cloud | Managed Postgres | API replicas + LB |
|---|---|---|
| AWS | RDS / Aurora **Multi-AZ** | ECS/EC2 replicas behind an **ALB** (WebSocket-aware) |
| Azure | Database for PostgreSQL **Flexible Server**, zone-redundant | Container Apps / VMSS behind **Application Gateway** |
| GCP | Cloud SQL **HA** | Cloud Run / MIG behind **Cloud Load Balancing** |

Allow the `pg_trgm` extension on the managed server; on Azure, add `PG_TRGM` to the `azure.extensions` server
parameter. History search uses it for its index. Without it the upgrade still succeeds and search still works, but it
reads every run, and the API log says so once: `Could not index History search with pg_trgm`.

The application changes are identical in all cases; only the database and load
balancer are provider-managed. Use a managed L7 load balancer with WebSocket
support in place of Caddy, and give each replica a service-discoverable
`REPLICA_INTERNAL_URL` on the private network.

## Verify failover

See the [HA failover runbook](../operations/ha-failover.md) for the drills:
killing the Postgres primary, killing an API replica mid-query, and confirming
the scanner and migrations don't double-run across replicas.

## Agent sandboxing

Agents the HA stack starts carry the same containment as on the single-node
stack: a read-only root filesystem, dropped capabilities,
`no-new-privileges`, a process cap, and attachment to the isolated
`duckhaven_internal` network only, so they reach the API replicas, Caddy, Polaris, the object store, the Postgres
load balancer and the collector, and nothing else. The socket proxy shares a separate network with the replicas alone.
Agents dial the API through Caddy, so their connections spread across the replicas.
Opting out (for external cloud storage) works the same way as on the single-node stack; see
[Install](install.md#agent-network-egress) and
[Sandboxing](../querying/sql-sessions.md#sandboxing).

## Limitations

- **In-flight queries on a hard replica kill.** If a replica is killed
  (not drained) while it holds the socket for a running query, that query's final
  status frame can be lost; the result Parquet still exists on the agent and the
  query is reaped by its timeout. New queries are routed to a live replica
  immediately. A graceful stop (SIGTERM) drains cleanly.
- **Live agent metrics** are a best-effort view aggregated across replicas; a
  replica that is momentarily unreachable is omitted from the metrics
  panel until it responds.
- **No DuckLake.** The HA stack creates no `ducklake` database and sets no
  `DUCKLAKE_DATABASE_URL`, so DuckLake catalogs cannot be created on it. Set
  `DUCKLAKE_ENABLED=false` so the catalog dialog does not offer them.
- **No system catalog.** The HA stack creates no `duckhaven_system` database either, so the API logs
  `System catalog unavailable` once and keeps retrying. Set `SYSTEM_CATALOG_ENABLED=false`; the audit log and
  History do not depend on it. See [Enable the system catalog database](system-catalog.md).
- **Polaris** is run single-instance here. It is stateless on Postgres and can be
  replicated behind the load balancer the same way, but that is outside this
  guide's scope.

## Related

- [HA failover runbook](../operations/ha-failover.md): drills that prove the topology survives a failure.
- [Configuration](../reference/configuration/core.md#high-availability): every setting the replicas read.
- [Docker Compose](install.md): the single-node install this topology replaces.
- [Backup & restore](backup-restore.md): protecting the Postgres cluster.
