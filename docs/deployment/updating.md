---
type: how-to
---

# Update DuckHaven

Pull new images and restart the stack; database migrations run on their own when the API starts.

## Before you begin

- **You need:** shell access to the control-plane host, and to each agent host you run.
- **Back up first:** take a [backup](backup-restore.md) of the databases and the secret key.
- **Check the API version:** if the update changes `api_version`, upgrade API clients first; see
  [below](#upgrade-api-clients-first).
- **Allow time for migrations:** a migration that builds an index on History's `queries` table holds up the API's
  start until the index is built, about 10 seconds per 500,000 queries on 4 CPUs.

## Default — track `:latest`

```bash
docker compose pull
docker compose up -d
```

By default the compose file pulls `ghcr.io/tamasmrtn/duckhaven-api:latest`,
which is rebuilt on every push to `main`. Same for the agent image on each
agent host.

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
also published per [runtime](../compute/runtimes.md), as `:X.Y.Z-duckdb<runtime>`, and the
bundled agent runs the default runtime's.

## Upgrade API clients first

Before an update that changes the API's `api_version`, upgrade the tools that call it: scripts, dbt, dlt and BI
connectors. Moving to `api_version` 3 (v0.9.0 and later, and `:latest`) needs
`duckhaven-sql-connector` 0.8.0 or later, which `dbt-duckhaven` and `dlt-duckhaven` use, and `dh` 0.4.0 or later. What
each version changes is in [API versions](../reference/api-versions.md).

Moving to `api_version` 4 (v0.11.0 and later, and `:latest`) changes one status code: `POST /api/workspaces` returns
**403** for an account with the `user` role. A script that creates workspaces needs an `admin` account. Clients that
never call that route need no upgrade.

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
| Bundled agent | Runs 2.0 |
| Elastic pool, and new compute | Run 2.0. Pool agents on 1.5 serve until they idle out |
| Static agent run from `:latest`, `:X.Y.Z`, `:X.Y` or `:X` | Runs 2.0 once you pull: an agent tag without a `-duckdb` suffix is the default runtime's |
| Static agent run from a `-duckdb1.5` tag | Stays on 1.5 |
| Elastic compute created on 1.5 | Stays on 1.5, and starts and runs the work that names it. To move it, create compute on 2.0 and point the work there |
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

The bundled agent, the elastic pool and work that names no agent stay on 1.5. Run static agents from the `-duckdb1.5`
tag, such as `:latest-duckdb1.5`. On Azure, set `default_runtime = "1.5"` and keep `"1.5"` in `agent_runtimes`. You can
still create 2.0 compute to try it, and later remove the setting to move.

To go back after moving, set the same variable. Data written on either line reads on the other, except
[Iceberg views](../compute/runtimes.md#mixing-runtimes-on-the-same-data).

## One-time: updating past the Chainguard base image migration

The `api` and `agent` images moved from a Debian-based base to Chainguard's distroless base, which runs as a fixed
non-root user (UID/GID `65532`) instead of the dynamically-allocated `duckhaven` user the old images used. Existing
volumes (`api_data`, `agent_results`) still have files owned by the old UID; the new image can read them but can't
write new files into directories it doesn't own, so the agent in particular will fail to write result files after the
upgrade until ownership is fixed.

If you're updating an **existing** deployment (not a fresh install), run this once per volume before starting the new
containers, using the currently-running (pre-migration) image, which still has a shell:

```bash
docker compose stop api agent
docker run --rm --user root -v <project>_api_data:/data <old-api-image> chown -R 65532:65532 /data
docker run --rm --user root -v <project>_agent_results:/data <old-api-image> chown -R 65532:65532 /data
docker compose pull
docker compose up -d
```

(Any image still holding a shell works for the `chown` step — the old `api` image is the simplest choice since it's
already pulled.) Fresh installs are unaffected — the new images pre-create these directories owned by `65532` already.

## Roll back

If a release breaks you, set `DUCKHAVEN_IMAGE_TAG` in `.env` to the previous
known-good tag and `docker compose up -d`.

## Agents

Update each agent host independently (the protocol is forward-compatible). Set the `image:` in the host's
`docker-compose.yml` to the new release, such as `ghcr.io/tamasmrtn/duckhaven-agent:0.11.0-duckdb2.0`, then, in that
directory:

```bash
docker compose pull
docker compose up -d
```

`up -d` recreates the agent on the new image; `docker restart` would keep the old one. Use the tag for the runtime the
host runs. Plain `:latest` keeps working as the default runtime's
image. **Upgrade the control plane first** whenever a release adds a runtime you want to use: an
agent reporting a runtime the control plane doesn't know is refused work until the control
plane is upgraded too. With DuckLake catalogs on ADLS Gen 2, upgrade the control plane before
the agents in every release: an agent refuses an ADLS storage credential that carries no prefix
scope, and a control plane older than the agent may send one.

Elastic compute follows the control plane on its own. A provisioned or restarted agent runs its
runtime's image at the control plane's version, so after an upgrade each agent picks up the new
build the next time it starts. Agents that are already running keep their old build until the idle
reaper stops them, or you do. On the Docker backend a `:latest-duckdb…` tag is only pulled when the
host doesn't have it, so if you ride `:latest`, `docker compose pull` those images yourself.

## Changing the default runtime

The default runtime (`DEFAULT_RUNTIME` in `.env`) is what the bundled agent and auto-provisioned
compute run. To move it, for example from a runtime that is being deprecated:

1. Set `DEFAULT_RUNTIME` to the new runtime and `docker compose up -d`. The bundled agent is
   recreated on the new image, and the API starts provisioning pool compute on it.
2. Existing elastic agents keep their runtime. Pool agents on the old one idle out; recreate compute
   you created by hand if it should move.
3. Check [DuckLake catalog formats](../compute/runtimes.md#mixing-runtimes-on-the-same-data) first:
   an agent is refused a catalog in a format its runtime can't open.

## Check that it worked

`curl -s http://localhost:8000/api/version` reports the new `version`, the API is healthy in `docker compose ps`, and
your agents show `healthy` under **Compute**.

## If it goes wrong

- **The API keeps restarting after the update.** Read `docker compose logs api`; a failed migration says so there.
  [Roll back](#roll-back) to the previous tag and restore the backup you took.
- **Postgres keeps restarting.** The image moved to a new Postgres major version; see
  [Upgrade Postgres to a new major version](backup-restore.md#upgrade-postgres-to-a-new-major-version).
- **Agents are refused work after the update.** They run a runtime the control plane does not know, or an image that
  is too old; see [Troubleshoot compute](../compute/troubleshooting.md).
- **Query results from agents behind a reverse proxy fail to load.** The API reads `X-Forwarded-For` only with
  `TRUSTED_PROXY_INGRESS=true`. Set it as in [What the agent sees](reverse-proxy-tls.md#what-the-agent-sees),
  restart the API, then restart those agents. The HA compose file sets it already.
- **Queries on a DuckLake catalog on ADLS Gen 2 fail with "The storage credential for catalog '⟨slug⟩' has no
  scope."** The agent is newer than the control plane. Upgrade the control plane to the agent's version.
- **The agent cannot write results after moving to the distroless images.** Its volumes still belong to the old
  user; see the one-time step [above](#one-time-updating-past-the-chainguard-base-image-migration).

## Related

- [API versions](../reference/api-versions.md) — what each `api_version` changed.
- [Backup and restore](backup-restore.md)
- [Release notes](../release-notes/index.md)
