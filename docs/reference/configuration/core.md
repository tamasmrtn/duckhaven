---
type: reference
---

# Core configuration

Settings for the control plane itself: images, secrets, its database, Polaris, the bundled object store, browser
security, sign-in, the audit log, high availability and telemetry.

The control plane reads these from the Compose stack's `.env`, and every one is optional. After changing one, apply it
with `docker compose up -d`. Agents read their own settings, in [Agent configuration](../agent-configuration.md).

## Control plane (Compose `.env`)

Source of truth: `deploy/.env.example`. With no `.env` at all, the stack auto-generates persistent secrets on first
boot, so every variable below is optional.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `DUCKHAVEN_IMAGE_TAG` | `latest` | An image tag, without a `v` | Pin a specific image tag (for example `1.2.3`; image tags carry no `v`) instead of riding `:latest`. |
| `SECRET_KEY` | generated | Any string | App secret. Captured to the secrets dir on first boot by the API entrypoint and reused thereafter. |
| `SETUP_TOKEN` | generated | Any string | One-time token gating first-admin creation. The entrypoint writes one to the data directory on first boot; set this instead where that filesystem is ephemeral, so the token survives a replica being replaced. |
| `DATABASE_URL` | built from `POSTGRES_*` | A `postgresql+asyncpg://` URL | Full SQLAlchemy URL. Set it to override the `POSTGRES_*` variables entirely; it is required for a connection they cannot express, such as passwordless Microsoft Entra authentication, where there is no password to interpolate. |
| `DB_AUTH_MODE` | `password` | `password`, `entra` | `password` takes the credential from `DATABASE_URL`. `entra` leaves it out and has the driver present a Microsoft Entra access token instead, minted per connection from the ambient managed identity. Requires the server to have Entra authentication enabled and a login role for that identity. |
| `DB_ENTRA_SCOPE` | `https://ossrdbms-aad.database.windows.net/.default` | A token scope | Token audience for `DB_AUTH_MODE=entra`. Change only for a sovereign cloud. |
| `POSTGRES_PASSWORD` | `duckhaven` | Any string | Internal Postgres password. Postgres publishes no port; shared with the `polaris` and `api` services via Compose interpolation. |
| `POSTGRES_USER` / `POSTGRES_HOST` / `POSTGRES_PORT` / `POSTGRES_DB` | `duckhaven` / `postgres` / `5432` / `duckhaven` | Names, a host name and a port | The rest of the address the API builds `DATABASE_URL` from when that is unset. The [HA stack](../../deployment/high-availability.md) points `POSTGRES_HOST` at `pg-haproxy`. |
| `POLARIS_IMAGE_TAG` | `1.7.0` | A Polaris image tag, `1.7.0` or later | Apache Polaris image tag, for both the server and the admin tool that bootstraps it. Already pinned; override only to test a different Polaris release, `1.7.0` or later: earlier admin tools fail every bootstrap after the first. |
| `POLARIS_BASE_URL` | `http://polaris:8181` | A URL | Where the API reaches Polaris. The bundled Compose file fixes it to the in-stack service; it matters when the API runs outside Compose. |
| `POLARIS_REALM` | `POLARIS` | Any string | Polaris realm name. |
| `POLARIS_CLIENT_ID` | `root` | Any string | Polaris OAuth2 client id used by the API. Agents never receive it; they use [a login per workspace](../../data/catalogs.md#agents-and-polaris). |
| `POLARIS_CLIENT_SECRET` | `s3cr3t` | Any string | Polaris OAuth2 client secret. Override in production. Read when Polaris is first set up; to change it later, [reset it in Polaris](../../deployment/updating.md#one-time-replace-the-polaris-secret) too. |
| `POLARIS_PRINCIPAL` | `root` | Any string | The Polaris principal the client credentials above belong to. The API grants it access to each catalog's data, so change it together with `POLARIS_CLIENT_ID`. |
| `POLARIS_HTTP_TIMEOUT_S` | `10` | A number of seconds | How many seconds the API waits for one Polaris request before failing it. |
| `OBJECT_STORE_IMAGE` | `rustfs/rustfs` | An image repository | Registry and repository for the bundled object store. Point this at your own mirror if you keep one. |
| `OBJECT_STORE_IMAGE_TAG` | `1.0.0-rc.6` | An image tag | Bundled object-store image tag. Pinned because RustFS has no GA release, and upgrades between release candidates have broken deployments upstream. Do not set this to `latest`. |
| `OBJECT_STORE_CLI_IMAGE_TAG` | `v0.1.35` | An image tag | Tag for `rustfs/rc`, the CLI image the one-shot `objectstore-bootstrap` service uses to create the warehouse bucket. |
| `OBJECT_STORE_ACCESS_KEY` | `duckhaven` | Any string | Root access key for the bundled store (backs the `object_store` storage backends). |
| `OBJECT_STORE_SECRET_KEY` | `duckhaven` | Any string | Root secret key for the bundled store. Override in production; the API logs a warning at startup while it is the default. |
| `OBJECT_STORE_BIND` | `127.0.0.1` | An address of the host | Host address the bundled store's ports 9000 and 9001 are published on. Change it only to let another machine upload staged files, and set your own `OBJECT_STORE_SECRET_KEY` first. The [high-availability stack](../../deployment/high-availability.md) publishes no store port. |
| `OBJECT_STORE_CONSOLE` | `false` | `true`, `false` | Whether the bundled store serves its own web console, on port 9001. |
| `S3_BUCKET` | `warehouse` | A bucket name | Bucket that backs the bundled object store. |
| `S3_REGION` | `us-east-1` | A region name | Region reported to DuckDB / Polaris. |
| `S3_ENDPOINT` | `http://objectstore:9000` | A URL | The object-store URL Polaris vends to DuckDB. For agents outside the stack's network, set this to an address they can reach. |
| `S3_ENDPOINT_INTERNAL` | `http://objectstore:9000` | A URL | The endpoint Polaris uses inside the Compose network, and that the agent's httpfs GET reaches for a presigned staging read; rarely needs changing. |
| `S3_ENDPOINT_PUBLIC` | `http://localhost:9000` (compose); empty in code | A URL | Client-facing endpoint for presigned SQL-session staging **upload** (`PUT`) URLs. Empty falls back to `S3_ENDPOINT`. Only differs on the bundled single-host box, where the agent reaches the store at `objectstore:9000` but a dlt client on the host reaches it at `localhost:9000`. Set it to the box's reachable address, along with `OBJECT_STORE_BIND`, when running dlt from another host. |
| `S3_ACCESS_KEY` / `S3_SECRET_KEY` | `duckhaven` | Any string | Credentials the API uses to presign SQL-session staging URLs for the bundled `object_store` backend (default to `OBJECT_STORE_ACCESS_KEY`/`SECRET_KEY`). External `s3` backends assume their role instead, so these apply only to the bundled store. |
| `polaris.features."SUPPORTED_CATALOG_STORAGE_TYPES"` | `["S3","AZURE"]` | A JSON list of `S3`, `AZURE` | Storage types Polaris will provision (set in `docker-compose.yml`). `S3` covers the bundled store and external AWS S3; `AZURE` enables external ADLS Gen2. |
| `AZURE_TENANT_ID` / `AZURE_CLIENT_ID` / `AZURE_CLIENT_SECRET` | _(empty)_ | Microsoft Entra IDs and a secret | Service principal Polaris uses to mint ADLS Gen2 SAS tokens (Azure `DefaultAzureCredential`). Needs **Storage Blob Data Contributor** on the account. Empty disables ADLS vending; AWS S3 and the bundled store are unaffected. |
| `AWS_ENDPOINT_URL_STS` | _(empty)_ | A URL | Override the STS endpoint Polaris uses to assume external `s3` roles. Empty = real AWS STS. Set to a private/emulated STS (LocalStack, a VPC STS endpoint, GovCloud) for testing or non-public deployments. |
| `COOKIE_SECURE` | `false` | `true`, `false` | Set `true` only when the API is served over HTTPS (a TLS terminator in front), so session cookies are `Secure`-flagged. |
| `TRUSTED_PROXY_INGRESS` | `false` | `true`, `false` | Set `true` when every request reaches the API through a reverse proxy that sets `X-Forwarded-For`. The API then takes a client's address from the header's last hop, the address the proxy saw, instead of the socket peer. Leave it `false` while the API port is reachable directly: any client could name an address in the header. The HA compose file sets it; see [Reverse proxy and TLS](../../deployment/reverse-proxy-tls.md#client-addresses). |
| `CORS_ORIGINS` | `["http://localhost:5173"]` | A JSON list of origins | JSON list of browser origins allowed to call the API from another origin. The web app is served by the API itself and needs no entry; a separately hosted front end (such as `make dev-web`) does. The [MCP server](../../ai/mcp-server.md) also refuses a request whose `Origin` is not on this list. |
| `CSP_ENABLED` | `true` | `true`, `false` | Send a Content-Security-Policy with the web app, so the browser refuses any script, image, font or request that does not come from DuckHaven itself. Set `false` to send none, for example when a reverse proxy in front sets its own; see [Reverse proxy and TLS](../../deployment/reverse-proxy-tls.md#security-headers). |
| `CSP_REPORT_ONLY` | `false` | `true`, `false` | Send the policy as `Content-Security-Policy-Report-Only` instead: the browser logs each violation to its developer console and blocks nothing. Use it to find what a proxy or CDN adds to the page before enforcing the policy. |
| `SESSION_MAX_AGE_SECONDS` | `604800` (7 days) | Whole seconds | Session lifetime. Drives both the server-side credential expiry and the cookie max-age. Lower it to shorten how long a sign-in lasts. |

## Identity & SSO

Federated sign-in for [OIDC](../../access/connect-idp.md) and [LDAP/AD](../../access/connect-ldap.md). All optional and
off by default; local accounts always work. Secrets here must never be committed; keep them in your `.env` / secret
store. `SECRET_KEY` (above) also signs the short-lived cookie that holds the transient OIDC handshake state.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `OIDC_PROVIDERS` | `[]` | A JSON list of provider objects | JSON list of OIDC providers, each a button on the login page. Per-entry keys: `id` (lowercase letters, digits, `-` and `_`, at most 45 characters; used in `/api/auth/oidc/<id>/callback` and bound to the accounts the provider creates, so keep it stable), `label`, `server_metadata_url`, `client_id`, `client_secret`, `scopes` (default `openid email profile`), `groups_claim` (default `groups`), `group_role_map`. Takes precedence over the single-provider fields below. |
| `OIDC_REDIRECT_BASE_URL` | derived | A URL | Public base URL (scheme+host) the callback URL is built from. Required behind a TLS proxy; must match the registered redirect URI's host. |
| `OIDC_ENABLED` | `false` | `true`, `false` | Single-provider shorthand (back-compat): when `true` and `OIDC_PROVIDERS` is empty, the fields below synthesize one provider with id `sso`. |
| `OIDC_LABEL` | `SSO` | Any string | Button label for the shorthand provider: `Okta` renders "Sign in with Okta". |
| `OIDC_SERVER_METADATA_URL` | – | A URL | Shorthand provider discovery document, ending in `/.well-known/openid-configuration`. |
| `OIDC_CLIENT_ID` | – | Any string | Shorthand provider confidential client ID. |
| `OIDC_CLIENT_SECRET` | – | Any string | Shorthand provider client secret. |
| `OIDC_SCOPES` | `openid email profile groups` | Scope names separated by spaces | Scopes for the shorthand provider. (Per-provider entries default to `openid email profile`; Entra rejects a `groups` scope.) |
| `OIDC_GROUPS_CLAIM` | `groups` | Any string | Shorthand provider ID-token claim holding group memberships. |
| `OIDC_GROUP_ROLE_MAP` | `{}` | A JSON object | Shorthand provider JSON map of group value → global role, such as `{"dh-admins": "admin"}`. |
| `LDAP_ENABLED` | `false` | `true`, `false` | Master switch for LDAP/AD bind authentication. |
| `LDAP_SERVER_URI` | – | An `ldap://` or `ldaps://` URI | `ldaps://host` (port 636) or `ldap://host` (use with `LDAP_USE_START_TLS`). |
| `LDAP_USE_START_TLS` | `false` | `true`, `false` | Upgrade an `ldap://` connection to TLS via STARTTLS. |
| `LDAP_BIND_DN` | – | A distinguished name | DN of the read-only service account used for the user search. |
| `LDAP_BIND_PASSWORD` | – | Any string | Password for the service account. |
| `LDAP_USER_SEARCH_BASE` | – | A distinguished name | Base DN under which users are searched. |
| `LDAP_USER_FILTER` | `(mail={email})` | An LDAP filter containing `{email}` | Search filter; `{email}` is substituted (and escaped). AD often uses `(sAMAccountName={email})`. |
| `LDAP_EMAIL_ATTR` | `mail` | An LDAP attribute name | Attribute read as the user's email. |
| `LDAP_NAME_ATTR` | `displayName` | An LDAP attribute name | Attribute read as the user's display name. |
| `LDAP_GROUP_ATTR` | `memberOf` | An LDAP attribute name | Attribute holding the user's group DNs. |
| `LDAP_GROUP_ROLE_MAP` | `{}` | A JSON object | JSON object mapping group DN → global role. |
| `LDAP_TLS_CA_CERT` | – | A file path | Path to a CA bundle validating the directory's TLS certificate. |
| `LDAP_TIMEOUT_S` | `10` | A number of seconds | Connection / receive timeout for directory operations, in seconds. |

## Audit log

Retention for the [access audit log](../../access/audit-log.md).

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `AUDIT_RETENTION_DAYS` | `365` | Whole days ≥ 0 | Days an audit event is kept. Once a day, one replica deletes the events older than this. `0` keeps every event. |

## High availability

Only used by the opt-in [HA topology](../../deployment/high-availability.md) (multiple API replicas). The single-node
stack ignores them. All have single-replica-safe defaults, so a one-box install behaves identically whether they are set
or not.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `REPLICA_ID` | `api` | Any string, or `auto` | Identifier for this API replica, recorded as the owner of agents whose WebSocket it holds. The HA compose sets one per replica (`api-1`, `api-2`). Set to `auto` to use the platform's replica name, falling back to the hostname. |
| `REPLICA_INTERNAL_URL` | `http://localhost:8000` | A URL, or `auto` | URL peer replicas use to forward agent-dispatch frames to this replica's private `/internal` endpoints. Set to `auto` on platforms that give every replica identical configuration (Azure Container Apps) to resolve this container's own address; a shared value there breaks forwarding silently, see [High availability](../../deployment/high-availability.md#replicas-that-cannot-be-configured-individually). |
| `INTERNAL_API_SECRET` | _(empty)_ | Any string | Shared secret guarding the `/internal` cross-replica dispatch endpoints. Must be identical on every replica. When empty, peer forwarding is disabled (single-replica mode). |
| `AGENT_PRESENCE_TTL_S` | `90` | A number of seconds | How long after its last ping an agent still counts as connected for other replicas; covers a replica that died without clearing its ownership. |
| `DB_POOL_SIZE` | `5` | An integer | SQLAlchemy connection-pool size per replica. Keep `replicas × (DB_POOL_SIZE + DB_MAX_OVERFLOW)` under the Postgres `max_connections`. |
| `DB_MAX_OVERFLOW` | `10` | An integer | Extra connections each replica may open above `DB_POOL_SIZE` under load. |
| `DB_POOL_RECYCLE_S` | `1800` | Whole seconds | Recycle pooled connections older than this (seconds). With `pool_pre_ping`, this makes Postgres failover transparent. |

## Workspace metadata

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `METADATA_COLUMNS_MAX_TABLES` | `1000` | An integer | The most tables one [workspace metadata](../rest-api/workspace.md#workspace-metadata) request describes with `columns=true`. Describing a table costs the agent a metadata load, so a larger request is refused and asked to narrow by catalog or schema. |

## Observability

Controls the Prometheus metrics endpoint and OpenTelemetry tracing. See
[Monitoring](../../operations/monitoring.md#prometheus-metrics) for the metric reference, scrape config, and a starter
Grafana dashboard, and [Distributed tracing](../../operations/tracing.md) for the tracing pipeline.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `METRICS_ENABLED` | `true` | `true`, `false` | Expose `GET /api/metrics` in Prometheus text format. Unauthenticated like the health endpoints (keep it on the internal network); set `false` to remove the endpoint entirely. |
| `AGENT_METRICS_RETENTION_HOURS` | `168` | A number of hours | How long the per-minute agent rollup and the agent lifecycle trail are kept, which is how far back the [per-agent monitoring page](../../compute/agent-monitoring.md) can look (its longest preset is 7 days). Samples are rolled up to one row per agent per minute (~1.4k rows/agent/day), so a week costs roughly 10k rows per agent. Each agent's most recent earlier lifecycle event is always kept. |
| `AGENT_PRESENCE_SWEEP_INTERVAL_S` | `30` | A number of seconds | How often the presence sweeper closes the lifecycle trail of agents that went away without a clean disconnect (a crashed replica, a lost network), so the monitoring timeline stops showing them as up. It also fails queries their agent cannot answer, and runs the retention purge. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | – | A URL | OTLP (http/protobuf) endpoint to export traces to; the compose files default it to the bundled collector, `http://otel-collector:4318`. Unset/empty disables tracing entirely. |
| `OTEL_SERVICE_NAME` | `duckhaven-api` | Any string | Service name reported on spans. Replicas are distinguished by `REPLICA_ID` as `service.instance.id`. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` (any case) | The lowest level of the API's own log messages that reach its log. Applies to every logger in the API, the audit event lines included. Any other value stops the API from starting. |

## Related

- [Docker Compose](../../deployment/install.md): where the `.env` these settings go in lives.
- [Connect an IdP (SSO)](../../access/connect-idp.md): set up OIDC sign-in with these settings.
- [High availability](../../deployment/high-availability.md): the topology the HA settings tune.
- [Monitoring](../../operations/monitoring.md): what the metrics and tracing settings expose.
