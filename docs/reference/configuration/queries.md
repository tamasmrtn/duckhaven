---
type: reference
---

# Query configuration

Settings for SQL sessions, the result cache, the scheduler and how a dashboard's queries reach an agent.

The control plane reads these from the Compose stack's `.env`, and every one is optional. After changing one, apply it
with `docker compose up -d`. Agents read their own settings, in [Agent configuration](../agent-configuration.md).

## Scheduler

Gates and tunes the background scheduler that runs saved queries on their cron
[schedules](../../querying/schedule-queries.md). Cron expressions are stored per
schedule (set in the UI), not here. Like the maintenance scanner the loop is
leader-elected via a Postgres advisory lock, so only one replica dispatches a given
due schedule; leave it enabled everywhere (see
[High availability](../../deployment/high-availability.md)).

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `SCHEDULER_ENABLED` | `true` | `true`, `false` | Whether this replica participates in the (leader-elected) scheduler loop. Safe to leave `true` on every replica; set `false` only to exclude a replica entirely. |
| `SCHEDULER_TICK_S` | `60` | A number of seconds | How often (seconds) the loop wakes to dispatch due schedules. Also the finest effective cadence: a schedule cannot run more often than one tick. |

## SQL sessions

Gates and tunes the [SQL session layer](../../querying/sql-sessions.md) (persistent agent-held connections for external
warehouse-style clients). Disabled by default. Enable it only after deploying the hardened agent, because turning
sessions on also enables the broader per-statement policy. The idle/max-lifetime reaper is leader-elected via a Postgres
advisory lock, like the scheduler, so leave it enabled everywhere.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `SQL_SESSIONS_ENABLED` | `false` | `true`, `false` | Master switch for the session endpoints and the reaper. When `false`, the `/sql/sessions` routes return 404. |
| `SQL_SESSION_IDLE_TIMEOUT_S` | `900` | A number of seconds | Close a session after this many seconds without a statement. Reset on each statement. |
| `SQL_SESSION_MAX_LIFETIME_S` | `14400` | A number of seconds | Hard cap on a session's total lifetime, regardless of activity. Must exceed your longest single session's run. Storage credentials for the bundled object store last at most 12 hours, so a longer session loses its DuckLake data then. |
| `SQL_SESSION_REAPER_TICK_S` | `30` | A number of seconds | How often (seconds) the reaper wakes to close idle/expired sessions. |
| `SQL_SESSION_OPEN_TIMEOUT_S` | `30` | A number of seconds | How long the open endpoint waits for the agent to acknowledge the new session before returning a timeout. |
| `SQL_SESSION_WAIT_TIMEOUT_S` | `45` | A number of seconds | How long the open endpoint blocks when compute has to start first, cold start included. One number for every compute backend, so nothing a client sees depends on whether the deployment provisions Docker containers or Azure container groups. Tune it for your clients' patience, not for a provider. See [Cold start](../../querying/sql-sessions.md#cold-start). |
| `SQL_SESSION_MAX_WAIT_TIMEOUT_S` | `120` | A number of seconds | Ceiling on what a client may request via `wait_timeout_s` on the open call. |
| `SQL_SESSION_OPENING_DEADLINE_S` | `120` | A number of seconds | Fail a session still stuck `opening` after this many seconds (the agent never acknowledged it), and tell that agent to drop whatever it reserved. Must exceed `SQL_SESSION_OPEN_TIMEOUT_S`. Measured from when an agent was told to open the session, so a cold start doesn't eat the budget. |
| `SQL_SESSION_STAGING_PREFIX_SEGMENT` | `_staging` | Any string | Object-storage path segment for a session's scoped staging area (`<catalog root>/<segment>/<session_id>/`); the statement policy confines `COPY`/`read_*` to this prefix. |
| `SQL_SESSION_STAGING_URL_TTL_S` | `900` | A number of seconds | Lifetime (seconds) of the presigned `PUT`/`GET` staging URLs handed out by `POST /sql/sessions/{id}/staging-files`. Long enough to upload a load's files and run the `read_parquet` that consumes them. |
| `SQL_STATEMENT_ACK_DEADLINE_S` | `15` | A number of seconds | Fail a session statement that stays `queued` past this many seconds: its dispatch frame never reached the agent. Only applied to agents that advertise ack support; see [SQL sessions](../sql-sessions-api.md#delivery-deadlines). |
| `SQL_STATEMENT_TIMEOUT_GRACE_S` | `30` | A number of seconds | Extra seconds beyond a statement's own `timeout_s` before the reaper fails a `running` statement whose agent reply never arrived. |
| `SQL_STATEMENT_DEFAULT_TIMEOUT_S` | `600` | A number of seconds | Fallback timeout budget used by the reaper for statement rows with no recorded `timeout_s` (written before that column existed). |
| `SQL_STATEMENT_WAIT_TIMEOUT_S` | `10` | A number of seconds | How long the statement endpoint holds its response waiting for the statement to finish, so a client is told when it happens rather than on its next poll. Much shorter than `SQL_SESSION_WAIT_TIMEOUT_S` because it waits on a statement, not a container start, and it sits inside the 60s idle default of nginx and most load balancers. `0` disables the wait. Set it above your typical statement duration or not at all: when most statements outlive the budget, the call is held for the whole budget and the client then polls anyway (measured: 48-way concurrency ran 27% slower at a 1s budget than at `0`). See [Waiting for a statement](../sql-sessions-api.md#waiting-for-a-statement). |
| `SQL_STATEMENT_FIRST_PAGE_LIMIT` | `200` | An integer | Result rows returned on the statement response itself, sparing a client the second call to `GET /queries/{id}/rows`, which is otherwise unavoidable, since the column names arrive with the rows. `0` disables it deployment-wide; a request may ask for its own number or opt out. Bounded because a statement response is not a bulk transport: a larger result pages from the first page as usual. See [Getting the rows with the answer](../sql-sessions-api.md#first-page-of-rows). |
| `SQL_STATEMENT_INLINE_ARROW_MAX_BYTES` | `262144` | Whole bytes | Largest result, in bytes, a statement response carries whole as Arrow when the client asks for `inline_format: "arrow"`, measured both as the result file and as the Arrow stream. A larger result is read from `GET /queries/{id}/result`. Raising it saves that call for bigger results but sends them base64-encoded, a third larger; `duckhaven_statement_inline_results_total{outcome}` shows how often results fit. See [Getting the rows with the answer](../sql-sessions-api.md#first-page-of-rows). |
| `SQL_STATEMENT_MAX_WAIT_TIMEOUT_S` | `60` | A number of seconds | Ceiling on what a client may request via `wait_timeout_s`, on the statement call and on `GET /queries/{id}`. Bounds how long a caller can make the API hold a request open. |

## Result cache

Tunes the [result cache](../../querying/result-cache.md), which answers a repeated read from an earlier run's result
while nothing it reads has changed. Its expiry loop is leader-elected via a Postgres advisory lock, like the scheduler,
so every replica runs it safely.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `RESULT_CACHE_ENABLED` | `true` | `true`, `false` | Master switch. `false` turns the cache off for every workspace, whatever each one's own setting; existing entries are left to expire. |
| `RESULT_CACHE_LOOKUP_TIMEOUT_S` | `1.0` | A number of seconds | Budget for deciding whether a query is a hit, mostly by asking the catalogs for table versions. Past it the query runs as if there were no cache (`cache_status` `bypass`). Also bounds the same check when a result is admitted. |
| `RESULT_CACHE_INLINE_MAX_BYTES` | `1048576` (1 MiB) | Whole bytes | Results up to this size are copied into the control plane's database, so a hit needs no running agent. Larger ones stay on the agent that ran the query. |
| `RESULT_CACHE_INLINE_WORKSPACE_MAX_BYTES` | `268435456` (256 MiB) | Whole bytes | Ceiling on one workspace's copied results. Past it the entries least worth keeping are evicted first. |
| `RESULT_CACHE_INLINE_TOTAL_MAX_BYTES` | `2147483648` (2 GiB) | Whole bytes | The same ceiling across all workspaces. |
| `RESULT_CACHE_TTL_HOURS` | `24` | A number of hours | An entry not hit for this long expires; every hit restarts the clock. |
| `RESULT_CACHE_MAX_AGE_HOURS` | `168` (7 days) | A number of hours | No entry outlives this, however often it is hit. |
| `RESULT_CACHE_MIN_LEASE_S` | `600` | A number of seconds | An entry younger than this is never evicted for space: it has had no chance to be hit. |
| `RESULT_CACHE_ASSUMED_TIMEZONE` | `UTC` | An IANA time zone name | The time zone assumed for a run whose agent is not chosen yet (the elastic pool with nothing running). A wrong guess only costs a miss: entries record the zone they were computed in. |
| `RESULT_CACHE_SWEEP_INTERVAL_S` | `300` | A number of seconds | How often (seconds) the expiry loop removes expired entries and releases their agent files. |

## Dashboards

How a [dashboard](../../querying/dashboards.md) view's queries go to an agent.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `DASHBOARD_MAX_INFLIGHT` | `4` | An integer | How many of one view's queries run at once on an agent that does not run [batches](../../querying/query-execution.md#batches-of-reads). On one that does, a view's queries go in as few batches as `DASHBOARD_BATCH_MAX_QUERIES` allows, and this many of those batches run at once. |
| `DASHBOARD_BATCH_MAX_QUERIES` | `20` | An integer | The most queries in one batch. The agent protocol carries at most 20, so a higher value is treated as 20. |

## Related

- [SQL sessions](../../querying/sql-sessions.md): what the session settings govern.
- [Result cache](../../querying/result-cache.md): when a cached result answers a query.
- [Schedule queries](../../querying/schedule-queries.md): runs the scheduler starts.
