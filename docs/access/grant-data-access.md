---
type: how-to
---

# Grant access to data

Scope a catalog so members see only what you grant, then give one person `reader` on a schema and check what they see.

In an open catalog every member reads and writes everything, whatever their role. A scoped catalog shows each member
only the catalogs, schemas and tables a grant covers. [Scoped access](scoped-access.md) explains the model; this page
walks through it with a catalog `finance` whose `reporting` schema an analyst may read and whose `payroll` schema she
may not.

## Before you begin

- **You need:** the workspace `owner` role, and the person you grant to must already be a
  [member of the workspace](manage-users.md#give-someone-access-to-a-workspace).
- **Applies to:** every catalog kind and every deployment.

## 1. Make the catalog scoped

Create a catalog scoped when its data is sensitive from the start: a catalog created open is readable by every member
until you switch it. A catalog created scoped grants you `writer` on all of it, so you can still see what you made.

=== "Web app"

    - **A new catalog:** in the catalog tree, open **Create** → **Create catalog**, and under **Who can see its data**
      choose **Only what I grant (scoped)**.
    - **An existing catalog:** right-click it in the catalog tree, choose **Permissions…**, and set **Access mode** to
      **Scoped**.

=== "dh CLI"

    ```bash
    dh catalog create finance --access-mode scoped
    ```

    `dh` prints the new catalog, ending with `access_mode  scoped`. For an existing catalog, run
    `dh grant access-mode scoped --catalog finance`.

=== "REST API"

    ```bash
    curl -s -X POST "$DH/api/workspaces/analytics/catalogs" \
      -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
      -d '{"name": "finance", "access_mode": "scoped"}'
    ```

    **201** with the catalog (some fields omitted):

    ```json
    {"name": "finance", "kind": "iceberg_polaris", "access_mode": "scoped", "attached_workspaces": 1}
    ```

    For an existing catalog, `PATCH …/catalogs/finance/access-mode` with `{"access_mode": "scoped"}` answers **200**
    with the mode, its grants and the members you could grant to.

## 2. Grant a tier

A grant gives one person or [service account](service-accounts.md) a tier on a catalog, a schema or a table, and covers
everything beneath it, including tables created later. `metadata` shows names and columns, `reader` adds rows, and
`writer` adds writes and DDL. A grant never lifts someone above their workspace role.

=== "Web app"

    1. Right-click the `reporting` schema in the catalog tree, and choose **Permissions…**.
    2. Under **Grants**, pick the person in **Principal** and `reader` in **Tier**.
    3. Click **Grant**. The grant appears in the list; grants made higher up show under **Inherited**.

=== "dh CLI"

    `--user` takes an email, a name or an id:

    ```bash
    dh grant set --user analyst@example.com --tier reader --schema reporting --catalog finance
    ```

    ```text
    field        value
    id           8d7a6866-8967-4a53-8a83-4886440a7a1f
    user_id      95f900a9-6a34-4112-82c8-590eb976da50
    user_name    Ana Analyst
    schema_name  reporting
    table_name   -
    tier         reader
    created_at   2026-12-11T20:03:14.194993Z
    ```

    `--table` narrows it to one table. Setting a grant that exists changes its tier.

=== "REST API"

    The body takes the person's `user_id`:

    ```bash
    curl -s -X PUT "$DH/api/workspaces/analytics/catalogs/finance/grants" \
      -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
      -d '{"user_id": "95f900a9-6a34-4112-82c8-590eb976da50",
           "schema_name": "reporting", "tier": "reader"}'
    ```

    **201** with the grant:

    ```json
    {
      "id": "757fb22a-84af-47de-a09d-1b8bd2fa8228",
      "user_id": "95f900a9-6a34-4112-82c8-590eb976da50",
      "user_name": "Ana Analyst",
      "schema_name": "reporting",
      "table_name": null,
      "tier": "reader",
      "created_at": "2026-12-11T20:03:25.868081Z"
    }
    ```

    Sending the same grant again answers **200**. `table_name` narrows it to one table.

## 3. Check what they see

`dh grant list --catalog finance` shows every grant on the catalog, including the `writer` grant the catalog's creator
got (`created_at` omitted here):

```text
access mode: scoped
id                                    user_id                               user_name    schema_name  table_name  tier
8d7a6866-8967-4a53-8a83-4886440a7a1f  95f900a9-6a34-4112-82c8-590eb976da50  Ana Analyst  reporting    -           reader
0c212eb3-d5ff-49f9-89ff-8b53a5987ed5  a4ced12e-baa8-43e8-8697-3aec0abf5963  CI Admin     -            -           writer
```

With the analyst's token, a table in `reporting` reads:

```bash
dh sql -q "SELECT customer, amount FROM finance.reporting.invoices ORDER BY invoice_id;"
```

```text
customer  amount
acme      162.25
globex    75.50
initech   310.00
```

A table in `payroll` is refused, as `reporting` was before the grant, and `dh` exits with code 3:

```bash
dh sql -q "SELECT * FROM finance.payroll.salaries;"
```

```text
Error: Not authorized (reader) on finance.payroll.salaries
```

Every grant and access-mode change is recorded in the [access audit log](audit-log.md).

## 4. Revoke a grant

Remove the grant from the **Permissions…** list, run `dh grant remove ⟨grant id⟩ --catalog finance` with an id from
`dh grant list`, or send `DELETE …/catalogs/finance/grants/⟨grant id⟩`. The next query the person runs is checked
without it. Their open [SQL sessions](../querying/sql-sessions.md#pinning-lifetime-and-failure) end, along with any dbt
or dlt job running in one. Lowering a grant's tier does the same. A one-shot query that is already running finishes.

## If it goes wrong

### "Not authorized (reader) on ⟨catalog⟩.⟨schema⟩.⟨table⟩"

The person holds no grant that covers the table, or their workspace role caps the grant below what the statement
needs: a `writer` grant does not let a workspace `reader` write. Grant on the table or a level above it, or raise their
workspace role.

### "Only workspace owners can view or manage permissions."

You are not a workspace `owner`. Ask an owner to make the grant, or to give you the role.

### The person is not in the Principal list

They are not a member of the workspace. [Add them](manage-users.md#give-someone-access-to-a-workspace) first; grants
are only for members.

### A table they should not see still shows in a query result

A view over the table may be granted, and a view shows what its author could read. See
[What is checked, and when](scoped-access.md#what-is-checked-and-when).

## Related

- [Scoped access](scoped-access.md): tiers, what is checked, and how scoped catalogs behave.
- [How access works](how-access-works.md): where grants sit among roles and agent access.
- [Review access changes](review-access-changes.md): who granted what, and when.
- [Permissions](../reference/permissions.md): every role and permission.
