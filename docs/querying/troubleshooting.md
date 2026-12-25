---
type: troubleshooting
---

# Troubleshoot queries

Find the message you see in the results pane, in History, or in a tool's error, then follow what to do.

The worksheet shows a query's error in place of its result grid, and History lists the failed run with the same error.
API clients get it as `message` in the [error body](../reference/errors.md); dbt and dlt print it after the status
code, as in `[404] SQL sessions are not enabled`.

## "Disallowed statement type(s): …" {#disallowed-statement-types}

**What it means.** The statement is not one a query may run, such as `ATTACH`, `SET` or `EXPLAIN`. It was refused
before reaching an agent, with **422** `sql_not_allowed`.

**What to do.** Check [SQL support](../reference/sql-support.md#allowed-statements) for what is allowed. To see a
query's plan, run it and open its [profile](query-profiles.md). Session-level commands such as `USE` and `SET timezone`
work only in a [SQL session](sql-sessions.md).

## "Reading '⟨path⟩' is not permitted: a query reads files by path only over a URL …" {#reading-a-path-is-not-permitted}

**What it means.** The query reads a file by a filesystem path, absolute or relative, or by a `file://` URL: in
`read_parquet(…)`, `read_csv(…)`, a quoted name in `FROM`, or `SUMMARIZE`. A query reads files by path only over a
network URL such as `s3://` or `https://`, so it was refused before reaching an agent, with **422** `sql_not_allowed`.

**What to do.** Put the file in object storage and read it by its URL, or load it into a table. A
[SQL session](sql-sessions.md) can also read files it uploads to its
[staging prefix](../reference/sql-sessions-api.md#staging-files). The allowed schemes are in
[SQL support](../reference/sql-support.md#allowed-statements).

## "… is not permitted" in a SQL session {#is-not-permitted-in-a-sql-session}

**What it means.** A session statement broke the [session policy](sql-sessions.md#statement-policy), with **422**
`statement_not_allowed`. The message names the rule, such as `SET memory_limit is not permitted (allowed: schema,
search_path, time zone, timezone)`, or a `COPY` or file read outside the session's staging prefix.

**What to do.** Use only the statements the policy allows; see
[SQL support](../reference/sql-support.md#allowed-statements). Stage files through the session's
[staging files](../reference/sql-sessions-api.md#staging-files) before reading them.

## "Not authorized (reader) on ⟨catalog⟩.⟨schema⟩.⟨table⟩" {#not-authorized-reader}

**What it means.** The catalog is scoped and you have no grant of that tier on the table.

**What to do.** See [Troubleshoot sign-in and
access](../access/troubleshooting.md#not-authorized-reader-on-catalogschematable).

## "SET schema: No catalog + schema named "⟨catalog⟩.⟨schema⟩" found." {#set-schema-not-found}

**What it means.** The run sent a `schema` that does not exist in its `catalog`. DuckHaven never creates a schema a run
names, so the run fails rather than resolving its table names somewhere else. A similar message, `Catalog "⟨catalog⟩"
could not be attached, so schema "⟨schema⟩" cannot be used`, means the catalog itself could not be reached.

**What to do.** Check the spelling against the catalog tree, create the schema first, or qualify the table names and
leave `schema` out.

## "Table with name ⟨table⟩ does not exist!" {#table-does-not-exist}

**What it means.** No table or view of that name exists in the schema the statement names, or, for an unqualified name,
in the run's current schema. A `Did you mean "⟨name⟩"?` line suggests a close match from that same schema only. Other
schemas and catalogs are not searched, so a table with that exact name elsewhere is not suggested. On an Iceberg
catalog, searching them would cost one catalog request per namespace on every miss.

**What to do.** Check the spelling, or find the table in the catalog tree and use its full
`⟨catalog⟩.⟨schema⟩.⟨table⟩` name. A table that a load or build creates only exists once that step has run.

A two-part name such as `analytics.orders` is read as `⟨catalog⟩.⟨table⟩` when the workspace attaches a catalog named
`analytics`, so it fails even though `sales.analytics.orders` exists. Use the full three-part name.

## "Agent not connected" {#agent-not-connected}

**What it means.** The agent the worksheet runs on is offline, and DuckHaven cannot start it. The run is recorded as
failed.

**What to do.** Click **Switch agent** in the results pane, or choose another agent in the agent chip. If every agent
is offline, see [Troubleshooting the deployment](../operations/troubleshooting.md).

## "No connected agent available" {#no-connected-agent-available}

**What it means.** A [SQL session](sql-sessions.md) could not open because no agent is connected, typically right
after the server or the agent restarted.

**What to do.** Wait until an agent shows **Running** under **Compute**, then retry. With
[elastic compute](../compute/elastic-compute.md), DuckHaven starts an agent instead of answering this.

## "Default compute '⟨name⟩' …" {#default-compute-name}

**What it means.** The workspace's [default compute](../access/workspaces.md#default-compute) cannot take the work, and
DuckHaven does not choose another agent. The message names the agent and says why: it is stopped and this request
cannot start it, still starting, offline, on a retired runtime, or missing an extension a catalog needs. The answer is
`default_compute_unavailable`; its `reason` field carries the same cause. A reason that retrying can fix is **503** with
a `Retry-After` header; one it cannot is **422**.

**What to do.** For a 503, retry, or start the agent from **Compute**. For a 422, ask a workspace owner to change the
default in **Settings**, or fix the agent. See
[Elastic compute](../compute/elastic-compute.md#a-workspaces-default-compute) for every reason.

## "No compute is running …" {#no-compute-is-running-for-this-workspace}

**What it means.** The request may not start compute, and no agent is connected. The assistant and MCP never start
compute, nor do a table's sample, a recount, a stats refresh, DuckLake DDL, a maintenance run or an export; see
[Actions that need compute already running](../compute/elastic-compute.md#actions-that-need-compute-already-running).
The answer is **503** `no_compute_available`.

**What to do.** In the web app, click **Start** in the **Start compute** dialog, then try again. Over the API, call
[`POST /api/workspaces/{workspace}/compute/start`](../reference/rest-api/lineage-and-agents.md#starting-compute). For
the assistant and MCP, ask a workspace owner to set a [default compute](../access/workspaces.md#default-compute) in
**Settings**.

## "Too many queries are already waiting for compute" {#too-many-queries-waiting}

**What it means.** More queries are waiting for
[elastic compute](../compute/elastic-compute.md#work-waiting-for-compute) to start than the limits allow, so this one
was refused instead of joining the wait. The answer is `compute_queue_full`: **429** when your workspace is at its
limit, **503** when the whole deployment is. The refused query is recorded as failed.

**What to do.** Retry after the `Retry-After` seconds. If it keeps happening, compute is not starting fast enough for
the load: ask an operator to keep an agent running, or to raise `COMPUTE_QUEUE_MAX_PER_WORKSPACE`.

## "Compute is starting; retry shortly." {#compute-is-starting-retry-shortly}

**What it means.** [Elastic compute](../compute/elastic-compute.md) is starting an agent, and it did not come up within
the wait. The answer is **503** `compute_starting` with a `Retry-After` header.

**What to do.** Retry after the `Retry-After` seconds; the retry lands on the agent that is starting. The DuckHaven
clients do this for you for up to five minutes.

## "queue full" {#queue-full}

**What it means.** The agent's queue of waiting queries is full (`MAX_QUEUE_DEPTH`, 100 by default), so it refused the
query.

**What to do.** Retry when the agent is less busy. If it happens often, the agent is too small for its load: add an
agent or a larger one; see [Scaling compute](../compute/scaling.md).

## "queued timeout" {#queued-timeout}

**What it means.** The query waited in the agent's queue longer than `QUEUED_TIMEOUT_S` allows.

**What to do.** As for "queue full": retry later, and add capacity if it repeats. The agent's
[Monitoring](../compute/agent-monitoring.md) tab shows how long queries wait. A session open that fails with "the agent
is holding its limit of N open connections" hit the cap the container's process limit sets; see
[Query execution](query-execution.md#when-the-agent-is-full).

## "query exceeded statement timeout" {#query-exceeded-statement-timeout}

**What it means.** The query ran longer than its timeout: ten minutes by default, or the worksheet's own setting.

**What to do.** Raise the worksheet's timeout under the toolbar's settings icon, or `timeout_s` in the API, or make
the query cheaper; its [profile](query-profiles.md) shows where the time went.

## "Out of Memory Error: …" {#out-of-memory-error}

**What it means.** The query needed more memory than the agent could give it, even after spilling to disk.

**What to do.** Run it when the agent is less busy, reduce what it holds at once (fewer columns, an earlier filter, a
smaller join), or run it on a larger agent. See [What a query is actually
given](query-execution.md#what-a-query-is-actually-given), and for a write [Writes on DuckDB
2.0](query-execution.md#write-memory).

## "The agent did not answer in time." {#the-agent-did-not-answer-in-time}

**What it means.** A describe or metadata request reached the agent, but the agent did not reply in time; **504**
`upstream_timeout`.

**What to do.** Retry. If it repeats, the agent is overloaded or unhealthy; check its
[Monitoring](../compute/agent-monitoring.md) tab.

## "These results have expired: agents keep them for 24 hours. Run the query again." {#results-expired}

**What it means.** The result file was deleted after its retention period (**410**).

**What to do.** Run the query again.

## "The agent that ran this query is offline, so its results can't be read until it reconnects." {#results-offline}

**What it means.** Results stay on the agent that ran the query, and that agent is offline.

**What to do.** Wait for the agent to reconnect, or run the query again on another agent.

## "You don't have access to the data this query read, so its results can't be shown." {#results-no-access}

**What it means.** A [scoped catalog](../access/scoped-access.md) refuses the result: you lack a grant on a table the
query read.

**What to do.** See [Troubleshoot sign-in and access](../access/troubleshooting.md).

## "A storage backend migration is in progress; the catalog is read-only." {#catalog-migration-read-only}

**What it means.** The catalog is moving to another storage backend, so writes are refused (**409**
`catalog_read_only`). Reads work.

**What to do.** Wait for the migration to finish; see
[Migrate a catalog's storage](../data/migrate-catalog-storage.md).

## "IO Error: Could not connect to server …" under load {#io-error-could-not-connect}

**What it means.** A burst of concurrent queries fails with errors naming the object store, the store itself is
healthy, and the failures clear within about a minute. The agent ran out of outbound ports, which happens when it does
not reuse object-store connections.

**What to do.** Run an agent image that reuses connections; see
[Connection reuse](../data/storage-backends.md#connection-reuse).

## "SQL sessions are not enabled" {#sql-sessions-are-not-enabled}

**What it means.** A tool tried to open a [SQL session](sql-sessions.md) on a server with sessions off (**404**).

**What to do.** An operator sets `SQL_SESSIONS_ENABLED=true` in `.env` and runs `docker compose up -d`.

## "session is closed" {#session-is-closed}

**What it means.** The session ended, because the client closed it, it was idle or too old, or its agent
disconnected, and the statement was refused (**409** `session_not_open`). The session's **Ended because**, in the
**Connections** view of **History**, says which.

**What to do.** Open a new session. dbt and dlt do this on their next run.

## Related

- [Errors](../reference/errors.md): every error code.
- [Run queries](run-queries.md): the worksheet and History.
- [Troubleshoot sign-in and access](../access/troubleshooting.md)
- [Troubleshooting the deployment](../operations/troubleshooting.md)
