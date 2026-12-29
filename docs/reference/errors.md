---
type: reference
hide:
  - navigation
---

# Errors

Every API error has an HTTP status and a stable `error` code; this page lists each code, what causes it and what to do.

A client should branch on `error`, never on `message`: the code stays fixed while the wording can improve. The
messages in `monospace` are the exact text the API sends, so you can search for what you see.

## The error body

Every `4xx` and `5xx` response has the same three fields:

```bash
curl -s -H "Authorization: Bearer $DH_TOKEN" "$DH/api/workspaces/nope/queries"
```

```json
{"error": "not_found", "message": "Workspace not found", "details": null}
```

| Field | Meaning |
|---|---|
| `error` | A stable `snake_case` code from the tables below. |
| `message` | Text that is safe to show a user. |
| `details` | Structured context where an endpoint documents it, otherwise `null`. |

A request that fails validation answers **422** `validation_error`, with each problem in `details.errors`:

```json
{
  "error": "validation_error",
  "message": "The request body or parameters did not validate.",
  "details": {"errors": [{"type": "missing", "loc": ["body", "sql"], "msg": "Field required"}]}
}
```

## General codes

When an endpoint has nothing more specific to say, the code follows the status, and the message is the endpoint's own.
Unexpected server failures also arrive in the envelope, as `internal_error` with a fixed message; the details are in
the API's logs. A sign-in or setup body over 16 KB is refused with **413**, which can arrive as plain text.

| Code | Status | Message | Cause | What to do |
|---|---|---|---|---|
| `bad_request` | 400, 405 and any other 4xx | Varies | The request is wrong in a way no specific code covers, such as the wrong HTTP method. | Fix the request. |
| `unauthorized` | 401 | Varies | No credentials, or a token that is wrong, expired or revoked, or an account that is deactivated. | Sign in again, or use a valid token. |
| `forbidden` | 403 | Varies | You are signed in but lack the role or permission. On a workspace route: you are not a member. | Ask an admin or workspace owner for access. |
| `not_found` | 404 | Varies, such as `Workspace not found` | The object does not exist, or you may not know it exists. Hidden agents and tables you hold no grant on answer 404. | Check the name or id. |
| `conflict` | 409 | Varies | The object's current state does not allow the change. | Read the object again, then retry. |
| `gone` | 410 | `Result no longer available` | The query's result was deleted after its retention period. | Run the query again. |
| `unprocessable_content` | 422 | Varies, such as `Malformed cursor` | The request is well formed but cannot be done. Query history also uses it for a malformed `cursor`. | Change what the message names. |
| `validation_error` | 422 | `The request body or parameters did not validate.` | The body or parameters do not match the schema. | Fix each problem in `details.errors`. |
| `internal_error` | 500 | Fixed | An unexpected server failure. | Report it with the time and the request. |
| `upstream_error` | 502 | Varies, such as `Failed to fetch results from agent` | A service the API depends on failed. | Retry; if it repeats, check that service. |
| `unavailable` | 503 | `Agent not connected` | The agent you named is offline and cannot be started. The run is recorded as failed, with its id in `details.query_id`. | Start the agent, or name another. |
| `upstream_timeout` | 504 | `The agent did not answer in time.` | The agent took too long. | Retry; if it repeats, check the agent's load. |

## Signing in and tokens

| Code | Status | Message | Cause | What to do |
|---|---|---|---|---|
| `session_required` | 403 | `Issuing a token requires an interactive session, not a bearer token. …` | You asked for a token with a bearer token. | Sign in, or use a [service-account token](../access/service-accounts.md). |
| `service_account_tokens_are_managed` | 403 | `A service account's tokens are managed by an administrator at …` | A service account asked for a token of its own. | An admin issues it under **Admin** → **Service accounts**. |
| `too_many_tokens` | 409 | `You already hold 25 tokens, the maximum. …`, or `This account already holds …` | The account holds 25 live tokens. | Revoke one you do not use. |
| `too_many_sign_in_attempts` | 429 | `Too many sign-in attempts. Try again in ⟨n⟩ seconds.` | More than 10 failed email-and-password or first-admin attempts for one account, or more than 20 from one address, within a minute. A successful sign-in does not count, single sign-on is not limited, and each API replica counts its own attempts. | Retry after the `Retry-After` header. |

