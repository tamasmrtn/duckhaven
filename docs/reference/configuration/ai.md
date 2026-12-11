---
type: reference
---

# AI assistant & MCP configuration

Settings for the AI assistant's model and limits, and for the MCP server that lets an external AI agent work with
DuckHaven.

The control plane reads these from the Compose stack's `.env`, and every one is optional. After changing one, apply it
with `docker compose up -d`. Agents read their own settings, in [Agent configuration](../agent-configuration.md).

## AI assistant

Configures the governed [AI data assistant](../../ai/assistant.md). Disabled by default; enable it by configuring a
model and setting `ASSISTANT_ENABLED=true`. Startup then creates the `Assistant` service account it acts as; add that
account to the workspaces it should serve (see [Use the AI assistant](../../ai/use-the-assistant.md)).
The provider is not fixed — use any of the bundled providers or an OpenAI-compatible endpoint. Provider API keys may be
supplied here or via the provider's own standard environment variable (`ANTHROPIC_API_KEY` / `OPENAI_API_KEY` /
`MISTRAL_API_KEY`); a self-hosted OpenAI-compatible endpoint (Ollama, vLLM) can run keyless.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `ASSISTANT_ENABLED` | `false` | `true`, `false` | Master switch. When `false`, the assistant API returns 503 and no model or provider dependency is exercised. When `true`, the `Assistant` service account is created on startup if it does not exist — with no workspace access, which you grant yourself. |
| `ASSISTANT_MODEL` | `anthropic:claude-sonnet-5` | A Pydantic AI model string, `⟨provider⟩:⟨model⟩` | Pydantic AI model string, such as `openai:gpt-4o` or `mistral:mistral-large-latest`. For an OpenAI-compatible endpoint, use `openai:<model>` with the base URL below. |
| `ASSISTANT_OPENAI_BASE_URL` | — | A URL | Base URL of an OpenAI-compatible endpoint (Ollama, vLLM, Azure). When set, the model routes through the OpenAI protocol against this endpoint. |
| `ASSISTANT_API_KEY` | — | Any string | Explicit API key for the model. Optional: hosted providers fall back to their standard env var; keyless endpoints need nothing. **Rotate like any secret.** |
| `ASSISTANT_PAT_TTL_S` | `3600` | Whole seconds | Lifetime (seconds) of the short-lived PAT minted for each turn's loopback calls. Must exceed the longest plausible turn (bounded by `ASSISTANT_REQUEST_LIMIT` × per-query timeout), since one token is reused for the whole turn. |
| `ASSISTANT_MAX_CONCURRENCY` | `4` | An integer | Max concurrent assistant runs per API process, bounding how much the shared event loop can be occupied by model turns. |
| `ASSISTANT_MAX_CONCURRENCY_PER_USER` | `2` | An integer | Max assistant turns one person can have running at once, per API process. A further turn is refused with a message to wait, so one person's open tabs cannot take every run `ASSISTANT_MAX_CONCURRENCY` allows. |
| `ASSISTANT_REQUEST_LIMIT` | `20` | An integer | Hard cap on model requests per turn — stops a tool-loop from running queries and burning tokens indefinitely. |
| `ASSISTANT_MAX_OUTPUT_TOKENS` | `4096` | An integer | Cap on model output tokens per turn — a coarse cost guard. |
| `ASSISTANT_HISTORY_TURN_CAP` | `40` | An integer | Only the most recent N turns are replayed to the model, bounding per-turn cost and context growth. |
| `ASSISTANT_RESULT_ROW_CAP` | `100` | An integer | Max rows of a query result fed into model context (the full result is still available in the UI). |
| `ASSISTANT_RESULT_BYTE_CAP` | `32768` | Whole bytes | Max bytes of a result sample fed into model context. |
| `ASSISTANT_TRACE_INCLUDE_CONTENT` | `true` | `true`, `false` | When [tracing](../../operations/tracing.md#the-ai-assistant) is enabled, record the turn's content (prompt, generated SQL, tool arguments, result samples) on spans. Set `false` to keep only structure — roles, token usage, tool names, timing, status — out of the trace backend. No effect when tracing is off. |
| `ASSISTANT_DOCS_ENABLED` | `true` | `true`, `false` | Whether the assistant knows what DuckHaven is — the curated [product-knowledge section](../../ai/assistant.md#product-knowledge) and page index in its instructions, plus the `search_docs` and `read_doc_page` tools. Set `false` to restore exactly the instructions and tool set it had before, at the cost of an assistant that answers product questions from general knowledge of other platforms. Despite the name this is deployment-wide: it also withholds the documentation tools from the [MCP server](../../ai/mcp-server.md#documentation-lookup). |
| `ASSISTANT_DOCS_DIR` | `/app/docs` | A file path | Where the documentation pages live. The image copies `docs/` here; point it at the repository's `docs/` when running from a source checkout (`make dev-api` does). If the directory is absent, the page list is left out of the assistant's instructions and the documentation tools are withheld — it behaves as a deployment without the feature rather than offering pages it cannot open. |
| `ASSISTANT_DOCS_MAX_PAGE_CHARS` | `20000` | An integer | Largest page the assistant reads in one call (~5k tokens). The longest few pages exceed it and come back cut off, with a marker stating how much was withheld and a link to the full page, so the assistant does not report a truncated page as silence. |
| `ASSISTANT_DOCS_SEARCH_LIMIT` | `5` | An integer | Default number of pages `search_docs` returns. The assistant may ask for between 1 and 10; anything outside that is clamped. |
| `DOCS_SITE_URL` | `https://tamasmrtn.github.io/duckhaven` | A URL | Public documentation site, used when the assistant links a page it read. Change it if you host the docs yourself. |

## MCP server

Controls the [Model Context Protocol endpoint](../../ai/mcp-server.md) at `/mcp`, which lets an external AI agent
(Claude Code, Claude Desktop, Cursor) browse catalogs and run governed SQL as the holder of a DuckHaven
[access token](../../access/service-accounts.md). To connect a client, see
[Connect an MCP client](../../ai/connect-mcp-client.md).

Unlike the AI assistant this is **on by default**, because it needs no model, no API key and no service account, and it
can reach nothing the caller's token could not already reach through `/api`. It rides the API's existing port, so there
is no new service and no new port to open — but the token travels on every request, so put a deployment reachable
beyond a trusted network behind [TLS](../../deployment/reverse-proxy-tls.md).

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `MCP_ENABLED` | `true` | `true`, `false` | Master switch. When `false`, `/mcp` returns 503 and no tool is reachable. The endpoint is otherwise always mounted, so toggling this takes effect on the next request rather than needing a restart. |
| `MCP_ALLOW_WRITES` | `false` | `true`, `false` | Whether `run_sql` may execute `INSERT`/`UPDATE`/`DELETE`/DDL. Off because DuckHaven's only write-approval mechanism is the assistant's in-conversation approve/deny panel, which a generic MCP client cannot show — so a write here would run unattended. Turning it on does not widen what a token can do: the [SQL guard](../sql-support.md) and [catalog grants](../../access/how-access-works.md) still apply, and a token with no write grant still cannot write. Re-read on every call, so a change takes effect immediately. |
| `MCP_ALLOW_DASHBOARD_DRAFTS` | `true` | `true`, `false` | Whether agents may save [dashboard drafts](../../ai/mcp-server.md#dashboards) with `save_dashboard_draft` and `add_widget_to_draft`. On because a draft changes nothing readers see until a workspace owner publishes it. When `false`, the tools are left out of the tool list, which is read at startup, and a call is refused; the refusal is re-read on every call, so it takes effect immediately. |
| `MCP_DASHBOARD_DRAFTS_PER_USER` | `25` | An integer | How many dashboards one person may have drafts of, saved over MCP, in a workspace. A draft counts until it is published or discarded, or someone saves it another way. Past the limit, saving another dashboard's draft is refused with **429** `draft_quota_exceeded`. |
| `MCP_DASHBOARD_DRAFT_SAVES_PER_HOUR` | `30` | An integer | How many drafts one person may save over MCP in a workspace in an hour. Past the limit, a save is refused with **429** `draft_quota_exceeded` until the oldest of those saves is an hour old. |
| `MCP_QUERY_TIMEOUT_S` | `120.0` | A number of seconds | How long `run_sql` waits for a query before cancelling it. A query still running at the deadline is cancelled rather than left occupying a compute agent. |
| `MCP_RESULT_ROW_CAP` | `100` | An integer | Max rows returned to the agent in one call. The rest is paged with `get_query_result`, so a `SELECT *` over a large table cannot fill the agent's context in one go. |
| `MCP_RESULT_BYTE_CAP` | `32768` | Whole bytes | Max bytes of a result sample returned in one call; trims below the row cap when rows are wide. |

Two settings from other sections also apply here. Origin checking reuses `CORS_ORIGINS`: a request carrying an
`Origin` header not on that list is refused with 403, which is what stops a web page you visit from driving a
DuckHaven server on your network — ordinary MCP clients send no `Origin` and are unaffected. And
`ASSISTANT_DOCS_ENABLED` governs the `search_docs` / `read_doc_page` tools here as well as in the assistant panel: it
is the deployment's single decision about whether AI may read the shipped documentation, so setting it `false`
withholds them from both. They are withheld automatically when `ASSISTANT_DOCS_DIR` holds no corpus.

## Related

- [Set up the assistant](../../ai/set-up-the-assistant.md): connect a model with these settings.
- [MCP server](../../ai/mcp-server.md): what the MCP endpoint offers.
- [Connect an MCP client](../../ai/connect-mcp-client.md): point Claude Code or Cursor at it.
