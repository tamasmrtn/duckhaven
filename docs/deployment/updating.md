---
type: how-to
---

# Update DuckHaven

Pull new images and restart the stack; database migrations run on their own when the API starts.

## Before you begin

- **You need:** shell access to the control-plane host.
- **Back up first:** take a [backup](backup-restore.md) of the databases and the secret key.
- **Updating from v0.11 or earlier:** follow
  [the one-time steps](#one-time-updating-a-stack-that-ran-its-own-agent) instead of the commands below.
- **Check the API version:** if the update changes `api_version`, upgrade API clients first; see
  [below](#upgrade-api-clients-first).
- **Allow time for migrations:** a migration that builds an index on History's `queries` table holds up the API's
  start until the index is built, about 10 seconds per 500,000 queries on 4 CPUs.

## Default: track `:latest`

```bash
docker compose pull
docker compose up -d
```

By default the compose file pulls `ghcr.io/tamasmrtn/duckhaven-api:latest`,
which is rebuilt on every push to `main`. Agent images follow on their own; see [Agents](#agents).

## Pin a release

For predictable upgrades, pin to a release tag. Add to `.env`:

```sh
DUCKHAVEN_IMAGE_TAG=1.2.3
```

Then:

```bash
docker compose pull
docker compose up -d
```

Tags published per release: `:X.Y.Z`, `:X.Y`, `:X` (without the Git tag's `v`). Agent images are
also published per [runtime](../compute/runtimes.md), as `:X.Y.Z-duckdb<runtime>`, and agents run the image of their
runtime at the control plane's tag.

## Update the compose files

A release can change `docker-compose.yml` and the files beside it, and a new image tag does not update them. Before
you move to a release, take its files. In the stack's directory:

```bash
curl -fsSL https://github.com/tamasmrtn/duckhaven/archive/refs/tags/v0.12.0.tar.gz \
  | tar xz --strip-components=2 duckhaven-0.12.0/deploy
```

This overwrites the shipped files and keeps `.env`, so re-apply any edit you made to a shipped file. If you track
`:latest`, use `refs/heads/main.tar.gz` and `duckhaven-main/deploy`. Then pull and start as above.

## Upgrade API clients first

Before an update that changes the API's `api_version`, upgrade the tools that call it: scripts, dbt, dlt and BI
connectors. Moving to `api_version` 3 (v0.9.0 and later, and `:latest`) needs
`duckhaven-sql-connector` 0.8.0 or later, which `dbt-duckhaven` and `dlt-duckhaven` use, and `dh` 0.4.0 or later. What
each version changes is in [API versions](../reference/api-versions.md).

Moving to `api_version` 4 (v0.11.0 and later, and `:latest`) changes one status code: `POST /api/workspaces` returns
**403** for an account with the `user` role. A script that creates workspaces needs an `admin` account. Clients that
never call that route need no upgrade.

Moving to `api_version` 5 (v0.12.0 and later, and `:latest`) removes `POST /api/admin/agents/bootstrap`, which `dh admin
agent bootstrap` called, and the `enabled` field of `GET /api/admin/agents/compute-options`. A query that finds no
compute is refused with **503** `no_compute_available`. Scripts that minted bootstrap tokens create compute instead; see
[Creating compute manually](../compute/elastic-compute.md#creating-compute-manually).

## List the hosts agents advertise

This applies only if you set `RESULT_ADVERTISE_HOST` on agents, through `ELASTIC_AGENT_ENV`. Add each of those hosts to
`AGENT_RESULT_HOST_ALLOWLIST` on the API before updating, or the API ignores them and reads results from the address the
compute backend reports. See [Compute settings](../reference/configuration/compute.md#elastic-compute).

## Move to DuckDB 2.0

From v0.12.0 (and `:latest`), agents run DuckDB 2.0 unless told otherwise. DuckDB 1.5 stays
[supported](../compute/runtimes.md), so you can move when it suits you, or [stay on 1.5](#stay-on-duckdb-15).

1. **Find the SQL that changes.** Before updating, run
   [`duckdb2-sql-check.py`](../reference/operator-scripts.md#duckdb2-sql-checkpy) from a checkout of the new release.
   It lists the saved queries, worksheets, dashboards, semantic models, views and macros that may fail or return
   something else. What changes is listed in [SQL on DuckDB 2.0](../compute/runtimes.md#sql-on-duckdb-20). SQL that
   dbt, dlt or BI tools send is not stored, so check it there.
2. **Check the agents' size.** A 2.0 agent holds
   [fewer open connections](../compute/runtimes.md#concurrent-sessions-on-duckdb-20) than a 1.5 one (9 against 89 on 6
   cores), and needs [more memory](../compute/runtimes.md#performance-on-duckdb-20) for wide joins.
3. **Update** as above, control plane first.
4. **Move what does not move by itself**, if you want it on 2.0:

| What | After the update |
|---|---|
| Pool agents, and new compute | Run 2.0. Pool agents on 1.5 serve until they idle out |
| Compute created on 1.5 | Stays on 1.5, and starts and runs the work that names it. To move it, create compute on 2.0 and point the work there |
| Work that names no agent | Prefers a 2.0 agent. Runs on 1.5 if only that is connected |
| `AGENT_IMAGE` pinned to a 1.5 build | The elastic agents it starts are refused work as `runtime_unsupported`. Clear it, or set `DEFAULT_RUNTIME=1.5` |

Whatever the agents run, the API parses SQL with DuckDB 2.0. On the
[query path](../reference/sql-support.md) it accepts only `PRAGMA version`, `table_info`, `database_list` and
`show_tables`, as a SQL session does. For the others, select from the function of that name, such as
`SELECT * FROM pragma_storage_info('orders')`. DuckLake catalogs keep their format, and new ones are
created in `1.0`, which both lines open.

### Stay on DuckDB 1.5

Set these in `.env` before updating, then `docker compose up -d`:

```sh
DEFAULT_RUNTIME=1.5
```

Pool agents and work that names no agent stay on 1.5. On Azure, set `default_runtime = "1.5"` and keep `"1.5"` in
`agent_runtimes`. You can still create 2.0 compute to try it, and later remove the setting to move.

To go back after moving, set the same variable. Data written on either line reads on the other, except
[Iceberg views](../compute/runtimes.md#mixing-runtimes-on-the-same-data).

## One-time: updating past the Chainguard base image migration

The `api` and `agent` images moved from a Debian-based base to Chainguard's distroless base, which runs as a fixed
non-root user (UID/GID `65532`) instead of the dynamically-allocated `duckhaven` user the old images used. The existing
`api_data` volume still has files owned by the old UID; the new image can read them but can't write new files into
directories it doesn't own.

If you're updating an **existing** deployment (not a fresh install), run this once before starting the new
containers, using the currently-running (pre-migration) image, which still has a shell:

```bash
docker compose stop api
docker run --rm --user root -v <project>_api_data:/data <old-api-image> chown -R 65532:65532 /data
docker compose pull
docker compose up -d
```

(Any image still holding a shell works for the `chown` step; the old `api` image is the simplest choice since it's
already pulled.) Fresh installs are unaffected: the new images pre-create these directories owned by `65532` already.

## One-time: replace the Polaris secret

Agents sign in to Polaris with [a login per workspace](../data/catalogs.md#agents-and-polaris). Agents of v0.11 and
earlier received the control plane's own login, which reaches every catalog. If your deployment ran any, replace that
secret after updating, in case one kept it:

1. **Update the control plane**, then stop any agents that are still running from before. They start again on demand,
   without the old login.
2. **Choose a new secret** and reset the principal to it. From the directory with your `.env`, with the current secret
   in `OLD` (`s3cr3t` if you never set one):

    ```bash
    OLD=s3cr3t
    NEW=$(openssl rand -hex 24)
    docker compose exec -T -e OLD="$OLD" -e NEW="$NEW" polaris bash -s <<'EOF'
    api=http://localhost:8181/api
    token=$(curl -sf "$api/catalog/v1/oauth/tokens" -d grant_type=client_credentials -d client_id=root \
      -d client_secret="$OLD" -d scope=PRINCIPAL_ROLE:ALL | sed 's/.*"access_token":"\([^"]*\)".*/\1/')
    curl -sf -o /dev/null -w '%{http_code}\n' -X POST "$api/management/v1/principals/root/reset" \
      -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
      -d "{\"clientId\":\"root\",\"clientSecret\":\"$NEW\"}"
    EOF
    echo "POLARIS_CLIENT_SECRET=$NEW"
    ```

    It prints `200` and the line to save. Use `reset`, not `rotate`: Polaris keeps accepting the old secret after a
    rotation.

3. **Put that line in `.env`**, replacing any earlier `POLARIS_CLIENT_SECRET`, and run `docker compose up -d`.

To check, open an Iceberg catalog in the browser: its schemas are listed. Until step 3, the API cannot sign in to
Polaris once its current token expires, so do the steps together.

## One-time: updating a stack that ran its own agent

Compose stacks of v0.11 and earlier ran an always-on `agent` service. The control plane starts every agent itself, so
on the first start after the update a migration deletes the records of agents it did not start, along with unused
bootstrap tokens. Their query history stays, without an agent. A workspace whose default compute was one of them falls
back to starting compute on demand; the API log gives the count. Agents you ran on other hosts cannot connect.

v0.12.0 also moves the bundled Postgres from 18 to 19. The update needs the new compose files and a dump and restore
of the databases. Changing only `DUCKHAVEN_IMAGE_TAG` leaves a stack that looks healthy and runs no query.

1. **Dump the databases** from the running stack with step 1 of
   [the Postgres upgrade](backup-restore.md#base-stack), and
   [back up the secret key](backup-restore.md#back-up-the-secret-key).
2. **Leave the elastic overlay**, if `COMPOSE_FILE` in `.env` or a `-f` flag you pass names
   `docker-compose.elastic.yml`. Remove it there, and remove its agent containers:

    ```bash
    docker ps -aq --filter label=duckhaven-managed=true | xargs -r docker rm -fv
    ```

3. **Get the new files** as in [Update the compose files](#update-the-compose-files). In `.env`, set
   `DUCKHAVEN_IMAGE_TAG=0.12.0` if you pin releases, and delete `AGENT_BOOTSTRAP_TOKEN`, `AGENT_MEM_LIMIT` and
   `ELASTIC_COMPUTE_ENABLED`; nothing reads them.
4. **Remove the old containers and volumes.** Skip the last line on a stack that ran the elastic overlay, which has no
   agent volumes:

    ```bash
    docker compose pull
    docker compose down --remove-orphans
    docker volume rm ⟨project⟩_postgres_data
    docker volume rm ⟨project⟩_agent_results ⟨project⟩_agent_state
    ```

5. **Restore the databases** into Postgres 19, then start the stack:

    ```bash
    docker compose up -d --wait postgres
    gunzip -c duckhaven-preupgrade.sql.gz | docker compose exec -T postgres psql -U duckhaven duckhaven
    gunzip -c polaris-preupgrade.sql.gz | docker compose exec -T postgres psql -U duckhaven polaris
    gunzip -c ducklake-preupgrade.sql.gz | docker compose exec -T postgres psql -U duckhaven ducklake
    gunzip -c duckhaven_system-preupgrade.sql.gz | docker compose exec -T postgres psql -U duckhaven duckhaven_system
    docker compose up -d
    ```

    `role "dl_⟨catalog⟩" does not exist` and `role "dh_system_reader" does not exist` are expected while loading.

6. **Recreate the DuckLake logins**, if you have DuckLake catalogs, with an admin's token in `DH_TOKEN`. Until then,
   queries on them fail with `password authentication failed`:

    ```bash
    curl -s -X POST "http://localhost:8000/api/admin/catalogs/ducklake/reconcile-roles" \
      -H "Authorization: Bearer $DH_TOKEN"
    ```

    ```json
    {"catalogs": 1, "reconciled": 1}
    ```

The agents' network has the fixed name `duckhaven_internal`, so every service has to be created again on it; a plain
`docker compose up -d` without the `down` leaves some of them unreachable by name from the agents. Statements running
on the old agent fail with "agent disconnected", and its SQL sessions close, so clients open new ones. Stop any agent
you run on another host.

On the [HA stack](high-availability.md), Postgres stays on the same version, so nothing is dumped or restored and no
Postgres volume is removed. Back up, take steps 2 to 4 without the `⟨project⟩_postgres_data` line, then run
`docker compose -f deploy/docker-compose.ha.yml up -d`. Pass the same `-f` to each `docker compose` command.

## Roll back

If a release breaks you, set `DUCKHAVEN_IMAGE_TAG` in `.env` to the previous
known-good tag and `docker compose up -d`.

An older API cannot start on a database that a newer release has migrated, and v0.12.0 runs migrations. To go back
across a migration, take that release's [compose files](#update-the-compose-files) and
[restore the backup](backup-restore.md#restore) you took before the update into an empty Postgres volume.

## Agents

Agents follow the control plane on their own. A provisioned or restarted agent runs its
runtime's image at the control plane's version, so after an upgrade each agent picks up the new
build the next time it starts. Agents that are already running keep their old build until the idle
reaper stops them, or you terminate them. On the Docker backend a `:latest-duckdb…` tag is only pulled when the
host doesn't have it, so if you ride `:latest`, pull those images yourself:

```bash
docker pull ghcr.io/tamasmrtn/duckhaven-agent:latest-duckdb2.0
```

## Changing the default runtime

The default runtime (`DEFAULT_RUNTIME` in `.env`) is what auto-provisioned compute runs. To move it, for example
from a runtime that is being deprecated:

1. Set `DEFAULT_RUNTIME` to the new runtime and `docker compose up -d`. The API starts provisioning pool compute on
   it.
2. Existing agents keep their runtime. Pool agents on the old one idle out; recreate compute
   you created by hand if it should move.
3. Check [DuckLake catalog formats](../compute/runtimes.md#mixing-runtimes-on-the-same-data) first:
   an agent is refused a catalog in a format its runtime can't open.

## Check that it worked

`curl -s http://localhost:8000/api/version` reports the new `version`, the API is healthy in `docker compose ps`, and
your agents show `healthy` under **Compute**.

## If it goes wrong

- **The API keeps restarting after the update.** Read `docker compose logs api`; a failed migration says so there.
  [Roll back](#roll-back) to the previous tag and restore the backup you took.
- **Queries stay `queued` after the update, and the `agent` container logs `Invalid token`.** The image tag moved but
  the compose files did not; follow
  [updating a stack that ran its own agent](#one-time-updating-a-stack-that-ran-its-own-agent).
- **Postgres keeps restarting.** The image moved to a new Postgres major version; see
  [Upgrade Postgres to a new major version](backup-restore.md#upgrade-postgres-to-a-new-major-version).
- **Agents are refused work after the update.** They run a runtime the control plane does not know, or an image that
  is too old; see [Troubleshoot compute](../compute/troubleshooting.md).
- **Queries on a DuckLake catalog on ADLS Gen 2 fail with "The storage credential for catalog '⟨slug⟩' has no
  scope."** The agent is newer than the control plane. Upgrade the control plane to the agent's version.
- **Every `docker compose` command fails with `compose file "docker-compose.elastic.yml" ... is invalid: stat ...:
  no such file or directory`.** `COMPOSE_FILE` in `.env` still names the elastic overlay; remove it, as in
  [updating a stack that ran its own agent](#one-time-updating-a-stack-that-ran-its-own-agent).
- **After that update, queries on Iceberg or DuckLake catalogs fail with "Could not resolve hostname" for `polaris`,
  `objectstore` or `postgres`.** The services were not created again on the renamed network. Run
  `docker compose down --remove-orphans` and then `docker compose up -d`.
- **The API cannot write to its data volume after moving to the distroless images.** The volume still belongs to
  the old user; see the one-time step [above](#one-time-updating-past-the-chainguard-base-image-migration).

## Related

- [API versions](../reference/api-versions.md): what each `api_version` changed.
- [Backup and restore](backup-restore.md)
- [Release notes](../release-notes/index.md)
