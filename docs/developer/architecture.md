# Architecture for contributors

How DuckHaven's pieces fit together in the code, and the invariants a change must respect. The user-facing version of
the same system (what runs where and what it means for you) is
[How DuckHaven works](../getting-started/how-duckhaven-works.md); the repository layout and where to make a change are
in the [Codebase map](codebase-map.md).

## Data flow and runtime behavior

### Query lifecycle (the primary flow)

```mermaid
sequenceDiagram
    participant UI as React SPA
    participant API as duckhaven-api
    participant PG as Postgres
    participant Polaris as Apache Polaris
    participant AG as Agent (DuckDB)
    participant ST as Storage backend

    UI->>API: POST /api/workspaces/{workspace}/queries {sql, agent_id}
    API->>API: auth + membership check
    API->>API: sql_guard.assert_allowed (parse-only)
    API->>API: agent connected? backend compatible?
    API->>PG: insert query (status=queued)
    API->>AG: dispatch_query frame (sql, backend, workspace slug) [over agent WS]
    API->>PG: status=running
    API-->>UI: 202 {id, status}

    AG->>AG: SET memory_limit, CREATE iceberg SECRET (from the frame), ATTACH Polaris catalog
    AG->>Polaris: load table metadata + vended storage creds (cloud) on attach
    AG->>ST: COPY (sql) TO results/{id}.parquet
    AG->>API: query_done frame {row_count, duration_ms, result_path}
    API->>PG: update query (status=done, ...)

    UI->>API: GET /api/queries/{query_id} (poll)
    UI->>API: GET /api/queries/{query_id}/rows?limit&cursor
    API->>AG: GET /results/{id}.parquet (Bearer session token)
    AG-->>API: parquet bytes
    API->>API: decode_parquet_page (duckdb read_parquet, LIMIT/OFFSET)
    API-->>UI: RowsPageOut JSON {rows, columns, cursor, total}
```

Key properties:

- **Dispatch is a direct socket push**, not a queue. If the chosen agent is
  not connected, the request fails fast (`503`).
- **The reservation is sized before execution** (default `auto` profile). The
  agent runs `EXPLAIN` on the attached connection, estimates peak memory, and
  acquires a proportional reservation (queueing if the budget is full), then
  reuses that same connection to execute and read the profile.
- **The execution profile is captured after the run.** The agent normalizes
  DuckDB's JSON profile (query summary + operator tree) and returns it on the
  `query_done` frame; the API persists it on `Query.profile` and serves it from
  `GET /api/queries/{query_id}/profile` for the worksheet's Profile tab. Best-effort, so a
  profiling failure never fails the query.
- **Results are materialized where they are produced**: Parquet on the
  executing agent. The control plane fetches that Parquet and decodes the
  requested page to JSON (`RowsPageOut`) with `duckdb`; `total` comes from the
  persisted `Query.row_count`. Result lifetime is bounded by the agent's
  retention sweep, so a stale query is re-run from its saved SQL.
- **Cancellation** sends a `cancel_query` frame; the agent calls
  `conn.interrupt()` to stop the in-flight DuckDB query.
- **A timeout** is enforced agent-side by the supervisor, also via
  `conn.interrupt()`.

### Admission control design

