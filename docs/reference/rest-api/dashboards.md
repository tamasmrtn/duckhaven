---
type: reference
---

# Dashboard endpoints

Endpoints that store dashboard files, edit and publish drafts, apply a file from git, preview a file and propose
changes.

## Dashboards

Store [dashboard files](../dashboard-spec.md), edit drafts and publish them. A dashboard has a published file, which
every workspace member sees, and a draft, which writers edit. Saving replaces the draft; publishing makes it the
published file and keeps the old one as a revision.

| Method and path | Requires | Purpose |
|---|---|---|
| `GET …/dashboards` | Any member | The dashboards, by name, as a [page](../rest-api.md#pagination). Optional `status`, `source`, `source_id`, `q`, and `uses` |
| `POST …/dashboards` | `writer` | Create one, as a draft, from its file (**201**) |
| `GET …/dashboards/{dashboard}` | Any member; `writer` for the draft | One dashboard and its published file. `?draft=true` shows the draft instead |
| `PATCH …/dashboards/{dashboard}` | `writer` | Save the draft, with `base_version` |
| `DELETE …/dashboards/{dashboard}` | `owner` | Delete it with its revisions (**204**) |
| `DELETE …/dashboards/{dashboard}/draft` | `writer` | Discard the draft (**204**). A dashboard never published is a **409** `dashboard_unpublished`: delete it instead |
| `POST …/dashboards/{dashboard}/publish` | `owner` | Publish the draft, with `base_version` and an optional `message` |
| `GET …/dashboards/{dashboard}/source` | Any member; `writer` for the draft | The file as YAML. `?draft=true` for the draft |
| `PUT …/dashboards/{dashboard}/source` | `writer`; `owner` to publish or adopt | [Apply a file from git](#applying-a-file-from-git), creating the dashboard if need be (**201**) |
| `DELETE …/dashboards/{dashboard}/source` | `owner` | [Detach it from git](#detaching-a-dashboard-from-git) (**204**) |
| `GET …/dashboards/{dashboard}/revisions` | Any member | Every publish, newest first, as a page |
| `GET …/dashboards/{dashboard}/revisions/{revision}` | Any member | One revision and its file, numbered from 1 |
| `POST …/dashboards/{dashboard}/run` | Any member; `writer` for the draft | [Run it](dashboard-runs.md#running-a-dashboard) as you, streaming each widget's data |
| `POST …/dashboard-validations` | `writer` | Check a file the way publishing does, and store nothing |
| `POST …/dashboard-previews` | `writer` | [Hold a file to try out](#previewing-a-dashboard-file) without saving it (**201**) |
| `GET …/dashboard-previews/{dashboard_preview_id}` | `writer`, its maker | Your preview and its file |
| `PUT …/dashboard-previews/{dashboard_preview_id}` | `writer`, its maker | Replace your preview's file |
| `POST …/dashboard-previews/{dashboard_preview_id}/run` | `writer`, its maker | Run your preview as you, as a dashboard runs |
| `POST …/dashboard-proposals` | `writer` | [Propose changes](#proposing-changes-to-a-dashboard) to a dashboard, to accept or discard (**201**) |
| `GET …/dashboard-proposals/{dashboard_proposal_id}` | `writer`, its maker | Your proposal, what it changes, and the file it makes |
| `POST …/dashboard-proposals/{dashboard_proposal_id}/accept` | `writer`, its maker | [Save your proposal's file](#accepting-a-proposal) as the dashboard's draft |
| `DELETE …/dashboard-proposals/{dashboard_proposal_id}` | `writer`, its maker | [Discard your proposal](#discarding-a-proposal) (**204**) |

`…` stands for `/api/workspaces/{workspace}`.

Send a file as exactly one of `spec`, the file as JSON, or `source_text`, the file as YAML. YAML is kept as written,
comments included, and `GET …/source` returns it unchanged. A file sent as JSON comes back from `…/source` as YAML that
loads to the same dashboard.

A file is checked twice:

- **On every save.** The file must match the [format](../dashboard-spec.md): its shape, its `$name` references, and its
  limits. A file that does not is a **422** `invalid_dashboard`, with every problem under `details.diagnostics`, each
  with a `path`, a `line` and `col` when it was YAML, a `message` and a `hint`. Warnings, such as an unused parameter,
  come back in `warnings` and do not stop the save.
- **On publish, as the publisher.** Every model the file reads is published and visible to you, every dimension
  parameter names a real dimension, every query widget compiles, and every SQL widget is one `SELECT`. A draft may
  fail these, so you can save work in progress; publishing it is a **422** `invalid_dashboard` until it passes.
  `POST …/dashboard-validations` runs both checks and answers `valid`, `errors`, `warnings` and `refs`.

SQL widgets are not checked against grants on publish. Each viewer's grants apply when the widget runs.

Each dashboard has a `version`, which every change increases. `PATCH` and `…/publish` take the `version` you read as
`base_version`. If the dashboard changed since, the answer is **409** `dashboard_conflict`, with the current draft under
`details.current`.

A response's `spec` is the published file, or the draft when `draft` is `true`. A dashboard never published shows its
draft, and is invisible to readers: they get **404**, as for a dashboard that does not exist. `refs` lists the models,
metrics, dimensions and tables the file reads, and `GET …/dashboards?uses=orders` or `?uses=orders.revenue` finds the
dashboards that read a model, or one of its metrics or dimensions. `updated_via` says how the last change arrived:
`ui` from the web app, `cli` from `dh`, `assistant` when you accept the assistant's proposal, `mcp` from an agent
through the [MCP server](../../ai/mcp-server.md#dashboards), and `rest` from any other client. `client` is the client's
name and version from its `User-Agent`, or the agent's client over MCP, and `updated_by_name` names the person who
made the change. Drafts saved over MCP are limited per person, and a save past a limit is **429**
`draft_quota_exceeded`.

A file's `name` is the dashboard's name, unique in the workspace. Saving a new `name` renames a dashboard never
published at once, and a published one when it is next published. A taken name is **409** `dashboard_name_taken`.
The old name keeps working in every path until another dashboard takes it.

A dashboard managed in git (`managed: true`) is changed only by [applying its file](#applying-a-file-from-git). Every
other write answers **409** `managed_dashboard`.

**Errors:** `invalid_dashboard`, `dashboard_conflict`, `dashboard_name_taken`, `managed_dashboard`,
`dashboard_unpublished`, `draft_quota_exceeded`. See [Errors](../errors.md).

### `PUT /api/workspaces/{workspace}/dashboards/{dashboard}/source` {#applying-a-file-from-git}

Applies a dashboard file from git.

**Requires:** `writer` in the workspace; `owner` to `publish` or `adopt`, except on a dry run.

It takes the dashboard file as the request body, byte for byte as it is in git, and
keeps it that way, comments included. It creates the dashboard, or replaces its file, and the dashboard is then managed
in git. [Manage dashboards in git](../../querying/manage-dashboards-in-git.md) sets this up in CI.

For this file, `sales-overview.dashboard.yml`:

```yaml
version: 1
name: sales-overview
title: Sales overview

rows:
  - widgets:
      - id: revenue_by_customer
        type: table
        title: Revenue by customer
        sql: SELECT customer, sum(amount) AS revenue FROM sales.analytics.orders GROUP BY 1 ORDER BY 2 DESC;
```

```bash
curl -s -X PUT -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/yaml" \
  --data-binary @sales-overview.dashboard.yml \
  "$DH/api/workspaces/analytics/dashboards/sales-overview/source?publish=true&source_id=acme/bi"
```

**201**, as the dashboard did not exist (the `dashboard` object omitted):

```json
{
  "dry_run": false,
  "action": "create",
  "name": "sales-overview",
  "renamed_from": null,
  "adopted": false,
  "published": true,
  "current_hash": null,
  "spec_hash": "d8d39c7c2c3278e1ef2d4385acf9dbe900a884a614ea46c0ac65763f931add7a",
  "changes": [{"path": "widgets.revenue_by_customer", "change": "added"}],
  "warnings": []
}
```

Every query parameter is optional:

| Parameter | What it does |
|---|---|
| `publish` | Publish the file, after the checks a [publish](#dashboards) makes. Without it the file becomes the draft, and readers keep the published file. Needs `owner`, except on a dry run |
| `dry_run` | Make every check the apply makes, and answer the same way, without changing anything |
| `source_id` | Where the file lives, such as `acme/bi` for a repository. Kept when left out |
| `source_ref` | The commit the file comes from, such as `$GITHUB_SHA` |
| `expected_hash` | The `spec_hash` the dashboard's newest file must have: the draft, or the published file when there is no draft. A dry run's `current_hash` is that hash |
| `force` | Apply even when `expected_hash` or `source_id` does not match |
| `adopt` | Manage a dashboard made in DuckHaven from this file. Needs `owner`, except on a dry run |

The answer says what the apply did, or would do on a dry run:

- `action` is `create`, `update` or `unchanged`. A file the same as the dashboard's, byte for byte, changes nothing,
  not even `source_ref`.
- `changes` lists what changes, each a `path` and a `change` (`added`, `removed` or `changed`). A path is a top-level
  key such as `title`, `parameters.<name>`, `tabs.<id>`, `widgets.<id>`, `layout` when widgets or tabs move, or
  `source_text` when only the YAML's text changes, such as a comment. With `publish` it compares with the published
  file, which readers see; otherwise with the newest file.
- `name` is the dashboard's name once applied, and `renamed_from` its old name when this apply renames it.
- `published` and `adopted` say whether the apply publishes the file, and whether it took over a dashboard made in
  DuckHaven.
- `current_hash` is the newest file's `spec_hash` before the apply, and `spec_hash` the applied file's.
- `warnings` are the file's warnings, and `dashboard` the dashboard once applied: null on a dry run.

The path names the dashboard. One that does not exist is created under the file's `name`, which must match it, with
**201**. A file with a new `name` renames the dashboard when it is published, as a draft saved in DuckHaven does, and
the old name keeps working.

The apply is refused, and nothing changes, when:

- the file is not valid, or with `publish`, cannot be published: **422** `invalid_dashboard`, with every problem and
  its line under `details.diagnostics`
- a dashboard of that name was made in DuckHaven and `adopt` is not set: **409** `dashboard_name_taken`
- the newest file's hash is not `expected_hash`, or the dashboard is applied from another `source_id`, and `force`
  is not set: **409** `source_changed`, with the hash under `details.current_hash`

A dashboard managed in git also has `source_id`, `source_ref`, and `source_hash`, the sha256 of the file's bytes as
`sha256sum` prints it. Compare that with the file in git to check the server has the file you expect.

**Errors:** `invalid_dashboard`, `dashboard_name_taken`, `source_changed`. See [Errors](../errors.md).

### `DELETE /api/workspaces/{workspace}/dashboards/{dashboard}/source` {#detaching-a-dashboard-from-git}

Detaches the dashboard from git.

**Requires:** `owner` in the workspace.

It keeps its files, draft and revisions, and
forgets `source_id`, `source_ref` and `source_hash`, so writers can edit its draft in DuckHaven again. A dashboard not
managed in git is left as it is.

**Errors:** only the [general codes](../errors.md#general-codes).

### `POST /api/workspaces/{workspace}/dashboard-previews` {#previewing-a-dashboard-file}

Holds a dashboard file you are trying out, so a page can run it before it is saved anywhere.

**Requires:** `writer` in the workspace. Only the person who made a preview can read, replace or run it.

A preview holds a dashboard file you are trying out, so a page can run it before it is saved anywhere. Create one with
`POST …/dashboard-previews`, sending the file as for `POST …/dashboards`, and replace its file with
`PUT …/dashboard-previews/{dashboard_preview_id}` as it changes, for example each time an editor or a watched file
does. The response has the preview's `id`, its `spec` and `source_text`, a `spec_hash` that changes whenever the file
does, its `warnings`, and `expires_at`. A file that is not valid is a **422** `invalid_dashboard`, and the preview
keeps the file it had.

`POST …/dashboard-previews/{dashboard_preview_id}/run` runs the file as you and streams the same events as [running a
dashboard](dashboard-runs.md#running-a-dashboard). It takes the same body, except `draft`. The `start` event's
`dashboard` has the file's `name`, a `version` of `null`, and the preview's id as `preview`; for a stored dashboard
`preview` is `null`. Each query is recorded in History with origin `dashboard`, tagged `dashboard.preview`. SQL that
could not be published, such as a statement that writes, is not run: its widget or parameter event has the state
`error`.

A preview the assistant makes for you is yours, not the assistant's. To anyone but its maker a preview is a **404**, as
is a preview that does not exist. A preview expires two hours after it was last changed or run, and is then a **404**
too.

The web app shows a preview at `/{workspace}/dashboard-previews/{dashboard_preview_id}`, a page that reads the preview
every two seconds and runs its file again whenever `spec_hash` changes. Reading a preview does not extend it.

**Errors:** `invalid_dashboard`; running it, as for [running a dashboard](dashboard-runs.md#running-a-dashboard). See
[Errors](../errors.md).

### `POST /api/workspaces/{workspace}/dashboard-proposals` {#proposing-changes-to-a-dashboard}

Proposes changes to a dashboard, to accept or discard.

**Requires:** `writer` in the workspace. Only the person who made a proposal can read or decide it.

A proposal holds changes to a dashboard for one person to accept as its draft or discard. The
[assistant](../../ai/assistant.md#dashboards-and-charts) makes them; nothing changes until they are accepted.
`POST …/dashboard-proposals` takes the dashboard's `name` as `dashboard`, a one-sentence `summary`, and up to 40
`operations`, applied in order to the dashboard's newest file, its draft when it has one:

| `op` | Fields | What it does |
|---|---|---|
| `set_metadata` | `title`, `description`, `labels` | Changes the fields it names |
| `add_widget` | `widget`, `tab`, `row`, `position` | Adds a widget before `position` in row `row`, from 0, or at the end of it. Without `row`, or with the row after the last, in a row of its own at the end. A dashboard with tabs needs `tab`, and rows count within it |
| `update_widget` | `id`, `widget` | Replaces the widget, keeping its `id` |
| `move_widget` | `id`, `tab`, `row`, `position` | Moves the widget, as `add_widget` places one. Without `tab` it stays on its tab |
| `remove_widget` | `id` | Removes the widget. A row or tab left empty goes with it |
| `add_tab` | `id`, `title`, `position`, `existing_title` | Adds an empty [tab](../dashboard-spec.md#tabs), for `add_widget` or `move_widget` to fill. A dashboard without tabs moves its rows into a first tab, titled `existing_title` |
| `update_tab` | `id`, `title` | Renames the tab |
| `move_tab` | `id`, `position` | Moves the tab to that index among the tabs |
| `remove_tab` | `id` | Removes the tab and its widgets |
| `add_parameter`, `update_parameter` | `name`, `parameter` | Adds or replaces a [parameter](../dashboard-spec.md) |
| `remove_parameter` | `name` | Removes the parameter |

An operation that cannot apply, such as one naming a widget the dashboard does not have, is a **422**
`invalid_proposal`: the message names the operation, and `details.operation` is its index, from 0. Operations that
change nothing are refused the same way. The file they make is checked as publishing checks one, and a problem it adds
is a **422** `invalid_dashboard` with every problem under `details.diagnostics`. A problem the dashboard had already
does not stop a proposal.

The response has the proposal's `id`, its `status`, the `changes` it makes, as an apply's plan lists them, the
`base_version` and `base_hash` it was made against, and the file it makes, as `result_spec` and as canonical YAML in
`result_source`. `status` is `pending`, `accepted`, `discarded`, `stale` once the dashboard's `version` is not
`base_version`, or `expired` a day after it was made. `managed` says the dashboard is managed in git.

A proposal the assistant makes belongs to the person it acted for, so the assistant cannot read, accept or discard
it. Expired proposals are deleted when the next proposal is made.

The web app shows a proposal at `/{workspace}/dashboard-proposals/{dashboard_proposal_id}`, a page that runs its file
as you before you decide.

**Errors:** `invalid_proposal`, `invalid_dashboard`. See [Errors](../errors.md).

### `POST /api/workspaces/{workspace}/dashboard-proposals/{dashboard_proposal_id}/accept` {#accepting-a-proposal}

Saves the proposal's file as the dashboard's draft.

**Requires:** `writer` in the workspace, and to be the proposal's maker.

It saves `result_source` as the draft and answers with the dashboard, as `?draft=true` reads it, with `updated_via` set
to `assistant`. It is refused when the proposal cannot be accepted:

- **409** `proposal_decided` when it was accepted or discarded already.
- **410** `proposal_expired` a day after it was made.
- **409** `managed_dashboard` for a dashboard managed in git.
- **409** `proposal_stale` when the dashboard changed after it was made, with the current draft under
  `details.current`, so a newer edit is never overwritten.

**Errors:** `proposal_decided`, `proposal_expired`, `managed_dashboard`, `proposal_stale`, `dashboard_name_taken`. See
[Errors](../errors.md).

### `DELETE /api/workspaces/{workspace}/dashboard-proposals/{dashboard_proposal_id}` {#discarding-a-proposal}

Discards a proposal; discarding it again changes nothing.

**Requires:** `writer` in the workspace, and to be the proposal's maker.

One already accepted is a **409** `proposal_decided`. To anyone but its maker a proposal is a **404**.

**Errors:** `proposal_decided`. See [Errors](../errors.md).

## Related

- [Dashboard run endpoint](dashboard-runs.md): run a dashboard's widgets and stream their results.
- [Dashboard files](../dashboard-spec.md): the file format these endpoints store.
- [Manage dashboards in git](../../querying/manage-dashboards-in-git.md): apply files from CI.
- [Errors](../errors.md): every error code.
