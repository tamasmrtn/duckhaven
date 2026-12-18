---
type: reference
---

# API versions

`GET /api/version` reports `api_version`, an integer that changes only when a change breaks existing API clients.

This page lists each version, what changed on the wire, and which client releases read it. Read it before you upgrade
a server that scripts, dbt, dlt or BI tools talk to. Features that only add optional fields keep the version; they are
listed under [Additions that keep the version](#additions-that-keep-the-version).

## Check the version

The endpoint needs no credentials:

```bash
curl -s "$DH/api/version"
```

```json
{"version": "0.0.0-dev", "api_version": 5, "features": ["query_schema"]}
```

| Field | Meaning |
|---|---|
| `version` | The release the server was built from, such as `0.8.0`. A local build reports `0.0.0-dev`. Quote it in bug reports. |
| `api_version` | The contract version. A client checks this to decide how to read responses. |
| `features` | Optional additions that an older server would silently ignore rather than refuse. A client checks for one before relying on it. A server without the field has none of them. |

A server that answers **404** predates the endpoint (v0.4.0 and older). Treat it as older than `api_version` 1.

## What changes the version

`api_version` changes when a request or response that worked before stops working the same way: a URL moves, a request
or response body changes shape, or a status code changes. New endpoints and new optional fields do not change it, and
neither do schema-only changes such as a renamed path parameter or a new `operation_id`, which leave every request
byte-identical.

There is no `/v1/` path prefix. One server serves one version, and `GET /api/version` is how a client finds out which.

## Versions

| `api_version` | Servers |
|---|---|
| 5 | The `:latest` image |
| 4 | v0.11.0 and later releases |
| 3 | v0.9.0 – v0.10.0 |
| 2 | v0.8.0 |
| 1 | v0.5.0 – v0.7.0 |

### `api_version` 5: the control plane starts every agent

DuckHaven starts and stops every agent itself, so nothing outside it mints a token for an agent to register with.

| Request | `api_version` 4 | `api_version` 5 |
|---|---|---|
| `POST /api/admin/agents/bootstrap` | **201** with a single-use bootstrap token | **405**; create compute with `POST /api/admin/agents/elastic` |
| `GET /api/admin/agents/compute-options` | carries `enabled` | no `enabled`: compute can always be created |
| A query, describe or SQL session with no agent named, none connected and no default compute | **422** `agent_required` when elastic compute was off | starts an agent; with `scale_out: false`, **503** `no_compute_available` |
| A table sample, recount, stats refresh, maintenance apply or DuckLake DDL with no agent connected | **503** `unavailable`; DuckLake DDL **502** `upstream_error` | **503** `no_compute_available` |
| `POST /api/catalogs/{catalog_id}/exports` with no agent connected | **202**; the export then fails | **503** `no_compute_available`, and no export starts |

Every agent object's `provider` and `lifecycle` are always set. `dh admin agent bootstrap` calls the removed endpoint
and fails with its 405. An agent registering with a bootstrap token that belongs to no agent record is
refused with close code 1008.

### `api_version` 4: creating a workspace needs `workspaces:create`

`POST /api/workspaces` returns **403** for an account whose global role is `user`, and for a
[token](../access/service-accounts.md) acting for one. Version 3 let any signed-in account create a workspace and
become its owner. Only the `admin` role holds `workspaces:create`. A refusal is recorded as
[`authz.permission_denied`](audit-events.md). Startup grants `workspaces:create` to `admin`, so the upgrade runs no
migration.

- Workspaces that a `user` account created before the upgrade are kept, with their owners.
- A client that never calls `POST /api/workspaces` is unaffected, so it needs no upgrade for this version.
- A script that creates workspaces as a `user` account must run as an account with the `admin` role, or stop creating
  workspaces.
- To list the owners of those workspaces, run this from an admin's SQL session:

```sql
SELECT o.workspace_slug, o.principal_email
FROM duckhaven.access.grants o
JOIN duckhaven.access.grants r ON r.kind = 'global_role' AND r.principal_id = o.principal_id
WHERE o.kind = 'workspace_member' AND o.level = 'owner' AND r.level = 'user';
```

### `api_version` 3: exact numbers are strings

Result values that a JSON number cannot hold exactly arrive as strings. A JSON number is a 64-bit float in most
readers, every browser included: it holds integers exactly only up to 2^53, and no decimal fraction exactly.

| Column type | `api_version` 2 | `api_version` 3 |
|---|---|---|
| `DECIMAL(p,s)` | `12.5` (a float) | `"12.50"` (every digit, scale kept) |
| `BIGINT`, `UBIGINT` | `9007199254740992` (rounded past 2^53) | `"9007199254740993"` |
| `HUGEINT`, `UHUGEINT` | a float | `"12345678901234567890123"` |

The rule follows the column's type, not the value, everywhere rows appear: `GET /api/queries/{query_id}/rows`, a SQL
statement's `first_page`, and table samples. It applies inside lists, structs and maps too. `count(*)` and `sum()` over
integers return `BIGINT` or `HUGEINT`, so their results are strings. See
[Result values](rest-api/queries.md#result-values) for how to read them.

**Upgrade the clients first.** `duckhaven-sql-connector` 0.8.0 reads versions 2 and 3 the same way, so upgrade it
before the server. `dbt-duckhaven` and `dlt-duckhaven` read results through it:

```bash
pip install --upgrade "duckhaven-sql-connector>=0.8.0"
```

`dh` 0.4.0 prints these values the same way in table and CSV output. With `--format json` they stay strings, so scripts
that read `dh` JSON must convert them. Your own code should convert each value by its column's type in `column_schema`:
integers to a type that holds 64 bits or more (`BigInt` in JavaScript), decimals to a decimal type.

### `api_version` 2: one error shape, paged collections, moved routes

**Errors.** Every error body became the [error envelope](errors.md), `{"error", "message", "details"}`. Version 1 sent
`{"detail": "…"}`, or `{"detail": {"error": …, "detail": …}}` where it carried a code. Codes kept their names.

**Paged collections.** These returned a bare array and return a [page](rest-api.md#pagination),
`{"items": […], "cursor": …, "has_more": …}`:

- `GET /api/admin/users` and `GET /api/admin/service-accounts`
- `GET /api/maintenance/recommendations`
- `GET /api/workspaces/{workspace}/saved-queries`
- `GET /api/workspaces/{workspace}/sql/sessions` and `GET /api/sql/sessions/{session_id}/statements`
- `GET /api/workspaces/{workspace}/schedule-runs` and `GET /api/workspaces/{workspace}/schedules/{schedule_id}/runs`
- `GET /api/workspaces/{workspace}/assistant/conversations`
- `GET /api/catalogs/{catalog_id}/migrations`

**Moved routes.**

| Version 1 | Version 2 |
|---|---|
| `POST /api/workspaces/{workspace}/catalogs/attach` with `{"catalog_id": …}` | `PUT /api/workspaces/{workspace}/catalogs/{catalog}` with `{"make_default": …}`: **201** the first time, **200** after |
| `POST /api/admin/service-accounts/{id}/pat` | `POST /api/admin/service-accounts/{service_account_id}/pats` |
| `DELETE /api/admin/service-accounts/{id}/pat/{pat_id}` | `DELETE /api/admin/service-accounts/{service_account_id}/pats/{pat_id}` |
| `POST /api/workspaces/{workspace}/schemas/refresh-stats` | `POST /api/workspaces/{workspace}/catalogs/{catalog}/refresh-stats` |
| `/api/workspaces/{workspace}/schemas/…` (the default catalog) | `/api/workspaces/{workspace}/catalogs/{catalog}/schemas/…` |

For the last row, `GET /api/workspaces/{workspace}/catalogs` marks the default catalog with `is_default`.

**Status codes.**

- `POST /api/setup/admin`, `POST /api/admin/agents/bootstrap` and `POST /api/sql/sessions/{session_id}/staging-files`
  return **201**. Version 5 removes the bootstrap endpoint.
- The two grant upserts return **201** on create and **200** on replace.
- `POST …/saved-queries` returns **200** when it replaces a query of the same name.
- `POST …/sql/sessions` returns **202** with `on_wait_timeout=continue` while compute starts.
- `POST …/statements` returns **200** when the statement finished within its wait.

**Search and filters.**

- Both search endpoints return `items`; `GET …/semantic/search` called it `hits`. `q` is required.
- `GET /api/maintenance/recommendations` returns every state unless you send `status`; version 1 defaulted to `open`.
- `status` is repeatable everywhere, including on semantic models.

**New error codes.** `stale_cursor` (**422**) when the row a cursor names was deleted, and `bad_request` for any 4xx
the API does not name, such as a **405**, which version 1 reported as `internal_error`.

## Additions that keep the version

These request fields are optional. A server without them ignores the field, so a client can send it to any server:

| Field | On | Effect |
|---|---|---|
| `wait_timeout_s` | `POST …/queries`, `GET /api/queries/{query_id}` | Hold the response until the query finishes |
| `wait_timeout_s`, `on_wait_timeout` | `POST …/sql/sessions` | [Wait for compute](sql-sessions-api.md#waiting-for-compute) |
| `wait_timeout_s`, `first_page_limit`, `inline_format` | `POST …/statements` | [One-call statements](sql-sessions-api.md#waiting-for-a-statement) |
| `parameters` | `POST …/queries`, `POST …/statements` | [Placeholders](rest-api/queries.md#query-parameters). A server without it fails the statement for missing values |
| `tags` | `POST …/queries`, `POST …/statements` | [Labels on the run](rest-api.md#client-and-tags) |
| `use_cache` | `POST …/queries`, sessions, statements | Skip the [result cache](rest-api/queries.md#result-cache-fields) |
| `id` | `POST …/queries`, `POST …/statements` | [Choose the run's id](rest-api/queries.md#submitting-a-query). A server without it picks its own, so use the `id` in the response |
| `schema` | `POST …/queries` | [Resolve unqualified names in that schema](rest-api/queries.md#submitting-a-query). A server without it resolves them in `analytics`, so send it only when `features` lists `query_schema` |

A **202** from `POST …/sql/sessions`, or a **200** from `POST …/queries`, is itself the sign that the server supports
the matching field.

## Related

- [REST API](rest-api.md): the conventions and endpoints.
- [Errors](errors.md): every error code.
- [Update DuckHaven](../deployment/updating.md): upgrading the server.