[Query execution](../querying/query-execution.md#admission-control-and-concurrency) describes what admission does.
These are the reasons behind it:

- **The plan estimate is pessimistic, and measurement corrects it.** It assumes every blocking operator holds its full
  estimated row count at once. On TPC-H at scale factor 10 that was five to eleven times what queries used: one reserved
  9.8 GB to peak at 875 MB. The estimate picks the bucket and the bucket decides how many queries fit, so the overshoot
  costs everyone else concurrency. The next run of a shape is sized from its observed peak, a technique SQL Server
  calls *memory grant feedback*.
- **A spilled query remembers its grant, not its peak.** Its peak only shows the grant was too small. Remembering the
  grant, plus the margin, is the only way a remembered size grows.
- **Only the first statement on a connection is measured.** DuckDB reports peak memory as a high-water mark for the
  connection, not per statement.
- **Required memory is capped for concurrency, not safety.** Cardinality estimates are often out by an order of
  magnitude. One uncapped guess claiming most of the budget would make everything else queue behind a number that may
  be wrong.
- **Elastic memory exists because DuckDB's memory limit also sizes its Parquet cache.** A query sized to its operators
  alone has no room to cache, so every scan goes back to object storage and decompresses again. Lending idle memory
  costs other queries nothing because it is revocable: the lender loses some cache, and the newcomer does not queue.
- **Without a fair share, the first query to ask takes everything free.** Every session behind it would run on the
  idle minimum, which is worse for everyone than an even split.
- **A query too small to work waits instead of running.** Squeezed into the idle minimum it spills so hard that it
  slows its neighbours. Waiting is pointless when nothing else runs, since no memory will free up.
- **Waiters give their memory back and are served in arrival order.** A query that slept holding a partial
  allocation would hold exactly the memory that it and the queries behind it wait for, and a group of them can hold all
  of it while all of them wait. Serving one at a time gives the front of the queue everything free, not every waiter a
  useless slice.
- **Threads are not divided.** The container's CPU quota already limits CPU, and the OS shares it. Giving a query fewer
  threads than the agent has cores only slows that query and frees nothing for anyone else.

### Agent connection lifecycle

```mermaid
sequenceDiagram
    participant AG as Agent
    participant API as duckhaven-api
    participant PG as Postgres

    AG->>API: connect ws:/agents/connect
    AG->>API: auth frame {bootstrap_token}
    API->>PG: validate + delete single-use bootstrap cred
    API->>PG: create agent row + agent_session credential
    API-->>AG: auth_ok {agent_id, session_token}
    AG->>API: agent_status {capabilities}
    API->>PG: store capabilities, status=healthy
    loop while connected
        AG->>API: metrics_sample (every 2 s)
        API->>PG: last_ping_at (at most every 30 s), closed minute → agent_metrics_minute
        API->>AG: dispatch_query / cancel_query (as needed)
    end
    Note over API,PG: on disconnect → status=unavailable, drop from registry
```

Liveness comes from `metrics_sample`: neither side starts a heartbeat. Each
agent's closed minute of samples goes on a per-replica queue that one task
writes, so a fleet turning the minute together does not stall the frame loops.
After a disconnect the agent waits 2 to 6 seconds, 4 on average, before it
reconnects, so a fleet that lost a replica together does not return in the same
instant.

The bootstrap token is exchanged exactly once for a long-lived
`agent_session` token. That session token is what the control plane later
presents as a Bearer credential when reading result rows. Terminating or
restarting the agent deletes it, and so does the reaper when it gives an agent
up, so a container that outlives its agent cannot connect again.

### Trace propagation into Polaris

The agent's calls to Polaris come from DuckDB's Iceberg REST client inside the `iceberg`/`httpfs` extensions, which
has no OpenTelemetry instrumentation and would start a disconnected trace per call. Before attaching a catalog, the
agent captures the active span's W3C carrier and registers a DuckDB `HTTP`-type secret carrying it as an
`EXTRA_HTTP_HEADERS` `traceparent`, scoped to the Polaris endpoint (`agent/.../executor/runner.py`). DuckDB sends that
header on every matching request for the life of the connection. The carrier must be captured on the event-loop
thread, before the ATTACH work goes to `run_in_executor`, because `contextvars` (and so OpenTelemetry's current span)
do not propagate to worker threads. The user-facing view is in
[Distributed tracing](../operations/tracing.md#apache-polaris).

## External integrations

| Integration | Role | Boundary in code |
|---|---|---|
| **DuckDB** | The query engine, present only on agents. Also used by the control plane as a pure SQL parser. | `agent/.../executor/`, `api/.../services/sql_guard.py` |
| **Apache Polaris** | Iceberg REST catalog: metadata authority + vendor of short-lived storage credentials (via access delegation). | `api/.../services/polaris.py` |
| **Storage backends** | Where Iceberg tables physically live (all object storage): `object_store` (the bundled store, `httpfs`), S3 (`httpfs`), ADLS Gen 2 (`azure`). One per catalog. | `agent/.../executor/runner.py` (Iceberg attach), `StorageBackend` model |
| **Postgres** | State-of-record for DuckHaven entities + the Polaris metastore. | `api/.../db/`, `models/` |
| **AI model providers (opt-in)** | Backs the AI data assistant: OpenAI, Anthropic, or Mistral SDKs via Pydantic AI, plus any OpenAI-compatible `base_url` (Ollama, vLLM, Azure OpenAI). Config-driven, disabled by default. | `api/.../services/assistant/agent.py` |
| **Tailscale (operational)** | Recommended private network providing the transport-layer security perimeter. Not a code dependency. | deployment only |

## Deployment architecture

**All-in-one Docker Compose stack** (`deploy/docker-compose.yml`). The seven
services that make up the core stack:

```
postgres               postgres:18-alpine
objectstore            rustfs/rustfs  (object store; publishes :9000 on the host's loopback)
objectstore-bootstrap  rustfs/rc      (one-shot; creates the warehouse bucket)
polaris-bootstrap      apache/polaris-admin-tool  (one-shot realm/principal; storage: S3)
polaris                apache/polaris             (pinned via POLARIS_IMAGE_TAG)
api                    duckhaven-api    (publishes :8000, serves SPA + REST + agent WS)
docker-socket-proxy    tecnativa/docker-socket-proxy  (the API starts agent containers through it)
```

The same file also ships `otel-collector`, `tempo` and `grafana` for
observability, covered in [Distributed tracing](../operations/tracing.md).

Two one-shots run before the services that need them. `polaris-bootstrap`
provisions the Polaris schema, realm and principal; the admin tool ships as its
own image. Polaris 1.8.0+ expects `polaris_schema` to exist, so the service
creates it through `QUARKUS_DATASOURCE_JDBC_NEW_CONNECTION_SQL`.
`objectstore-bootstrap` creates the warehouse bucket. The store writes
through an erasure backend, so a bucket has to be created over the S3 API rather
than by making a directory. Both must exit 0 before `polaris` starts; the admin
tool's exit code reaches Compose unchanged, and a re-run against an existing
realm exits 0.
Everything else self-prepares: the API's own entrypoint (`api.entrypoint`)
generates the secret key + setup token on first boot and applies migrations;
Postgres creates the dedicated `polaris` DB via an initdb script. The store's `:9000`
endpoint must be reachable by agents (the URL Polaris vends to DuckDB), configured via
`S3_ENDPOINT` (default `http://objectstore:9000` on the agent network). `api` is published
directly on `:8000` over the private network. There is no edge TLS terminator by default; transport security comes
from the tunnel. Images are built for `linux/amd64,linux/arm64` and published to
`ghcr.io/tamasmrtn/duckhaven-{api,agent}`.

Agents are not compose services: the API starts each one as a container through the
socket proxy, on the isolated `duckhaven_internal` network, handing it the control-plane
WebSocket URL and a bootstrap token bound to its row. It writes results and mounts
under `/var/duckhaven-agent/`. The proxy is on `compute_control`, a network it shares with the API alone, so agents
cannot reach it.

```
/var/duckhaven-agent/
  results/{query_uuid}.parquet   # materialized results (swept on a timer)
  cache/                         # optional DuckDB object-store cache
  mounts/                        # operator-configured NAS/FS mounts
```

## Architectural invariants

The control plane orchestrates and agents execute. Apache Polaris owns catalog structure,
while DuckHaven's own entities live in Postgres. Storage credentials are
short-lived, the wire contract lives in one package, and authorization
happens before a query ever leaves the API.

A change that breaks one of these invariants is very likely wrong. If you
think you need to break one, raise it in the issue or pull request instead of
working around it.

- **I1: The control plane never executes user SQL.** `api/` may construct a
  DuckDB object only to parse (`sql_guard`) and to decode a result Parquet
  file into JSON rows (`services/query.py`, a fixed `read_parquet` over bytes
  fetched from the agent). It must never `ATTACH` storage, load extensions, or
  `.execute()` user SQL. All user-query execution happens on agents. The
  scoped-grant object check (`services/grants.py`) statically extracts the
  table names a query references with `sqlglot`, a pure-Python parser; it
  opens no DuckDB connection and executes nothing.
- **I2: Agents initiate the control connection; the control plane does
  not.** The control plane keeps no inventory of agent control addresses and never
  dials an agent's control channel. Its only outbound reach to an agent is the HTTP
  result read (the API fetches the result Parquet and decodes it to JSON).
  [Elastic compute](../compute/elastic-compute.md) adds a control-plane→backend outbound
  dependency (creating/terminating the *container* that runs an agent), which is
  not an I2 violation: the provisioned agent still dials home, and the control
  plane never opens the agent's control channel.
- **I3: The catalog's metastore owns catalog metadata; DuckHaven's own schema
  owns DuckHaven entities.** Never persist catalog *structure* (schemas, tables,
  columns) into DuckHaven's schema or treat it as a catalog cache. The metastore
  is Polaris for an `iceberg_polaris` catalog and the `ducklake` database for a
  [`ducklake`](../data/ducklake.md) one. That is not a cache either: those tables belong to the
  DuckLake spec, in a database Alembic never touches. Postgres may hold
  a supplementary `table_metadata` sidecar (ownership, last-write provenance,
  and row/size stats that Polaris does not track), keyed by `catalog_id` + the
  Polaris schema/table name. The `catalog_grants` ACL is the same shape: rows
  keyed by `catalog_id` + schema/table *name*. It is an access-control list, not a
  cache of catalog structure.
- **I4: One catalog, one storage backend at a time.** Storage is catalog-scoped:
  each catalog binds to a single backend, chosen at creation and changed only
  through a managed [storage migration](../data/catalogs.md#storage-migration) (copy +
  path-rewrite + atomic cutover). Every table's `storage_location` derives from
  its catalog backend's `root_uri`. A workspace reaches storage through the
  catalogs it attaches (M:N).
- **I5: The control↔agent wire format lives only in `shared/`.** Both
  `api/` and `agent/` import `duckhaven_shared`. Never define a frame type or
  payload shape independently on one side.
- **I6: Dependency direction is one-way:** `api → shared` and
  `agent → shared`. `shared` depends on neither; `api` and `agent` never
  import each other.
- **I7: Storage credentials are connection-scoped and never written to agent
  disk.** Vended per catalog on `ATTACH` as a DuckDB `SECRET`: by Polaris for an
  Iceberg catalog, by the control plane for a [DuckLake](../data/ducklake.md) one, which
  has no vendor. A DuckLake credential is a per-catalog login, not a
  short-lived one; see [why](../deployment/ducklake.md#why-the-isolation-matters).
- **I8: Data + catalog DDL reach an agent; sandbox escapes do not.**
  `sql_guard` allows, by DuckDB statement type, `SELECT` (so `DESCRIBE`/`SHOW`),
  `INSERT`/`UPDATE`/`DELETE` (so `TRUNCATE`)/`MERGE` and `CREATE`/`ALTER`/`DROP`,
  run on the agent, and rejects anything that could break out of the
  sandbox (`ATTACH`, `COPY`, `INSTALL`/`LOAD`, `SET` and setting `PRAGMA`s,
  `CALL`, `EXPLAIN`, transactions). Type is not the only gate: both paths
  also refuse statements opening a foreign database (`postgres_query`) or
  touching DuckLake's `__ducklake_metadata_*` catalog. Only a single `SELECT` is
  materialized
  to Parquet; other statements run directly and return no result grid. Structured
  catalog DDL (create/drop schema, create/drop table) is also exposed as REST
  endpoints driving the catalog UI; ALTER from the UI is generated as SQL and run
  through the query path. The opt-in [SQL session layer](../querying/sql-sessions.md) relaxes
  this allowlist to a capability-scoped per-statement policy (admitting a safe
  `SET` subset, `COPY` to the session's staging prefix, and `ATTACH` of the managed
  catalog), still enforced at the API, per statement, never on the agent.
- **I9: Postgres is the only state-of-record.** No second source of truth
  (no Redis, no in-memory queue surviving a restart). The in-memory agent
  registry is an ephemeral index of live sockets, not state.
- **I10: Authorization happens at the API boundary** via
  `assert_workspace_member` before any dispatch. Polaris grants are
  defense-in-depth, not the primary gate. When a catalog attachment is in
  `access_mode="scoped"`, `services/grants.py` extends this same boundary with
  catalog/schema/table grants, enforced DuckHaven-side and never delegated
  to Polaris.

## Related

- [How DuckHaven works](../getting-started/how-duckhaven-works.md): the same system for users and operators.
- [Codebase map](codebase-map.md): the repository layout and where to make a change.
- [API conventions](api-conventions.md): the rules every REST endpoint follows.
