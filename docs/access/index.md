---
type: overview
---

# Access

Decide who can sign in, which workspaces and data they reach and which compute they run on, and review every change to
that access.

**Start here:** [How access works](how-access-works.md) · [Manage users & access](manage-users.md) · [Connect an IdP
(SSO)](connect-idp.md)

## In this section

<!-- section-index:start -->
<!-- vale off -->
| Page | What it covers |
|---|---|
| [How access works](how-access-works.md) | DuckHaven decides what you can do in four independent layers, and a request is allowed only if it clears every layer that applies to it. |
| [Scoped access](scoped-access.md) | A scoped catalog shows each workspace member only the schemas and tables a grant gives them, down to a single table, instead of applying their workspace role to everything. |
| [Agent access](agent-access.md) | Agent access decides who may run work on an agent and who may restart or administer it, so a team can reserve compute while the rest of the fleet stays open. |
| [Workspaces](workspaces.md) | A workspace is where a team works: its members and their roles, the catalogs it uses, and the worksheets, saved queries and history of everything run in it. |
| [Manage users & access](manage-users.md) | Add people to DuckHaven, give them a global role, and give them a role in the workspaces they work in. |
| [Grant access to data](grant-data-access.md) | Scope a catalog so members see only what you grant, then give one person reader on a schema and check what they see. |
| [Service accounts & tokens](service-accounts.md) | Create a service account, give it access to a workspace, and call the API with its token, for scripts, CI pipelines, schedulers and other unattended clients. |
| [Connect an IdP (SSO)](connect-idp.md) | Let people sign in to DuckHaven through your OpenID Connect identity provider, such as Microsoft Entra ID, Okta, Keycloak, Authentik, AWS Cognito or Google Workspace. |
| [Connect LDAP / AD](connect-ldap.md) | Let people sign in to DuckHaven with their LDAP or Active Directory credentials on the normal login form. |
| [Offboarding & break-glass](offboarding.md) | Remove someone's access cleanly when they leave, and keep a way in when your identity provider is down. |
| [Access audit log](audit-log.md) | DuckHaven records every change to who can reach what, every sign-in, and every request refused for lack of access, in an append-only log kept for a year. |
| [Review access changes](review-access-changes.md) | Find who changed someone's access, and what they changed, by filtering the access audit log on the Audit page, through the REST API, or in SQL. |
| [Troubleshoot sign-in and access](troubleshooting.md) | Find the message you see on the setup or login screen, in the results pane, or in an API response, then follow what to do. |
<!-- vale on -->
<!-- section-index:end -->
