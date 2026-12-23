---
type: how-to
---

# Install DuckHaven

Install DuckHaven on one Linux host with Docker Compose, create the first admin, and keep the install private.

DuckHaven runs as one `docker compose` stack: Postgres, Apache Polaris, the bundled
object store, the DuckHaven API (which serves both the REST API and the web UI on
port 8000), a socket proxy the API starts DuckDB agents through, and the tracing services. No `git clone` is
required.

## Before you begin

- **You need:** a Linux host with Docker Engine 24+ and Docker Compose v2, and at least 8 GB of RAM.
- **Recommended:** Tailscale or another private network for ingress.

## Install

```bash
curl -fsSL https://github.com/tamasmrtn/duckhaven/archive/refs/heads/main.tar.gz \
  | tar xz --strip-components=2 duckhaven-main/deploy
docker compose up -d
```

On first boot the stack generates `SECRET_KEY` and a one-shot first-admin
setup token, and applies Alembic migrations automatically. No `.env` editing
required.

!!! warning "Set `POSTGRES_PASSWORD` before exposing anything"
    Postgres falls back to the default password `duckhaven` when
    `POSTGRES_PASSWORD` is unset: a published default, not a generated one.
    Set it in the environment before the first boot on any deployment that is
    not a private box you trust.

    The bundled object store's login, `OBJECT_STORE_SECRET_KEY`, has the same published
    default. Its ports are open on the host's loopback only; set your own value before
    you change that with
    [`OBJECT_STORE_BIND`](../reference/configuration/core.md).

## Create the first admin

Read the setup token on the host:

--8<-- "setup-token.md"

Open `http://<host>:8000` in a browser. The SPA detects an empty database and
routes you to the setup screen. Paste the token, pick admin credentials, and
submit. The token is consumed (deleted) after the admin is created and is not
regenerated on subsequent boots.

The UI is self-contained: the browser loads everything it needs, the SQL editor
included, from DuckHaven itself, so users' browsers need no internet access.

To start over, wipe the stack:

```bash
docker compose down -v
```

(This wipes Postgres, secrets, and the setup token.)

## Compute

The stack runs no agent until there is work. The first query starts an agent container on this host, so the first one
after a fresh install, or after the agents have gone idle, waits a few seconds longer, plus the agent image pull the
first time. Idle agents are removed. Starting containers means the API can reach the Docker daemon, through a proxy
that allows only the calls it needs; read what that does and does not protect in
[Elastic compute on a single Docker host](../compute/elastic-docker.md).

## Agent network egress

Agents are attached to an **isolated Docker network with no route off the host**. They can reach the API,
Polaris, the object store, Postgres and the trace collector, and nothing else. The socket proxy is on a separate
network that only the API joins, so no agent can reach it. Because agents run a broad SQL surface governed
by a statement policy rather than a hard allowlist, this is the layer that contains a statement trying to read from or
write to an arbitrary address. See [Sandboxing](../querying/sql-sessions.md#sandboxing).

### When you must opt out

An agent needs real outbound access when any of these are true:

- a catalog's storage backend is external (`s3`, `adls_gen2`)
- Polaris runs off-host
- the OTLP collector runs off-host

Apply the shipped override, from the directory that holds `docker-compose.yml`. Docker does not change an existing
network in place, so the network has to be removed and created again. `docker compose down` leaves running agents
behind, and they keep the network in use, so remove them before starting the stack again:

```sh
docker compose down
docker ps -aq --filter label=duckhaven-managed=true | xargs -r docker rm -fv
docker compose -f docker-compose.yml -f docker-compose.egress-opt-out.yml up -d
```

Queries still running on those agents fail. The override gives the agents' network a route off the host, and
DuckHaven starts new agents on it as queries need them. Pass the same two `-f` files to every later `docker compose`
command; going back to the isolated network takes the same three steps without the override.

!!! warning "Opting out removes a security layer"
    With the agents' network open, the API statement policy is the only thing left between a session statement and
    arbitrary egress. Prefer restricting egress to the hosts you need, with a host firewall, over removing the
    restriction entirely.

## If it goes wrong

- **"error while removing network: network duckhaven_internal has active endpoints".** An agent was still running
  when you changed the network. Remove the agents as shown under [When you must opt out](#when-you-must-opt-out), and
  run `docker compose up -d` again.
- **The setup screen rejects the token.** See
  [Troubleshoot sign-in and access](../access/troubleshooting.md#invalid-or-missing-setup-token).
- **A container keeps restarting.** Read its log with `docker compose logs ⟨service⟩`, and see
  [Troubleshoot the deployment](../operations/troubleshooting.md).
- **The browser cannot reach port 8000.** Check the host's firewall, and that you use the host's address on your
  private network.

## Related

- [Update](updating.md): pull a new release.
- [Reverse proxy + TLS](reverse-proxy-tls.md): front the stack with Caddy.
- [Backup and restore](backup-restore.md): protecting Postgres.
