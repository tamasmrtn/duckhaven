---
type: reference
---

# REST API

DuckHaven's REST API, under `/api`, does everything the web UI does, so any task can be scripted with a token.

The running server publishes its own complete, always-current description: Swagger UI at `/api/docs` and the OpenAPI
schema at `/api/openapi.json`. This page covers what the schema cannot say about every endpoint: the conventions they
follow. The endpoints whose behavior needs explaining have [pages of their own](#endpoints-explained). Error codes are
listed in [Errors](errors.md), and the contract's version history in [API versions](api-versions.md).

## A first call

You need a personal access token (`dh_pat_…`): a [service-account token](../access/service-accounts.md) for automation,
or your own from `dh auth login`. Submit a query and wait up to 30 seconds for it to finish:

```bash
export DH=https://duckhaven.example.com
export DH_TOKEN=dh_pat_…

curl -s -X POST "$DH/api/workspaces/analytics/queries" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{
        "sql": "SELECT customer, sum(amount) AS revenue FROM sales.analytics.orders GROUP BY 1 ORDER BY 2 DESC",
        "wait_timeout_s": 30
      }'
```

The answer is **200** with the finished query (some fields omitted):

```json
{
  "id": "360e83e5-4c9f-4c32-b903-f52b021f2932",
  "status": "done",
  "statement_type": "select",
  "row_count": 3,
  "duration_ms": 76,
  "column_schema": [
    {"name": "customer", "type": "VARCHAR"},
    {"name": "revenue", "type": "DECIMAL(38,2)"}
  ],
  "has_result": true,
  "error": null
}
```

Then read its rows:

```bash
curl -s -H "Authorization: Bearer $DH_TOKEN" "$DH/api/queries/360e83e5-4c9f-4c32-b903-f52b021f2932/rows"
```

```json
{
  "rows": [
    {"customer": "initech", "revenue": "310.00"},
    {"customer": "acme", "revenue": "162.25"},
    {"customer": "globex", "revenue": "75.50"}
  ],
  "columns": ["customer", "revenue"],
  "column_schema": [{"name": "customer", "type": "VARCHAR"}, {"name": "revenue", "type": "DECIMAL(38,2)"}],
  "cursor": null,
  "total": 3
}
```

`revenue` is a string because a JSON number cannot hold every decimal exactly; see [Result
values](rest-api/queries.md#result-values). A query that runs longer than the wait answers **202** instead; see
[Submitting a query](rest-api/queries.md#submitting-a-query).

## Conventions

### Authentication

Apart from a few public endpoints, such as `GET /api/version` and sign-in, every endpoint needs a credential:

- **Bearer token**: `Authorization: Bearer dh_pat_…`. Use this from scripts and tools. DuckHaven reads tokens only from
  this header, never from a query parameter or cookie, because those end up in proxy and access logs.
- **Session cookie**: what the browser sends after signing in.

Both resolve to the same account and the same [access checks](../access/how-access-works.md). The OpenAPI schema
declares them as the `bearerAuth` and `cookieAuth` security schemes, so a generated client sets credentials once.

### Addresses

- The API is mounted at `/api`, on the same origin as the web UI.
- `{workspace}` accepts the workspace's slug (`analytics`) or its UUID.
- Objects with a server-generated id are created and listed under their workspace, and read or changed at a global
  address: `POST /api/workspaces/{workspace}/queries` creates a query, and `GET /api/queries/{query_id}` reads it. An
  id is enough to reach the object; access is still checked.
- `{schema}` and `{table}` are the names the catalog holds, not slugs.

### Methods and status codes

| Method | Meaning |
|---|---|
| `GET` | Reads; no side effects |
| `POST` | Creates, starts an action (such as `/cancel`), or opens a stream |
| `PUT` | Creates or replaces, idempotently |
| `PATCH` | Changes the fields you send. A field you leave out is untouched; an explicit `null` clears it |
| `DELETE` | Removes, answering **204**. A batch delete answers **200** with a count |

**201** answers a create with the new object. **202** means work was accepted and is still running: poll the object's
address. **204** means success with no body. Everything else that succeeds is **200**.

### Errors

Every failure has one body shape, `{"error": …, "message": …, "details": …}`. Branch on `error`, which is stable, and
show `message` to people. Every code is in [Errors](errors.md).

Any endpoint can answer with the [general codes](errors.md#general-codes), such as `unauthorized` or `not_found`.
Each endpoint's **Errors** line lists the codes particular to it, and a general code only where it says when the
endpoint answers with it.

### Pagination

Collections that grow with use, such as query history, users and saved queries, return a page:

```json
{"items": [], "cursor": null, "has_more": false}
```

- Pass `cursor` back to get the next page, and `limit` to size it (default 100, at most 1000).
- `cursor` is opaque: send it back exactly as you got it. It is `null` on the last page.
- Pages stay correct while rows are being added, because a cursor names a position, not an offset.
- There is no total count. `has_more` says whether another page exists.
- A cursor whose row was deleted answers **422** `stale_cursor`: start again from the first page.

Collections bounded by the deployment's size return a plain array and take no cursor: workspaces, members, catalogs,
agents, storage backends, schedules and semantic models, among others. The OpenAPI schema shows which shape each
endpoint returns. Three endpoints differ:

- **Search** returns `{"items": […], "has_more": …}` with no cursor. Narrow the query instead of paging.
- **Migration logs** take `after`, the last sequence number you saw, and are polled forward.
- **Query rows** use their own shape, `rows`, `columns`, `column_schema`, `cursor` and `total`, described under
  [Reading results](rest-api/queries.md#reading-results).

### Filtering and sorting

List endpoints share parameter names. Filtering and sorting cover the whole collection, before the page is cut.

| Parameter | Type | Meaning |
|---|---|---|
| `status` | repeatable string | Keep only these states. Omitted, every state is returned |
| `user_id`, `agent_id` | UUID | Keep only one principal's or agent's objects |
| `since`, `until` | ISO 8601 date-time | A time window |
| `q` | string | Free text; required on search endpoints |
| `sort`, `dir` | enum; `asc` or `desc` | Sort order |
| `cursor`, `limit` | string, integer | Paging |

An unrecognized value for an enumerated parameter is a **422**, not ignored.

### Versions

`GET /api/version` needs no credentials and reports the server's release and its contract version:

```json
{"version": "0.0.0-dev", "api_version": 4}
```

`version` is the release the server was built from (`0.0.0-dev` for a local build). `api_version` changes only when a
change breaks existing clients. What each version changed is in
[API versions](api-versions.md).

### Client and tags

DuckHaven records which tool sent a query, as `client_name` and `client_version`, from the first product token of the
request's `User-Agent`: `dbt-duckhaven/1.2.0 (linux)` records `dbt-duckhaven` and `1.2.0`, cut to 64 and 32 characters.
Start your `User-Agent` with your tool's name to be recognized. Both fields are `null` for a browser, and for runs
DuckHaven starts itself, such as schedules. A SQL session statement takes its session's client.

`POST /api/workspaces/{workspace}/queries` and `POST /api/sql/sessions/{session_id}/statements` also take `tags`, an
object of free-form labels returned on the run:

```json
{"sql": "SELECT 1", "tags": {"pipeline": "nightly", "run_id": "2026-10-19"}}
```

At most 20 tags. Keys are letters, digits and `_ . : -`, up to 64 characters; values are up to 256 characters. Anything
else is a **422**. Tags are stored as sent and not checked further, so treat them as the caller's claim.

## Endpoint groups

The OpenAPI schema groups endpoints by tag:

| Tag | Covers |
|---|---|
| `auth` | Sign in and out, the current user (`/api/auth/*`, `/api/me`), your own tokens |
| `setup` | Creating the first admin from the setup token |
| `workspaces` | Workspaces and their members |
| `catalog` | Catalogs, [storage migrations](rest-api/lineage-and-agents.md#catalog-storage-migrations), schemas, tables, samples, snapshots, the [system catalog](../querying/system-catalog.md)'s tables |
| `queries` | Queries, results, profiles, saved queries, history |
| `worksheets` | Your private [worksheets](rest-api/workspace.md#worksheets) |
| `search` | Finding catalogs, schemas, tables, saved queries, dashboards and semantic models by name |
| `lineage` | A table's [lineage](rest-api/lineage-and-agents.md#lineage), and importing lineage |
| `semantic` | [Semantic models](rest-api/workspace.md#semantic-layer) |
| `dashboards` | [Dashboards](rest-api/dashboards.md#dashboards), and the [dashboard file format](dashboard-spec.md)'s JSON Schema |
| `agents` | The agents you may use |
| `admin-agents` | Agent detail, monitoring, lifecycle and [access](rest-api/lineage-and-agents.md#per-agent-access) |
| `admin-users` | User accounts and their workspace roles |
| `admin-service-accounts` | Service accounts and their tokens |
| `admin-storage` | Storage backends |
| `admin-maintenance` | Maintenance policy and scans |
| `admin-audit` | The [access audit log](../access/audit-log.md); see [Review access changes](../access/review-access-changes.md) |

The agents' own control channel is a WebSocket at `/agents/connect`, not part of this API.

## Endpoints explained

| Page | Endpoints |
|---|---|
| [Query endpoints](rest-api/queries.md) | Submitting, describing and parameterising queries, reading results as JSON, Arrow or Parquet, the result cache, query history, saved queries |
| [Workspace content endpoints](rest-api/workspace.md) | The workspace metadata tree, worksheets, search, semantic models |
| [Dashboard endpoints](rest-api/dashboards.md) | Dashboard files, drafts and publishing, applying a file from git, previews, proposals |
| [Dashboard run endpoint](rest-api/dashboard-runs.md) | Running a dashboard's widgets and streaming their results |
| [Lineage, migration & agent endpoints](rest-api/lineage-and-agents.md) | Lineage graphs and import, catalog storage migrations, per-agent access and monitoring |
| [SQL sessions API](sql-sessions-api.md) | Sessions and statements for dbt, dlt and drivers |

## `PATCH /api/me` {#your-preferences}

Changes your own preferences and returns you, as `GET /api/me` does, with your resolved `permissions`. Only the fields
you send change.

**Requires:** any signed-in user, for themselves.

| Field | Values | Meaning |
|---|---|---|
| `theme` | `light`, `dark`, `system`, or `null` | The app's [colors](../getting-started/navigate-the-app.md#choose-light-or-dark). `system`, the default, follows your operating system; `null` sets it back to `system`. |
| `sidebar` | `expanded`, `collapsed`, `hover`, or `null` | How the [main navigation](../getting-started/navigate-the-app.md) is laid out. `null` means you never chose, so you get the default, `expanded`. |

```bash
curl -s -X PATCH "$DH/api/me" \
  -H "Content-Type: application/json" -H "Authorization: Bearer $DH_TOKEN" \
  -d '{"sidebar": "collapsed"}'
```

```json
{"id": "…", "email": "ana@example.com", "name": "Ana", "role": "user", "theme": "system",
  "sidebar": "collapsed", "auth_provider": "local", "is_active": true, "permissions": [],
  "created_at": "2026-10-19T14:23:12Z"}
```

An unknown value, or a field that is not a preference such as `role`, answers **422**. Your role and whether your
account is active are changed by an admin, at `/api/admin/users/{user_id}`.

**Errors:** `validation_error`. See [Errors](errors.md).

## `POST /api/me/pats` {#your-own-tokens}

Issues you a personal access token.

**Requires:** a signed-in person, through a session cookie, not a bearer token; service accounts cannot.

A signed-in person can issue themselves a token, for a command-line client, without an admin. `dh auth login` does this
for you. The call needs the session cookie:

```bash
curl -s -X POST "$DH/api/me/pats" \
  -H "Content-Type: application/json" -b "session=$SESSION_COOKIE" \
  -d '{"expires_in_days": 90}'
```

```json
{"id": "…", "token": "dh_pat_…", "expires_at": "2027-01-17T09:14:00Z"}
```

- The token acts as you, with your role as it is at each request, so a role change applies to it at once.
- The secret is shown once; DuckHaven stores only its SHA-256 hash.
- `expires_in_days` is required and at most 365. Only an admin-issued service-account token may never expire.
- A bearer token cannot issue tokens: the call answers **403** `session_required`. A token that could mint more tokens
  would outlive its own revocation.
- You may hold 25 live tokens; a 26th answers **409** `too_many_tokens`.
- A service account calling this gets **403** `service_account_tokens_are_managed`: an admin issues its tokens.

Issuing needs a password sign-in, because `dh auth login` is the only client that creates the session cookie for it. On
a deployment that signs in only through an identity provider, ask an admin for a
[service-account token](../access/service-accounts.md).

**Errors:** `session_required`, `too_many_tokens`, `service_account_tokens_are_managed`. See [Errors](errors.md).

### `GET /api/me/pats` and `DELETE /api/me/pats/{pat_id}` {#managing-your-own-tokens}

List your tokens, and revoke one.

**Requires:** any signed-in user, for their own tokens.

Both accept a bearer token as
well as a session, so a client can warn you before its own token expires, and a token can revoke itself.

```bash
curl -s -H "Authorization: Bearer $DH_TOKEN" "$DH/api/me/pats"
```

```json
[{"id": "27ea2ee1-926c-4847-a602-736e9d9f1632", "created_at": "2026-10-19T14:23:12Z",
  "expires_at": "2027-01-17T14:23:12Z", "current": true}]
```

The list never includes the secret, which is not stored. `current` marks the token that made the request, so you can
tell which expiry applies to you. Revoking another user's token answers **404**, so the endpoint does not reveal that
it exists.

**Errors:** only the [general codes](errors.md#general-codes).

## Related

- [Errors](errors.md) — every error code.
- [API versions](api-versions.md) — what each `api_version` changed.
- [Service accounts & tokens](../access/service-accounts.md) — getting a token.
- [SQL support](sql-support.md) — what SQL the API accepts.
