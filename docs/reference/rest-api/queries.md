---
type: reference
---

# Query endpoints

Endpoints that run a query, describe it, read its results as JSON, Arrow or Parquet, list query history and save
queries.

## Queries

### `POST /api/workspaces/{workspace}/queries` {#submitting-a-query}

Submits one statement to run.

**Requires:** any member of the workspace. The statement needs `reader` on each table it reads and `writer` on each
table it writes, which a [workspace role](../permissions.md#workspace-roles) caps; naming an agent needs its `use`
[tier](../../access/agent-access.md), unless it is the workspace's default compute.

Submit without waiting, then poll until the query ends:

```bash
curl -s -X POST "$DH/api/workspaces/analytics/queries" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{"sql": "SELECT count(*) AS order_count FROM sales.analytics.orders;"}'
```

**202** with the query, still `queued` (some fields omitted):

```json
{"id": "15e41737-528a-435b-b39d-4dea336482c7", "status": "queued", "statement_type": "select", "has_result": null}
```

```bash
curl -s -H "Authorization: Bearer $DH_TOKEN" \
  "$DH/api/queries/15e41737-528a-435b-b39d-4dea336482c7?wait_timeout_s=30"
```

**200** once it is `done`:

```json
{
  "id": "15e41737-528a-435b-b39d-4dea336482c7",
  "status": "done",
  "statement_type": "select",
  "row_count": 1,
  "duration_ms": 17,
  "column_schema": [{"name": "order_count", "type": "BIGINT"}],
  "has_result": true,
  "error": null
}
```

Its rows, at `GET /api/queries/15e41737-528a-435b-b39d-4dea336482c7/rows`, are
`[{"order_count": "4"}]`: a `BIGINT` arrives as a string, as [Result values](#result-values) explains.

The body takes:

| Field | Default | Meaning |
|---|---|---|
| `sql` | required | One statement. See [SQL support](../sql-support.md) for what is allowed |
| `id` | chosen by the server | A UUID for the run. Knowing it up front lets you cancel or read the query while this call still waits. Ids are unique across the server, so send a random (version 4) UUID. A refused attempt still spends its id: retry with a new one. An id already in use is a **409** `query_id_conflict` |
| `catalog` | the workspace's default | The catalog that unqualified table names resolve in |
| `schema` | `analytics` | The schema in `catalog` that unqualified table names resolve in. It is never created: a schema that does not exist fails the run. In a scoped catalog you need a grant on the catalog, the schema or a table in it, or the call answers **403** `grant_denied`; grants match the name exactly, so `MARTS` does not use a grant on `marts`. An agent too old to support it answers **422** `agent_incompatible` |
| `agent_id` | the workspace's default compute, else chosen by the server | Run on this agent; you need the `use` tier on it, unless it is the workspace's default |
| `scale_out` | `true` | `false` never adds an agent to the elastic pool for this query. A stopped default compute can still be started. It only restricts the call |
| `timeout_s` | `600` | Cancel the query after this many seconds |
| `wait_timeout_s` | not sent | Hold the response until the query finishes, up to this many seconds (at most 60) |
| `parameters` | – | Values for placeholders; see [Query parameters](#query-parameters) |
| `use_cache` | `true` | `false` always runs the query instead of using the [result cache](#result-cache-fields) |
| `tags` | – | Labels; see [Client and tags](../rest-api.md#client-and-tags) |

Without `wait_timeout_s` the call answers **202** at once with the query, `queued` or `running`. Poll
`GET /api/queries/{query_id}` until `status` is `done`, `failed` or `cancelled`. That `GET` also takes
`wait_timeout_s` as a query parameter, so each poll can wait for the end. With `wait_timeout_s`, the call answers
**200** with the finished query if it ends in time, and **202** otherwise. A query that outlasts the wait keeps running.

`has_result` says whether a finished query has rows to read: `false` for DDL and DML, `null` until the query is done.

Naming an agent that is offline, and that the API cannot start, answers **503** `unavailable` with "Agent not
connected". The attempt is recorded as a failed query, so it appears in history; its id is in `details.query_id`.

With [elastic compute](../../compute/elastic-compute.md) and no agent running, the query is recorded `queued` with a
`null` `agent_id`, and runs once compute starts. You poll it as usual.

When the workspace has a [default compute](../../access/workspaces.md#default-compute) and the call names no agent, the
query runs there, starts it if it is a stopped elastic agent, and otherwise fails with **503** or **422**
`default_compute_unavailable`; the `details` name the agent and give the `reason`. A call with `scale_out: false`, and
every call from the assistant account, answers **503** `no_compute_available` when nothing is running and the workspace
has no default. When too many queries already wait for compute, the call answers **429** or **503** `compute_queue_full`
with a `Retry-After`; see [Work waiting for compute](../../compute/elastic-compute.md#work-waiting-for-compute).

**Errors:** `query_id_conflict`, `sql_not_allowed`, `invalid_parameters`, `grant_denied`, `catalog_read_only`,
`agent_forbidden`, `agent_required`, `unavailable`, `default_compute_unavailable`, `no_compute_available`,
`compute_queue_full`, and when the agent cannot take the query, `agent_incompatible`, `runtime_retired`,
`runtime_unsupported` or `ducklake_format_unsupported`. See [Errors](../errors.md).

### `DELETE /api/queries/{query_id}` {#cancelling-a-query}

Cancels a query that is `queued` or `running`, stops it on the agent, and answers **204**.

**Requires:** any member of the query's workspace, whoever ran it.

A query that has already finished keeps its status and its result; cancelling it changes nothing and still answers
**204**, so a cancel that loses a race with the result is harmless. The reverse holds too: a query that is `cancelled`,
or `failed` because its agent went away, keeps that status even if the agent reports a result afterwards.

**Errors:** only the [general codes](../errors.md#general-codes).

### Query parameters

`POST /api/workspaces/{workspace}/queries` and `POST /api/sql/sessions/{session_id}/statements` take `parameters`:
values for the placeholders in `sql`, as a list or an object. See [Query parameters](../sql-support.md#query-parameters)
for the placeholder styles and typed values. Values that do not fit the placeholders answer **422**
`invalid_parameters`.

### `POST /api/workspaces/{workspace}/queries/describe` {#describing-a-query}

Returns a query's result columns and types without running it, which a driver or BI tool needs before executing.

**Requires:** any member of the workspace, with the `metadata` tier on the tables the statement names: the agent binds
the statement but reads no rows. Naming an agent needs its `use` tier.

```bash
curl -s -X POST "$DH/api/workspaces/analytics/queries/describe" \
  -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
  -d '{"sql": "SELECT customer, sum(amount) AS revenue FROM sales.analytics.orders WHERE amount > ? GROUP BY 1"}'
```

```json
{
  "statement_type": "select",
  "columns": [{"name": "customer", "type": "VARCHAR"}, {"name": "revenue", "type": "DECIMAL(38,2)"}],
  "parameter_names": ["1"]
}
```

- `parameters` is optional. A placeholder without a value is typed as `NULL`, which DuckDB types as `INTEGER` when
  nothing else decides it, so send values when you have them. `parameter_names` lists the placeholders.
- A statement with no result grid, such as `INSERT` or `CREATE`, answers `columns: null` without using an agent.
- Several statements, a `DESCRIBE`, `SHOW`, `SUMMARIZE` or `PRAGMA`, a `PIVOT` without an `IN` list, and a statement
  that does not bind answer **422** `not_describable`. Describing a `PIVOT` needs `reader`, because its columns come
  from the data.
- With no agent running and elastic compute on, the call starts compute and waits up to `wait_timeout_s` (default
  `SQL_SESSION_WAIT_TIMEOUT_S`, 45 seconds). If compute is not up by then it answers **503** `compute_starting` with
  `Retry-After`; the retry lands on the agent that is starting.
- Describes do not appear in history and record no lineage.

**Errors:** `not_describable`, `sql_not_allowed`, `invalid_parameters`, `grant_denied`, `agent_forbidden`,
`agent_required`, `unavailable`, `compute_starting`, `compute_queue_full`, `default_compute_unavailable`,
`no_compute_available`, `upstream_timeout`, and the agent codes above. See [Errors](../errors.md).

### Reading results

| Endpoint | Returns |
|---|---|
| `GET /api/queries/{query_id}/rows` | One page of rows as JSON. `limit` (default 100, at most 1000) and `cursor` |
| `GET /api/queries/{query_id}/result` | The whole result as Arrow or Parquet; see [below](#whole-results-as-arrow-or-parquet) |
| `GET /api/queries/{query_id}/profile` | The query's [profile](../../querying/query-profiles.md) |

**Requires:** any member of the query's workspace, holding the grants that running the query would need.

`/rows` and `/result` answer **409** `Query not done` while the query runs, and **410** `gone` once the result has
been deleted after its retention period. All three answer **403** `grant_denied` when your current grants would not
let you run the query. In a workspace with a
[scoped catalog](../../access/scoped-access.md#opening-a-result-needs-the-same-grants-as-running-its-query), opening a
result is checked like running it, for everyone including the person who ran it. In a workspace without one, any
member can read any result.

`column_schema`, on the query and on each page, gives each column's type as DuckDB spells it, the same string `DESCRIBE`
prints and that you can cast to (`DECIMAL(38,10)`). Precision, scale and nested field types are inside the string. It is
`null` for a statement with no result grid. See [Column types](../../querying/query-execution.md#column-types).

#### Result values

Rows travel from the agent as Parquet, then to the client as JSON, and `column_schema` always reports the query's real
type. A JSON number is a 64-bit float in most readers, so it holds integers exactly only up to 2^53 and no decimal
fraction exactly. Values of these column types therefore arrive as strings or in another encoding:

| Column type | What you receive |
|---|---|
| `DECIMAL(p,s)` | `"1.5000000000"`: every digit, scale kept |
| `BIGINT`, `UBIGINT` | `"9007199254740993"` |
| `HUGEINT`, `UHUGEINT` | `"12345678901234567890123"`. More than 38 digits fails the query; cast to `VARCHAR` for text |
| `BLOB` | Lowercase hex: `"616263"` |
| `BIT` | Bit-string text: `"0101"` |
| `ENUM(…)` | The label: `"e"` |
| `UUID` | The hyphenated string |
| `INTERVAL` | An ISO 8601 duration: `"P3D"` |
| `DATE`, `TIME`, `TIMESTAMP`, `TIMESTAMPTZ` | ISO 8601 strings: `"2026-10-01T10:00:00+00:00"` |

`LIST`, `STRUCT`, `MAP` and `ARRAY` arrive as JSON arrays and objects; a fixed-size `INTEGER[2]` is an ordinary array.
The rule follows the column's type, not the value, so a column always has one JSON shape. It applies inside lists,
structs and maps, in `first_page`, and in table samples. `count(*)` and `sum()` over integers return `BIGINT` or
`HUGEINT`, so their results are strings too. Convert each value by its column's type in `column_schema`: integers to a
type of 64 bits or more (`BigInt` in JavaScript), decimals to a decimal type. Or read the result as Arrow, which keeps
every type.

### `GET /api/queries/{query_id}/result` {#whole-results-as-arrow-or-parquet}

Returns a finished query's entire result in one response, in a columnar format.

**Requires:** any member of the query's workspace, holding the grants that running the query would need.

| `format` | Media type | What you get |
|---|---|---|
| `arrow` (default) | `application/vnd.apache.arrow.stream` | An [Arrow IPC stream](https://arrow.apache.org/docs/format/Columnar.html#ipc-streaming-format) |
| `parquet` | `application/vnd.apache.parquet` | The result file the agent wrote, byte for byte |

Use it for anything larger than a page or two, and wherever exact values matter: every value keeps its type, with no
strings to convert. In Python:

```python
import httpx
import pyarrow as pa

resp = httpx.get(
    f"{base}/api/queries/{query_id}/result", headers={"Authorization": f"Bearer {token}"}
)
table = pa.ipc.open_stream(resp.content).read_all()
```

- It answers like `/rows`, and **204** for a statement with no result grid.
- Errors are decided before the body starts, so a response that begins with **200** is a whole result.
- `HUGEINT` and `UHUGEINT` columns arrive as `DECIMAL(38,0)`, because Parquet has no 128-bit integer. `column_schema`
  still names the real type.
- An `INTERVAL` column arrives in Arrow as Parquet's raw 12-byte interval (months, days, milliseconds), because no Arrow
  type maps it without loss.

**Errors:** `grant_denied`; `conflict` (**409**) while the query runs; `gone` (**410**) once its result is deleted.

### Result cache fields

A query can be answered from the [result cache](../../querying/result-cache.md) instead of running. `use_cache: false`
opts out on a query, a session statement, or a whole session when sent to `POST …/sql/sessions`. A workspace owner turns
the cache off for a workspace with `result_cache_enabled` on `PATCH /api/workspaces/{workspace}`. The same call sets
`default_agent_id`, the workspace's [default compute](../../access/workspaces.md#default-compute); `null` clears it. The
workspace shows it as `default_agent_id` and `default_agent` (`id`, `name`, `provider`, `lifecycle`, `status`) to every
member. It also sets `timezone`, an IANA name such as `Europe/London`, which is the
[time zone](../../access/workspaces.md#time-zone) semantic time windows resolve in; it is `UTC` until set, and cannot be
`null`.

| Field | Meaning |
|---|---|
| `cache_status` | `hit`: answered from an earlier run, nothing executed. `miss`: executed and offered to the cache. `bypass`: the cache was off or could not decide in time. `ineligible`: the query can never be cached. `null`: the cache did not look |
| `cache_detail` | The reason, when there is one: a slug such as `volatile_function`, `opted_out` or `changed_during_run` |
| `result_source_query_id` | For a hit, the run whose result was served. `/rows` and `/profile` of the hit answer with that run's rows and profile |

A hit is created already `done` and has a `null` `agent_id`, because no agent ran it.

### `GET /api/workspaces/{workspace}/queries` {#query-history}

Lists runs, newest first, as a [page](../rest-api.md#pagination). It has the fullest filter set in the API.

**Requires:** any member of the workspace for their own workspace's runs. Another person's `user_id`, and
`all_workspaces`, need the `queries:admin` permission.

| Parameter | Type | Meaning |
|---|---|---|
| `q` | string | Case-insensitive substring of the SQL. `%` and `_` match literally |
| `query_id` | string | A full query id, or its first characters |
| `since`, `until` | ISO 8601 | Bounds on `started_at` |
| `status` | repeatable | `queued`, `running`, `done`, `failed`, `cancelled` |
| `statement_type` | repeatable | `select`, `insert`, `update`, `delete`, `merge`, `copy`, `create`, `alter`, `drop`, `describe`, `other` |
| `slower_than_ms` | integer | Runs that took longer than this |
| `sort` | `started_at` or `duration` | Default `started_at` |
| `dir` | `asc` or `desc` | Default `desc` |
| `origin`, `session_id`, `agent_id` | | A kind of run, one SQL session, or one agent |
| `user_id`, `all_workspaces` | | Another person's runs, or every workspace's |
| `cursor`, `limit` | | Paging; `limit` 1–1000, default 100 |

- **Duration** is the agent's execution time when it reported one, and otherwise `finished_at - started_at`, so failed
  runs count. Unfinished runs have none: `slower_than_ms` leaves them out, and `sort=duration` puts them last in both
  directions.
- **`statement_type`** `null` means the statement did not parse; `other` means it parsed and nothing more specific fit.
  Rows with `null` are left out only when you filter by `statement_type`.
- **A cursor belongs to its sort.** Reusing one after changing `sort` is a **422**.
- Runs that DuckHaven makes for samples, metadata and maintenance are never listed.

**Errors:** `forbidden` for another person's runs without `queries:admin`; `unprocessable_content` for a malformed
cursor, a cursor reused after changing `sort`, or an unknown `status` or `statement_type`.

## SQL sessions

A [SQL session](../../querying/sql-sessions.md) holds a connection on one agent between statements, for dbt, dlt and
other drivers. Its endpoints, the waits for compute and for each statement, the first page of rows, Arrow results and
staged files are in the [SQL sessions API](../sql-sessions-api.md).

## Saved queries

### `POST /api/workspaces/{workspace}/saved-queries` {#saving-a-query}

Saves SQL under a name. Names are unique per workspace, ignoring case.

**Requires:** `writer` or `owner` in the workspace; a `default_agent_id` needs that agent's `use` tier.

`on_conflict` decides what happens when the name is taken:

- `replace` (the default) replaces that query's name, SQL and default agent, and answers **200**. A `default_agent_id`
  left out clears the query's default agent. A new name answers **201**.
- `error` answers **409** `saved_query_exists`, with the existing query's `id` and `name` in `details`, so a client can
  ask before overwriting a query others rely on.

Saved queries carry `created_by`, `updated_by` and `updated_at`. Changing the SQL or the default agent makes you the
`updated_by`, and a [scheduled run](../../querying/schedule-queries.md#whose-data-grants-a-run-uses) uses
`updated_by`'s data grants.

**Errors:** `saved_query_exists`, `agent_forbidden`.

### `PATCH /api/workspaces/{workspace}/saved-queries/{saved_query_id}` {#editing-a-saved-query}

Edits or renames a saved query. Only the fields you send change.

**Requires:** `writer` or `owner` in the workspace; a new `default_agent_id` needs that agent's `use` tier.

**Errors:** `saved_query_exists` when renaming onto a taken name, `agent_forbidden`.

## Related

- [REST API](../rest-api.md): authentication, pagination and the conventions every endpoint follows.
- [SQL sessions API](../sql-sessions-api.md): statements on a held connection.
- [Query execution](../../querying/query-execution.md): what happens to a query after you submit it.
- [Errors](../errors.md): every error code.
