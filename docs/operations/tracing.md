---
type: concept
---

# Distributed tracing

DuckHaven emits [OpenTelemetry](https://opentelemetry.io/) traces alongside the [Prometheus
metrics](monitoring.md#prometheus-metrics). Where metrics answer "how many queries failed in the last five minutes", a
trace answers "where did *this* request spend its time". A trace is one timeline per request, spanning the API's HTTP
handling, its database work, and every call it makes to Apache Polaris.

!!! info "Availability"
    On in the bundled Compose files, which send traces to their own collector. Setting `OTEL_EXPORTER_OTLP_ENDPOINT`
    empty [turns tracing off](#enabling-and-disabling).

Traces sit beside the metrics and the audit log; they replace neither.

## Architecture

Both compose stacks ship a small tracing pipeline:

```text
api ──otlp/http──▶ otel-collector ──otlp/grpc──▶ tempo
agent ──otlp/http──┘         ▲
polaris ──otlp/grpc──────────┘
```

A query's trace is not confined to one process: the API dispatches it to an agent over a custom WebSocket protocol,
and the agent hands the actual SQL to DuckDB on a worker thread. Both hops carry the trace forward explicitly (see
[What is traced](#what-is-traced)), so one trace covers the whole query, from the HTTP request through DuckDB
execution.

- **`otel-collector`** ([OpenTelemetry Collector](https://opentelemetry.io/docs/collector/)) receives OTLP over HTTP
  (`:4318`) and gRPC (`:4317`) on the compose network and batches spans to Tempo. Config:
  `deploy/otel/otel-collector.yaml`.
- **`tempo`** ([Grafana Tempo](https://grafana.com/oss/tempo/)) stores traces on a local named volume with 72-hour
  retention (`deploy/tempo/tempo.yaml`). It runs as a single instance in both stacks; the observability plane is
  not HA.
- **`grafana`** is bundled only in the single-node stack (`deploy/docker-compose.yml`) as a dev convenience, on
  `http://localhost:3000` with the Tempo datasource pre-provisioned, and with usage reporting and update checks to
  grafana.com turned off. It listens on the host's loopback only and signs every visitor in as a Viewer, who can search
  traces in Explore but cannot change settings or add datasources. To open it from another machine, see
  [Reaching Grafana from another machine](#reaching-grafana-from-another-machine). The HA stack ships no Grafana; add
  a Tempo datasource pointing at `http://tempo:3200` to your own Grafana, next to the Prometheus datasource you
  already run for the metrics.

To export to a different OTLP backend (another collector, or a SaaS), point `OTEL_EXPORTER_OTLP_ENDPOINT` at it or
edit the collector's exporter block; the services only talk to the collector.

## Reaching Grafana from another machine

Grafana has no sign-in, so the compose file publishes it on the host's loopback (`127.0.0.1:3000`) and nothing else
on the network can reach it. From another machine, open an SSH tunnel and browse to `http://localhost:3000`:

```bash
ssh -L 3000:localhost:3000 ⟨user⟩@⟨host⟩
```

To publish Grafana on every interface of the host instead, add an overlay file next to `docker-compose.yml`, named
`docker-compose.grafana.yml`:

```yaml
services:
  grafana:
    ports: !override
      - "3000:3000"
```

Start the stack with it, `docker compose -f docker-compose.yml -f docker-compose.grafana.yml up -d`, and pass both
files to every later `docker compose` command. Grafana is then at `http://⟨host⟩:3000`, and Explore opens on the Tempo
datasource.

!!! warning
    Anyone who can reach the port can read every trace, including the AI assistant's prompts, generated SQL and result
    samples unless `ASSISTANT_TRACE_INCLUDE_CONTENT` is `false`. Prefer the tunnel, or put your own authenticating proxy
    in front of Grafana.

`!override` needs Docker Compose 2.24 or later. Without it, Compose merges your `ports` list with the base one, and the
service fails to start with `failed to bind host port 127.0.0.1:3000/tcp: address already in use`.

## Enabling and disabling

The API exports traces when `OTEL_EXPORTER_OTLP_ENDPOINT` is set (the compose files default it to
`http://otel-collector:4318`). Setting it empty disables tracing entirely, with no SDK, exporter or overhead:

```bash
# deploy/.env
OTEL_EXPORTER_OTLP_ENDPOINT=
```

`OTEL_SERVICE_NAME` overrides the reported service name (default `duckhaven-api`, `duckhaven-agent` for the agent).
Under HA, each API replica reports its `REPLICA_ID` as `service.instance.id`, so `api-1` and `api-2` are
distinguishable inside one trace view; the agent reports its display name the same way.

The agent has the same `OTEL_EXPORTER_OTLP_ENDPOINT` / `OTEL_SERVICE_NAME` settings, pointed at the same collector
by default.

## What is traced

| Span source | What you see |
|---|---|
| FastAPI (automatic) | Two spans per API request: a server span named for the mount (`POST /api`) and, inside it, an internal span named by route template without the `/api` prefix (`POST /auth/login`, `GET /workspaces`). Health probes (`/api/healthz`, `/api/readyz`) and `/api/metrics` scrapes are excluded. So are the per-message ASGI spans (`http send`, `http receive`, and `websocket receive` for every frame an agent sends on its control socket): they recorded each piece of a response, not an operation, and cost more than the request's own span to produce. |
| httpx (automatic) | A client span for every request to Apache Polaris and for cross-replica dispatch forwards, as children of the request that caused them. |
| SQLAlchemy (automatic) | One client span per database statement, as a child of the request that ran it, named by the operation (`SELECT`, `INSERT`) with the statement text in `db.statement`. Values travel as bound parameters, so the text shows placeholders such as `$1::UUID` and never the values. A new database connection adds a `connect` span. Each span costs the API about 0.4 ms of CPU (measured on a laptop), and only turning off all tracing (an empty `OTEL_EXPORTER_OTLP_ENDPOINT`) removes them. Background work with no request, such as the maintenance scanner and the system catalog publisher, records its statements as traces of their own. |
| `dispatch_query` (manual, api) | Wraps handing a query to an agent over the WebSocket control channel. Its W3C trace context rides inside the `DISPATCH_QUERY` frame so the agent's span below continues the same trace instead of starting a new one. Carries `duckhaven.origin` (`interactive` for a user's query, or the schedule/maintenance origin) so automated runs are distinguishable from clicks. |
| `provision_agent` (manual, api) | Wraps asking a compute backend to create an [elastic agent](../compute/elastic-compute.md). Carries `duckhaven.agent_id`, `duckhaven.compute_provider`, and the requested vCPU/memory. Without it a cold start is an unexplained gap in the trace: the query's own `dispatch_query` span cannot begin until an agent exists, so the wait belongs to no span at all. Failures set the span to an error status. |
| `handle_dispatch` (manual, agent) | The agent's per-query span: admission queueing, running the query, and sending the result back. Continues the api's trace when the frame carried one; starts a fresh trace otherwise (for example from an older peer without tracing). Failures set the span to an error status. The status names the kind of error, such as `ConversionException`, and not its text, which can quote the data. |
| `duckdb.execute` (manual, agent) | Wraps the actual DuckDB execution (offloaded to a worker thread), so per-query execution time is visible directly in the trace rather than only in the aggregate `duckhaven_query_duration_seconds` histogram. Also where the agent hands its active span to DuckDB's own Polaris calls; see [Apache Polaris](#apache-polaris). |
| `assistant.turn` (manual, api) | One span per AI-assistant turn, carrying `duckhaven.conversation_id`, `duckhaven.workspace_id`, and the model name. Pydantic AI's own instrumentation nests under it (an agent-run span, a model-request span per LLM call with `gen_ai.usage.*` token counts, and a span per tool call), and the assistant's loopback SQL chains on down through `dispatch_query` into the agent. Failures set the span to an error status. See [The AI assistant](#the-ai-assistant). |
| results server (automatic, agent) | One server span per result-page fetch the api makes to the agent's result server, continuing the api's client span. A windowed page adds a `duckdb.slice_parquet` child span for the local slice. |

Trace attributes are allowed to carry high-cardinality values that the
[metrics cardinality policy](monitoring.md#cardinality-policy) bans as labels: a `query_id` on a span is how
you find one query's trace, and it costs one trace, not an unbounded metric series.

## Apache Polaris

Polaris's own OTel SDK (built into the vendored Quarkus image) is enabled and points at the same collector, so its
internal Iceberg-catalog spans (namespace/table lookups, credential vending) join the trace of whatever caused them
instead of appearing as one opaque HTTP call. Two call paths reach Polaris, joined by different mechanisms:

- **api → Polaris**, for example listing schemas or managing grants: no extra code needed. `HTTPXClientInstrumentor`
  already adds a `traceparent` header to every request the api sends, and Quarkus's server-side instrumentation extracts
  it and continues the same trace, nested under the api's httpx client span.
- **agent → Polaris**: DuckDB's own Iceberg REST catalog client makes these calls (OAuth token exchange,
  namespace/table lookups, credential vending) directly from within the `iceberg`/`httpfs` extensions. That client
  has no OpenTelemetry instrumentation, so the agent hands it the trace context as a `traceparent` header scoped to the
  Polaris endpoint. Polaris's spans nest under the agent's span (`handle_dispatch`, or `duckdb.execute` on a reused
  connection) for the life of the connection. How the header is attached is in
  [Architecture for contributors](../developer/architecture.md#trace-propagation-into-polaris).

To turn tracing off for Polaris specifically (leaving the api/agent traced), set `QUARKUS_OTEL_SDK_DISABLED: "true"`
on the `polaris` service in the compose file.

## The AI assistant

When the [AI assistant](../ai/assistant.md) is enabled, each turn is traced as an `assistant.turn` span with
[Pydantic AI's OpenTelemetry instrumentation](https://ai.pydantic.dev/logfire/) nested underneath, following the
OpenTelemetry [GenAI semantic conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/). You get the model
request timeline, per-tool-call spans, and `gen_ai.usage.*` token counts for the turn. Because the assistant runs
its SQL through the same governed REST endpoints as any client, the query it triggers continues the same trace down to
`duckdb.execute` on the agent.

By default the spans include the turn's content: the user's prompt, the SQL the model wrote, tool arguments, and the
result samples returned to the model. In a data platform this can be sensitive, and it is written to your trace backend.
To record only the structure (roles, token usage, tool names, timing, and status), set:

```bash
# deploy/.env
ASSISTANT_TRACE_INCLUDE_CONTENT=false
```

## Finding a trace

In Grafana: **Explore → Tempo**, then search by span name or duration. To list API requests, use TraceQL:
`{ resource.service.name = "duckhaven-api" && kind = server }`. A search by service alone also returns the API's
background statements, which are traces of their own named `SELECT` or `connect` and far outnumber requests. Every
trace ID is also queryable directly.

## Correlating logs with traces

Every log line from the API and from the agent carries the active span's trace and span id, after the time, level and
logger name. This is an agent line:

```text
2026-12-12 19:56:05,622 INFO agent.control.channel [trace_id=d5708b2e0b0d050deb1c7887644f23dc span_id=426d9a76472e8ab9]
  Catalog sales refused for query 0b9e4c61-2f7a-4d3e-8c15-6a9d2e7f1b40: runtime_unsupported
```

The line is wrapped here to fit; it is one line in the log. The API's lines have the same shape, with logger names
that start with `api.` (or `duckhaven.audit` for [audit events](../access/audit-log.md#stream-events-to-a-siem)). The
API's log level is the [`LOG_LEVEL`](../reference/configuration/core.md#observability) setting.

Outside a span (startup, background loops between requests) both fields print as `-` rather than being omitted, so
the log shape stays consistent and grep-able either way:

```text
2026-12-17 06:02:11,408 INFO api.services.maintenance.scanner [trace_id=- span_id=-]
  Maintenance scanner started (tick 900s)
```

The line is wrapped here as well.

To find the log lines for one request or query, get its trace id from Tempo and search the API's and the agent's logs
for it, such as `docker compose logs api | grep trace_id=⟨trace id⟩` and
`docker logs ⟨agent container⟩ | grep trace_id=⟨trace id⟩`. `docker ps --filter label=duckhaven-managed=true` lists the
agent containers.

## Related

- [Monitoring](monitoring.md): Prometheus metrics, the other half of observability.
- [Configuration reference](../reference/configuration/core.md#observability): the `OTEL_*` settings.