See [Troubleshoot sign-in and access](../access/troubleshooting.md) for sign-in failures.

## Access to data and agents

| Code | Status | Message | Cause | What to do |
|---|---|---|---|---|
| `grant_denied` | 403 | Varies, such as `Not authorized (⟨tier⟩) on ⟨catalog⟩.⟨schema⟩.⟨table⟩` | A [scoped catalog](../access/scoped-access.md) refused the query, result, metadata listing or direct file read. Or the query uses the [system catalog](../querying/system-catalog.md#limits) without its permissions, or other than to read its tables. | Ask for a grant on what the message names. |
| `agent_forbidden` | 403 | `This action on agent '⟨name⟩' requires the '⟨tier⟩' tier.`, or `You no longer have access to agent '⟨name⟩'.` | Your [agent tier](../access/agent-access.md) is too low for the action, or you lost access to the agent your SQL session runs on. | Ask for a higher tier, or open a session on another agent. |

Each message has an entry in [Troubleshoot sign-in and access](../access/troubleshooting.md).

## Queries and SQL

| Code | Status | Message | Cause | What to do |
|---|---|---|---|---|
| `sql_not_allowed` | 422 | `Disallowed statement type(s): ⟨type⟩. …`, or `Reading '⟨path⟩' is not permitted: …` | The statement type is not allowed, such as `ATTACH`, `INSTALL` or `SET`, or the statement reads a file by a filesystem path. | See [SQL support](sql-support.md). |
| `statement_not_allowed` | 422 | As `sql_not_allowed` | The same check in a [SQL session](../querying/sql-sessions.md), which allows a few more statements. | See [SQL support](sql-support.md). |
| `invalid_parameters` | 422 | Varies, such as `Use one placeholder style per statement: ?, ?1, $1 or $name, not a mix.` | The [query parameters](sql-support.md#query-parameters) do not fit the placeholders, or a [dashboard run](rest-api/dashboard-runs.md#running-a-dashboard)'s value does not fit its parameter; `details.parameter` names it. | Fix what the message names. |
| `query_id_conflict` | 409 | `A query with id ⟨id⟩ already exists.` | The `id` you chose names an earlier run. Ids are unique across the server, and every attempt the server records spends its id, including one answered with an error such as a 503. | Retry an error with a new UUID. After a submit whose answer was lost, read it with `GET /api/queries/{query_id}`: the 409 means it was recorded. |
| `approval_not_pending` | 409 | `Nothing is waiting on that approval. …` | The [assistant](../ai/use-the-assistant.md#approving-a-write) has no write waiting under that `tool_call_id`: it was answered already, or the conversation has moved on. | Read the conversation; the first answer stands. |
| `catalog_read_only` | 409 | `A storage backend migration is in progress; the catalog is read-only.` | A [storage migration](../data/migrate-catalog-storage.md) is running. A SQL session says `a storage migration is in progress`. | Wait for it to finish; reads still work. |
| `not_describable` | 422 | Varies, such as `Describe takes exactly one statement. …` | [Describe](rest-api/queries.md#describing-a-query) cannot type this statement: several statements, a `DESCRIBE`/`SHOW`/`PRAGMA`, or SQL that does not bind. | Describe one statement that binds. |
| `too_many_tables` | 422 | `⟨n⟩ tables match; columns can be described for at most 1000 per request. …` | The [metadata report](rest-api/workspace.md#workspace-metadata) with columns matched too many tables. | Narrow it with `catalog`, `schema` or `table`. |
| `invalid_cursor` | 422 | `Malformed cursor.` | The cursor was changed or truncated. | Send it back exactly as you received it. |
| `stale_cursor` | 422 | `The row this cursor points at no longer exists. Start again.` | The row the cursor pointed at was deleted. | Page again from the start. |
| `system_catalog_unavailable` | 422 | Varies | The query reads the [system catalog](../querying/system-catalog.md), and this deployment cannot serve it: it is turned off, or its database cannot be reached. | See [Enable the system catalog database](../deployment/system-catalog.md#if-it-goes-wrong). |

## Compute and agents

| Code | Status | Message | Cause | What to do |
|---|---|---|---|---|
| `compute_starting` | 503 | `Compute is starting; retry shortly.` | [Elastic compute](../compute/elastic-compute.md) is starting an agent. | Retry after the `Retry-After` header; the retry lands on the same agent. |
| `compute_unavailable` | 503 | `Could not start compute for this session.` or `Could not start the configured agent.` | The compute backend failed to start an agent. | Check the compute backend. |
| `default_compute_unavailable` | 503, 422 | Varies; names the agent | The workspace's default compute cannot take the work. `reason` says why: `stopped`, `starting`, `stopping`, `disconnected` or `start_failed` (503), `incompatible` or `runtime_retired` (422). `agent_name` names the agent and `cause` carries the underlying code. | Retry or start it on a 503; on a 422, a workspace owner changes or clears the default in **Settings**. |
| `no_compute_available` | 503 | `No compute is running for this workspace, and none can be started for this request. …`, or `No compute is running to ⟨action⟩.` | Nothing is running, and the request may not start compute: the caller set `scale_out` to `false`, as the assistant and MCP do, or it is a table sample, recount, stats refresh, DuckLake DDL, maintenance run or export, which only run on a connected agent. | Start compute (`POST /api/workspaces/⟨ws⟩/compute/start`, or **Start compute** in the web app), then retry. |
| `compute_queue_full` | 429, 503 | `Too many queries are already waiting for compute in ⟨this workspace or this deployment⟩. Retry shortly.` | **429**: the workspace is at `COMPUTE_QUEUE_MAX_PER_WORKSPACE`. **503**: the deployment is at `COMPUTE_QUEUE_MAX_TOTAL`. `details.scope` says which. | Retry after the `Retry-After` header. |
| `agent_incompatible` | 422 | `Agent '⟨name⟩' is missing the '⟨extension⟩' extension required by catalog '⟨slug⟩' …`, or `… is too old to resolve table names in a chosen schema. …` | The agent lacks an extension a catalog needs, or is too old for a query that sets `schema`. | Update the agent, or for `schema`, qualify the table names. |
| `runtime_retired` | 409, 422 | Varies; names the runtime | The agent runs a [runtime](../compute/runtimes.md) that is retired. | Create an agent on a supported runtime. |
| `runtime_unsupported` | 422 | `Agent '⟨name⟩' is not running a supported runtime (⟨runtime⟩).` | The agent reports a runtime the control plane does not support. | Run the agent on a supported runtime. |
| `ducklake_format_unsupported` | 422 | `Agent '⟨name⟩' runs ⟨runtime⟩ and …` | The agent's [runtime](../compute/runtimes.md#mixing-runtimes-on-the-same-data) cannot open the DuckLake catalog's format, or the agent is too old to create one in the format every runtime opens. | Send the work to an agent whose runtime opens the catalog, or update the agent. |
| `polaris_unavailable` | 503 | `Polaris could not be reached to give this workspace's agents access to its Iceberg catalogs. …` | The workspace has no [Polaris login](../data/catalogs.md#agents-and-polaris) yet, and Polaris did not answer when the control plane went to create it. | Check that Polaris is running, then retry. |
| `agent_sandbox_unverified` | 422 | `Agent '⟨name⟩' could not lock its DuckDB configuration, so it cannot hold a SQL session.` | The agent's sandbox did not lock. It still runs queries. | Read the agent's logs for why the lock failed. |
| `session_not_open` | 409 | `session is ⟨status⟩`, or `catalog '⟨slug⟩' is no longer attached` | The SQL session is still starting, or closed, or the catalog it was opened on was detached. | Wait for `open`, or open a new session. |
| `session_open_failed` | 503 | The agent's reason | The agent failed to open the SQL session. | Fix what the reason names, then open a new session. |
| `staging_unavailable` | 422 | `session backend has no staging location` | The session's catalog has no storage that can stage uploaded files. | Use a catalog whose storage can stage files. |

## Saved work

| Code | Status | Message | Cause | What to do |
|---|---|---|---|---|
| `saved_query_exists` | 409 | `A saved query named '⟨name⟩' already exists in this workspace` | Names ignore case. `details` has the existing query's `id` and `name`. | Choose another name, or update that query. |
| `worksheet_conflict` | 409 | `The worksheet changed elsewhere since that version` | The worksheet changed since your `base_version`. | Merge with the latest version in `details.current`. |
| `base_version_required` | 422 | `Editing sql or title needs the base_version it was made against` | You saved `sql` or `title` without `base_version`. | Send the version you edited. |
| `saved_query_not_found`, `query_not_found` | 422 | `No saved query with that id in this workspace`, or `No query with that id …` | A worksheet field or a schedule names a saved query or query that is not in this workspace. | Use an id from this workspace. |

## Semantic layer

| Code | Status | Message | Cause | What to do |
|---|---|---|---|---|
| `semantic_error` | 422 | Varies; names the legal alternatives | A definition or compile request is invalid. | Use one of the alternatives the message names. |
| `validation_failed` | 422 | `This model cannot be published until its definitions resolve.` | Definitions in the model do not resolve; `details.errors` lists them. | Validate the model and fix what is broken. |
| `imported_model` | 409 | `'⟨model⟩' was imported from '⟨provider⟩', so it can only be edited there. …` | The model came from an import. | Change it at the source and import again. |
| `published_model` | 403 | `'⟨model⟩' is ⟨status⟩; only a workspace owner can change it.`, or `This import changes published models: ⟨models⟩. …` | A published or deprecated model is changed by a workspace `owner`, by an import as well. | Ask one, or work in a draft model. |
| `dataset_in_use`, `dimension_in_use` | 409 | Varies; names the dependents | Other definitions depend on it; `details.dependents` lists them. | Remove or rebind those first. |
| `breaking_dashboards` | 409 | `⟨change⟩ breaks ⟨n⟩: ⟨dashboards⟩. …` | The change removes a model, metric or dimension that published [dashboards](../querying/dashboards.md) read. `details.affected_dashboards` lists each and what it reads. | Change those dashboards first, or repeat with `allow_breaking=true`. |

## Dashboards

| Code | Status | Message | Cause | What to do |
|---|---|---|---|---|
| `unsupported_spec_version` | 422 | `This server reads dashboard format version ⟨versions⟩, not ⟨version⟩.` | The [dashboard file](dashboard-spec.md#versions) is for a format version this server does not read. | Upgrade DuckHaven, or write the file in a version it reads. |
| `invalid_dashboard` | 422 | Varies | The [dashboard file](dashboard-spec.md) is not valid, or cannot be published as it stands. `details.diagnostics` lists every problem, with its path, line and column. | Fix each problem. |
| `dashboard_conflict` | 409 | `'⟨name⟩' changed since version ⟨n⟩; it is at version ⟨m⟩.` | The dashboard changed since your `base_version`. | Start from the latest draft in `details.current`. |
| `dashboard_name_taken` | 409 | `This workspace already has a dashboard called '⟨name⟩'.`, or `'⟨name⟩' is a dashboard made in DuckHaven. …` | Another dashboard in the workspace has that name, or you applied a file from git over a dashboard made in DuckHaven. | Choose another `name`, or apply with `adopt=true` to manage that dashboard from git. |
| `managed_dashboard` | 409 | `'⟨name⟩' is managed in git (⟨source⟩). Change its file there and apply it again.` | The dashboard is managed in git. | Change its file there and apply it again. |
| `source_changed` | 409 | Varies | The dashboard is not the one you [applied the file](rest-api/dashboards.md#applying-a-file-from-git) against: its newest file's hash, in `details.current_hash`, is not your `expected_hash`, or another `source_id` manages it. | Check what changed, or apply with `force=true` to replace it. |
| `dashboard_unpublished` | 409 | `'⟨name⟩' has never been published, so its draft is all there is. Delete the dashboard instead.` | You discarded the draft of a dashboard that was never published. | Delete the dashboard. |
| `unknown_widget` | 422 | Varies; names the widget | A [dashboard run](rest-api/dashboard-runs.md#running-a-dashboard) named a widget the dashboard has no data widget for. | Name a data widget. |
| `invalid_proposal` | 422 | Varies; names the operation, or `The operations change nothing.` | An operation in a [dashboard proposal](rest-api/dashboards.md#proposing-changes-to-a-dashboard) cannot apply to the file; `details.operation` is its index, from 0. | Fix that operation. |
| `proposal_decided` | 409 | `This proposal was ⟨accepted or discarded⟩.` | The proposal was decided already. | Nothing; the first decision stands. |
| `proposal_expired` | 410 | `This proposal expired a day after it was made.` | Proposals last a day. | Ask for the change again. |
| `proposal_stale` | 409 | `'⟨name⟩' changed after this proposal was made, …` | Accepting would undo a later change; `details.current` has the current draft. | Ask for the change again. |
| `draft_quota_exceeded` | 429 | Varies; says when to try again | A draft saved over [MCP](../ai/mcp-server.md#who-saved-a-draft-and-the-limits) is past a limit: `details.quota` is `drafts` (too many dashboards with drafts) or `saves_per_hour`; `details.limit` is the limit. | Publish or discard drafts, or wait. |

## Administration

| Code | Status | Message | Cause | What to do |
|---|---|---|---|---|
| `ducklake_disabled` | 422 | `DuckLake catalogs are not enabled on this deployment. …` | DuckLake catalogs are switched off. | Set `DUCKLAKE_ENABLED=true`; see [DuckLake](../deployment/ducklake.md). |
| `invalid_size` | 422 | `cpu must be ⟨min⟩-⟨max⟩ and memory ⟨min⟩-⟨max⟩ GB.` | The size for an elastic agent is out of range. | Choose a size in the range. |
| `not_restartable`, `not_terminable`, `not_startable` | 409 | `Only a terminated agent can be restarted.`, `Only a running agent can be terminated.`, or `Compute '⟨name⟩' is shutting down; retry shortly.` | The agent is in the wrong state. | Wait for it to reach that state. |
| `provision_failed` | 502 | `Failed to provision the agent.` | The compute backend failed to create or restart the agent. | Check the backend's logs. |
| `unknown_runtime`, `runtime_unavailable` | 422 | `Unknown runtime '⟨id⟩'.`, or `⟨runtime⟩ is ⟨status⟩; new compute can't use it.` | The runtime does not exist, or is deprecated or retired. | Choose a supported runtime. |
| `runtime_beta` | 422 | `⟨runtime⟩ is in beta; set allow_beta to use it.` | The runtime is in beta. | Send `allow_beta: true`. |

## Related

- [REST API](rest-api.md): the conventions every endpoint follows.
- [API versions](api-versions.md): how the error body changed in `api_version` 2.
- [Troubleshoot sign-in and access](../access/troubleshooting.md)
- [Troubleshooting the deployment](../operations/troubleshooting.md)
