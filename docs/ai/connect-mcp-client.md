---
type: how-to
---

# Connect an MCP client

Connect Claude Code, Claude Desktop, Cursor or another MCP client to DuckHaven's `/mcp` endpoint with a token.

DuckHaven exposes a [Model Context Protocol server](mcp-server.md) at `/mcp`, so an AI agent — Claude Code,
Claude Desktop, Cursor, or anything else that speaks MCP — can browse your catalogs and run governed SQL on your
behalf. This page connects one.

## Before you begin

- **You need:** membership of the workspaces the agent should reach, and a way to get a token: `dh auth login` for
  your own, or an admin for a [service-account token](../access/service-accounts.md).
- **Enabled by:** `MCP_ENABLED`, on by default.

## 1. Get a token

The agent authenticates as **you**, using a DuckHaven personal access token. It will see exactly the workspaces and
tables you can see, and its queries are recorded against your name.

If you use [the command line](../getting-started/cli-quickstart.md), you already have one:

```sh
dh auth login --host https://duckhaven.example.com
dh auth tokens               # confirms which token is in play
```

The web app has no screen for issuing your own token, so without the CLI, ask an administrator for a [service-account
token](../access/service-accounts.md); that is also the right choice for an unattended job rather than for you
personally. Either way you get a `dh_pat_…` string, shown exactly once.

!!! warning "Treat it like a password"
    The token is sent on every request the agent makes and grants everything your account can do. Put it in your
    client's secret store rather than in a file you commit, prefer a bounded expiry, and revoke it (`dh auth revoke
    <id>`; for a service-account token, **⋯ → Manage tokens → Revoke**) the moment a laptop goes missing.

## 2. Find the endpoint

It is your DuckHaven host with `/mcp` on the end — the same host and port as the web app, with no trailing slash:

```text
https://duckhaven.example.com/mcp
```

For a local stack straight out of [the installer](../deployment/install.md), that is `http://localhost:8000/mcp`.

!!! warning "Use HTTPS outside your own machine"
    The token travels on every request. If DuckHaven is reachable over anything less trusted than a local network, put
    it behind [a reverse proxy with TLS](../deployment/reverse-proxy-tls.md) first and use the `https://` URL.

## 3. Add it to your client

### Claude Code

```sh
claude mcp add --transport http duckhaven https://duckhaven.example.com/mcp \
  --header "Authorization: Bearer dh_pat_xxxxxxxx"
```

Check that Claude Code reached it:

```sh
claude mcp get duckhaven
```

```text
duckhaven:
  Scope: Local config (private to you in this project)
  Status: ✔ Connected
  Type: http
  URL: https://duckhaven.example.com/mcp
```

Inside Claude Code, `/mcp` lists the server and its tools.

### Claude Desktop

**Settings → Connectors → Add custom connector**, with the URL above. Where the connector asks for a header, supply
`Authorization` with the value `Bearer dh_pat_xxxxxxxx`.

### Cursor

In `~/.cursor/mcp.json` (or a project's `.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "duckhaven": {
      "url": "https://duckhaven.example.com/mcp",
      "headers": { "Authorization": "Bearer dh_pat_xxxxxxxx" }
    }
  }
}
```

### Anything else

Any client supporting MCP's Streamable HTTP transport works. Point it at the URL and have it send
`Authorization: Bearer dh_pat_xxxxxxxx` on every request. DuckHaven has no OAuth authorization server, so a client's
"sign in to this server" flow does not apply — configure the token directly.

## 4. Check it works

Ask the agent something that needs DuckHaven, and watch which tool it reaches for:

> Which DuckHaven workspaces can you see? List the tables in the first one.

It should call `list_workspaces`, then `list_catalogs` and `list_tables`. If it invents an answer instead, the server
is not connected.

To test the endpoint without an agent in the way:

```sh
curl -sS -X POST https://duckhaven.example.com/mcp \
  -H "Authorization: Bearer dh_pat_xxxxxxxx" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2026-07-28" \
  -H "Mcp-Method: tools/list" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"_meta":{
        "io.modelcontextprotocol/protocolVersion":"2026-07-28",
        "io.modelcontextprotocol/clientInfo":{"name":"curl","version":"1"},
        "io.modelcontextprotocol/clientCapabilities":{}}}}' \
  | jq '.result.tools | length'
```

```text
23
```

That is every tool, with the defaults. A deployment with [documentation lookup](mcp-server.md#documentation-lookup)
or [dashboard drafts](mcp-server.md#who-saved-a-draft-and-the-limits) turned off lists 21, and one with both off
lists 19.

## Getting more out of it

- **Publish [semantic models](../metadata/semantic-layer.md).** Without them the agent works a metric out from column
  names and may quietly disagree with the number your team uses. With them it calls `query_metric`, and the filters,
  join path and date column come from the definition you agreed.
- **Name the workspace.** The agent has no ambient workspace the way a worksheet does. "In the `sales` workspace, …"
  saves it a discovery round-trip.
- **Scope the token.** For an unattended agent, prefer a service account with membership only in the workspaces it
  needs, rather than your own account's full reach.
- **Ask it about DuckHaven, not just about your data.** `search_docs` and `read_doc_page` give the agent the
  documentation for the version you are running, so "how do I read this table as it was last Tuesday?" is answered
  from DuckHaven's own time-travel syntax rather than from what the model remembers about other warehouses.

## If it goes wrong

### "Authentication required."

The server answers `401` with a `WWW-Authenticate` header: the request had no token, or one that is expired, revoked,
or belongs to a deactivated account. Issue a fresh token, and check the client sends it as
`Authorization: Bearer dh_pat_…`.

### "Origin '…' is not allowed."

The server answers `403`: the request carried an `Origin` header that is not in `CORS_ORIGINS`. Browser-based clients
send one; ordinary MCP clients send none. Add the client's origin to `CORS_ORIGINS`, or use a client that runs outside
a browser.

### "The MCP server is not enabled in this deployment."

The server answers `503`: `MCP_ENABLED=false` on this deployment. See
[Configuration](../reference/configuration/ai.md#mcp-server).

### A tool reports "Access denied: …" or "Not found (or not accessible): …"

Your token works; your grants do not cover that object, or it does not exist. Check the name, then ask for
[workspace membership](../access/manage-users.md#give-someone-access-to-a-workspace) or a
[grant](../access/how-access-works.md).

### "This MCP server is read-only: only SELECT statements are permitted."

Expected: `run_sql` refuses writes unless an operator sets `MCP_ALLOW_WRITES=true`. See
[Read-only by default](mcp-server.md#read-only-by-default).

### The client cannot connect at all

Check the host and port, and that nothing between you and DuckHaven strips the `Authorization` header. Both `/mcp`
and `/mcp/` are served, so a trailing slash is not the cause.

## Related

- [MCP server](mcp-server.md): what an agent can do through it, and what it cannot.
- [Service accounts & tokens](../access/service-accounts.md): issuing the token a client connects with.
- [Configuration](../reference/configuration/ai.md#mcp-server): the MCP server's settings.
