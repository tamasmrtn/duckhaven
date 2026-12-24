---
type: how-to
---

# Manage users & access

Add people to DuckHaven, give them a global role, and give them a role in the workspaces they work in.

These are the first two of DuckHaven's [four access layers](how-access-works.md). Narrower access inside a catalog is
covered by [Scoped access](scoped-access.md), and reserving compute by [Agent access](agent-access.md).

## Before you begin

- **You need:** the `users:manage` permission, which the `admin` role holds. A workspace `owner` without it can add new
  members to their own workspace, but cannot change or remove a membership.
- **Applies to:** local accounts and accounts from single sign-on or LDAP alike. The first admin is created during
  [installation](../getting-started/quickstart.md#2-create-the-first-admin).

## Add a user

People who sign in through [single sign-on](connect-idp.md) or [LDAP](connect-ldap.md) get an account automatically the
first time they sign in; skip to [giving them a workspace](#give-someone-access-to-a-workspace). For a local account:

=== "Web app"

    1. Open **Admin** → **Users** → **New user**.
    2. Enter their **Email**, **Name** and a **Temporary password**, and choose a **Role**: `user` for everyone who
       does not administer DuckHaven, `admin` for those who do.
    3. Click **Create user**, and send them the password through a channel you trust.

=== "dh CLI"

    `dh` prompts for the password unless you pass `--password`:

    ```bash
    dh admin user create analyst@example.com --name "Ana Analyst" --role user
    ```

    ```text
    field          value
    id             95f900a9-6a34-4112-82c8-590eb976da50
    email          analyst@example.com
    name           Ana Analyst
    role           user
    theme          system
    sidebar        -
    auth_provider  local
    is_active      true
    permissions    []
    created_at     2026-12-11T20:02:35.612324Z
    ```

=== "REST API"

    ```bash
    curl -s -X POST "$DH/api/admin/users" \
      -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
      -d '{"email": "analyst@example.com", "name": "Ana Analyst", "role": "user",
           "password": "⟨temporary password⟩"}'
    ```

    **201** with the account; an email that is taken answers **409**:

    ```json
    {
      "id": "95f900a9-6a34-4112-82c8-590eb976da50",
      "email": "analyst@example.com",
      "name": "Ana Analyst",
      "role": "user",
      "theme": "system",
      "sidebar": null,
      "auth_provider": "local",
      "is_active": true,
      "permissions": [],
      "created_at": "2026-12-11T20:02:35.612324Z"
    }
    ```

Send them the password through a channel you trust. It can be at most 72 bytes long: 72 letters, or fewer with accents
or emoji. The new account can reach no data until it has a workspace. Only an `admin` can create one, so add a `user` to
an existing workspace.

## Give someone access to a workspace

=== "Web app"

    1. In **Admin** → **Users**, open the person's **⋯** → **Manage workspaces**.
    2. Choose their role in each workspace: `reader`, `writer` or `owner`. The change saves immediately, and **No
       access** removes them.

=== "dh CLI"

    The command takes the person's id, which `dh admin user list` shows. It adds them to the workspace, or changes the
    role they hold there:

    ```bash
    dh admin user set-workspace-role 95f900a9-6a34-4112-82c8-590eb976da50 analytics reader
    ```

    ```text
    field         value
    workspace_id  f0f4e944-24c2-41a5-844e-08c06d48bb49
    slug          analytics
    name          Analytics
    role          reader
    ```

    `dh admin user remove-from-workspace ⟨user id⟩ analytics` removes them.

=== "REST API"

    ```bash
    curl -s -X PUT "$DH/api/admin/users/95f900a9-6a34-4112-82c8-590eb976da50/workspaces/analytics" \
      -H "Authorization: Bearer $DH_TOKEN" -H "Content-Type: application/json" \
      -d '{"role": "reader"}'
    ```

    **200** with the membership. `DELETE` on the same path removes it.

    ```json
    {"workspace_id": "f0f4e944-24c2-41a5-844e-08c06d48bb49", "slug": "analytics", "name": "Analytics",
     "role": "reader"}
    ```

What each role allows is in the [permissions reference](../reference/permissions.md#workspace-roles). A workspace
`owner` without `users:manage` can add new members to their workspace with
`dh workspace member add ⟨user id⟩ --role reader`, or with `POST /api/workspaces/{workspace}/members` and a body of
`{"user_id": "⟨user id⟩", "role": "reader"}`, which answers **201** with the membership. Changing or removing a
membership takes `users:manage`.

**Errors:** `not_found` when no user has that id, `conflict` when the person already belongs to the workspace, and
`unprocessable_content` for a role other than `reader`, `writer` or `owner`. See [Errors](../reference/errors.md).
`dh` exits `4` on the first and `5` on the others.

Workspace membership is always set in DuckHaven. Identity-provider groups decide only the global role.

## Change someone's global role

Use the **Role for ⟨name⟩** selector on their row. For people who sign in through single sign-on or LDAP, the role is
reset from their directory groups on their next sign-in, so change it there instead; see
[Connect an IdP](connect-idp.md#map-groups-to-roles).

## Sign someone out, or switch an account off

The person's **⋯** menu has two actions:

- **Revoke sessions** signs them out everywhere. They can sign in again. It does not stop personal access tokens.
- **Deactivate** blocks the account: every session and token is refused on its next request, and they cannot sign in
  again until reactivated.

For someone leaving, follow [Offboarding & break-glass](offboarding.md).

## Check that it worked

Ask the person to sign in and open the workspace. They see its catalogs in the catalog tree, and **Admin** appears in
their navigation only if they are an `admin`.

## If it goes wrong

### Someone's role changes back after they sign in

They sign in through single sign-on or LDAP, and their directory groups map to a different role. Change their groups
in the identity provider.

### A deactivate or demote is refused

The message is "Cannot remove the last active admin." DuckHaven never lets the last active admin be deactivated or
demoted, so it cannot lock itself out. Make another account an admin first.

### Adding a member answers "is already a member of this workspace"

The person already has a role there, and adding them again does not change it. An admin, or anyone with `users:manage`,
can change the role: in **Admin** → **Users** → **Manage workspaces**, or with `dh admin user set-workspace-role`.

### Someone is still an admin after leaving the admin group

They are the last active admin. Their sign-in keeps `admin` rather than take the role their directory groups map to,
and the [audit log](audit-log.md) records a denied `user.role_change`. Make another account an admin; their next
sign-in demotes them.

### Someone sees "You're not in a workspace yet"

They belong to no workspace and cannot create one, since that takes `workspaces:create`, which only the `admin` role
holds. Add them to a workspace as in [Give someone access to a workspace](#give-someone-access-to-a-workspace); the
message names the email they sign in with. They see the workspace when they reload the page. If the email is not the
one you expected, they signed in with another account: **Sign out** on the same message lets them sign in again.

### Someone sees the workspace but not a catalog's tables

The catalog is scoped and they have no grant on it. Give them one as in [Grant access to data](grant-data-access.md).

## Related

- [How access works](how-access-works.md): the four layers.
- [Service accounts & tokens](service-accounts.md): accounts for automation.
- [Offboarding & break-glass](offboarding.md): removing access cleanly.
