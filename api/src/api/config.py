import json
import os
import socket
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from duckhaven_shared.runtimes import DEFAULT_RUNTIME_ID, RUNTIMES
from duckhaven_shared.runtimes import get as get_runtime

# Sentinel for the replica identity settings below: makes a replica work out who it is
# at startup rather than being told.
REPLICA_AUTO = "auto"

# Port the API listens on inside its container (api/Dockerfile's CMD). Peers address
# each other directly on it, bypassing any ingress or load balancer.
REPLICA_INTERNAL_PORT = 8000


def _own_address() -> str:
    """This container's own address, as a peer would reach it.

    Falls back to a loopback name if resolution fails, which is correct for a
    single-replica deployment (where peer forwarding is disabled anyway) and visibly
    wrong for a multi-replica one.
    """
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "localhost"


class OidcProvider(BaseModel):
    """One OpenID Connect identity provider the login page can offer.

    Every supported IdP (Microsoft Entra, Google, Okta, Authentik, Keycloak,
    AWS Cognito, …) speaks standard OIDC, so a provider is just a discovery URL
    plus a confidential client — no provider-specific code. ``id`` is a URL-safe
    slug used in the per-provider callback path ``/api/auth/oidc/{id}/callback``,
    and names the provider its accounts are bound to (``oidc:{id}``), which is
    what bounds its length.
    """

    id: str = Field(pattern=r"^[a-z0-9_-]+$", max_length=45)
    label: str
    server_metadata_url: str
    client_id: str
    client_secret: str
    scopes: str = "openid email profile"
    groups_claim: str = "groups"
    group_role_map: dict[str, str] = {}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Release/build version, surfaced at GET /api/version and as OpenAPI info.version.
    # Injected from the git tag at image build time (DUCKHAVEN_APP_VERSION build-arg);
    # local/dev runs report the placeholder.
    app_version: str = Field(default="0.0.0-dev", validation_alias="DUCKHAVEN_APP_VERSION")
    database_url: str = "postgresql+asyncpg://duckhaven:duckhaven@localhost:5432/duckhaven"
    # Root log level, applied by the lifespan (main._configure_logging). Validated
    # here because logging.basicConfig(force=True) raises on an unknown name, which
    # would otherwise stop the API from starting from deep inside the lifespan.
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    # OpenTelemetry tracing. Unset endpoint (the default) disables the SDK
    # entirely — no spans, no exporter, no instrumentation. Maps from the
    # standard OTEL_EXPORTER_OTLP_ENDPOINT / OTEL_SERVICE_NAME env vars.
    otel_exporter_otlp_endpoint: str | None = None
    otel_service_name: str = "duckhaven-api"
    # Apache Polaris (Iceberg REST catalog). The API authenticates to Polaris
    # with a service-principal client id/secret to create catalogs, namespaces
    # and tables. Dev defaults match the Polaris bootstrap root principal.
    polaris_base_url: str = "http://localhost:8181"
    polaris_realm: str = "POLARIS"
    polaris_client_id: str = "root"
    polaris_client_secret: str = "s3cr3t"
    # Polaris principal name the client credentials map to (grantee for catalog
    # data access). Defaults to the bootstrap root principal.
    polaris_principal: str = "root"
    polaris_http_timeout_s: float = 10.0
    # Whether DuckLake can be chosen; Iceberg + Polaris stays the default kind.
    ducklake_enabled: bool = True
    # Owner credentials for DuckLake's metadata database; needs CREATEROLE to
    # create each catalog's own login. Agents never see it.
    ducklake_database_url: str = "postgresql+asyncpg://duckhaven:duckhaven@localhost:5432/ducklake"
    # Vended to an agent per dispatch, never written to its disk (I7).
    ducklake_agent_host: str = "postgres"
    ducklake_agent_port: int = 5432
    ducklake_agent_database: str = "ducklake"
    ducklake_data_inlining_row_limit: int = 10
    ducklake_target_file_size_mb: int = 512
    # The system catalog: a copy of the audit log, current access and query
    # history in its own database. Without that database the copy is skipped and
    # nothing else is affected.
    system_catalog_enabled: bool = True
    # Owner credentials; needs CREATEROLE to create the reader login.
    system_catalog_database_url: str = (
        "postgresql+asyncpg://duckhaven:duckhaven@localhost:5432/duckhaven_system"
    )
    system_catalog_publish_interval_s: float = Field(default=10.0, gt=0)
    # Days a finished query is kept in the copy; 0 keeps every one.
    system_catalog_query_history_days: int = Field(default=365, ge=0)
    # Days the copy keeps agent events and utilization, SQL sessions, table health
    # and maintenance runs; 0 keeps every one.
    system_catalog_retention_days: int = Field(default=365, ge=0)
    # Seconds between whole reads of a catalog into info_schema. A statement or
    # REST call that changes one has it re-read within the publish interval.
    system_catalog_metadata_refresh_s: float = Field(default=900.0, gt=0)
    # Connections the reader login may hold at once, across every agent.
    system_catalog_reader_connection_limit: int = Field(default=20, ge=1)
    # How agents reach the system catalog database, as the reader login.
    system_catalog_agent_host: str = "postgres"
    system_catalog_agent_port: int = 5432
    system_catalog_agent_database: str = "duckhaven_system"
    # Bundled object store backing the object_store catalogs. Three tiers,
    # most-internal to most-external: `s3_endpoint_internal` is what Polaris uses
    # to reach the store inside the compose network (and what the agent's httpfs
    # GET of a presigned staging read reaches); `s3_endpoint` is the agent-facing
    # URL Polaris vends to DuckDB agents (must be reachable from the agent host);
    # `s3_endpoint_public` is the client-facing endpoint used to presign SQL-session
    # staging *upload* (PUT) URLs. Empty -> falls back to `s3_endpoint`. Only
    # differs in the bundled single-host compose, where the agent reaches the store
    # at `objectstore:9000` but a dlt client on the host reaches it at
    # `localhost:9000`.
    s3_endpoint: str = "http://localhost:9000"
    s3_endpoint_internal: str = "http://objectstore:9000"
    s3_endpoint_public: str = ""
    s3_region: str = "us-east-1"
    s3_bucket: str = "warehouse"
    # Static credentials the API uses to presign staging URLs for the bundled
    # object_store backend (the store's root access key/secret). Only used for
    # presigning; external s3 backends assume their role instead.
    s3_access_key: str = "duckhaven"
    s3_secret_key: str = "duckhaven"
    secret_key: str = "change-me-in-production"
    session_max_age_seconds: int = 86400 * 7
    cors_origins: list[str] = ["http://localhost:5173"]
    cookie_secure: bool = True
    # Every request reaches the API through a reverse proxy that sets
    # X-Forwarded-For, so the right-most hop is the address the proxy saw. Off,
    # the header is ignored and the socket peer is the client's address: any
    # client could otherwise name an address of its choosing.
    trusted_proxy_ingress: bool = False
    # Directory of the built SPA, served at / when present (baked into the image).
    static_dir: Path = Path("/app/static")
    # A Content-Security-Policy on the web app's page. The app loads everything
    # from its own origin, so the policy allows that and nothing else: injected
    # markup can neither run a script nor send data to another site, even through
    # an image. Set false to send no policy, for example when a reverse proxy in
    # front sets its own.
    csp_enabled: bool = True
    # Send the policy as Content-Security-Policy-Report-Only instead: the browser
    # logs each violation to its console and blocks nothing. For checking a
    # deployment that adds its own scripts or styles before enforcing.
    csp_report_only: bool = False
    # File holding the one-shot first-admin setup token, written by
    # api.entrypoint on first boot and deleted by the API after the
    # first admin is created.
    setup_token_path: Path = Path("/var/duckhaven/setup_token")
    # The same token, supplied directly. Takes precedence over the file, and is
    # what a deployment with an ephemeral container filesystem needs: a
    # self-generated token is lost and regenerated whenever a replica is replaced,
    # so it cannot be read once and used. Replay is bounded either way -- creating
    # the first admin is refused outright once any user exists.
    setup_token: str | None = None
    # Agent images, one per runtime (duckhaven_shared.runtimes): the image for
    # runtime R is `{repository}:{tag}-duckdb{R}`, which is what every agent is
    # provisioned from. An empty tag means this release's own version
    # (`latest` for a dev build), so the API and the agents it starts match.
    agent_image_repository: str = "ghcr.io/tamasmrtn/duckhaven-agent"
    agent_image_tag: str = ""
    # The runtime auto-provisioned elastic compute runs, and the one offered first
    # when an admin creates compute. Must be a curated runtime that is generally
    # available or deprecated: never a beta, never a retired one.
    default_runtime: str = DEFAULT_RUNTIME_ID
    # Deprecated: a full image reference that overrides the *default* runtime's
    # image only — the way to run a local or benchmark build before runtimes
    # existed. Empty means unset. Other runtimes always resolve from the
    # repository and tag above.
    agent_image: str = ""

    # Autonomous maintenance scanner. When enabled, a background loop in the API
    # lifespan periodically scans tables for health metrics. The cadence
    # (off/hourly/daily) is the runtime policy; this flag just gates the loop
    # itself, and the tick is how often the loop wakes to check whether a scan
    # is due. Single-scanner assumption: run one API replica with this enabled.
    # Coordinated across replicas by a Postgres advisory lock (leader election),
    # so it is safe to leave enabled on every replica: only the lock holder runs
    # a scan cycle each tick. This flag still gates whether *this* replica
    # participates at all.
    maintenance_scanner_enabled: bool = True
    maintenance_scan_tick_s: float = 900.0
    # How often the expensive orphan/glob tier runs (cheap metadata runs every
    # due cycle); seconds. Default weekly.
    maintenance_deep_scan_interval_s: float = 7 * 86400.0

    # Job scheduler. When enabled, a background loop in the API lifespan runs saved
    # queries on their cron schedules. Like the maintenance scanner it is
    # coordinated across replicas by a Postgres advisory lock (leader election), so
    # it is safe to leave enabled on every replica: only the lock holder dispatches
    # each tick. The tick is how often the loop wakes to check for due schedules,
    # and so also the finest effective cadence (60s => at most once per minute).
    scheduler_enabled: bool = True
    scheduler_tick_s: float = 60.0

    # Catalog storage-backend migration runner. When enabled, a background loop in
    # the API lifespan advances in-progress catalog migrations (copy + path-rewrite
    # + re-register Iceberg tables onto a new backend, then atomic cutover). Like
    # the scheduler/scanner it is coordinated across replicas by a Postgres
    # advisory lock, so it is safe to leave enabled on every replica. The tick is
    # how often the loop wakes to claim and advance a migration.
    migration_runner_enabled: bool = True
    migration_runner_tick_s: float = 30.0
    # How long the old backend's data is retained after a successful cutover before
    # the deferred cleanup sweep drops the source Polaris catalog. Gives a window
    # to roll back (reverse-migrate) if a problem surfaces post-cutover.
    migration_retention_days: int = 7

    # ── Audit log ─────────────────────────────────────────────────────────────
    # Days an access audit event is kept before a daily purge deletes it; 0 keeps
    # every event. A year, as Snowflake's and Databricks' audit history keep.
    audit_retention_days: int = Field(default=365, ge=0)

    # ── Lineage ───────────────────────────────────────────────────────────────
    # How long a relationship goes unconfirmed before the graph says so. Applied
    # per producer, not per relationship: an import that stopped running ages out
    # on its own while a query still confirming the same pair keeps the edge
    # current. Stale edges are marked, never removed — the claim is "nobody has
    # re-asserted this lately", not "this is wrong". 0 turns the concept off, for
    # an operator who would rather DuckHaven made no judgement about age.
    lineage_stale_after_days: int = 30

    # ── SQL sessions (dbt/dlt session layer) ──────────────────────────────────
    # The whole session surface — and thus the relaxed statement policy — is
    # OFF by default: an operator enables it only after deploying the hardened
    # agent (sandbox-before-relaxed-policy). Idle sessions are reaped after
    # sql_session_idle_timeout_s of inactivity; every session is force-closed at
    # sql_session_max_lifetime_s. The reaper is a leader-elected loop like the
    # scheduler/scanner. sql_session_open_timeout_s bounds how long the open
    # endpoint waits for the agent's SESSION_OPENED ack.
    sql_sessions_enabled: bool = False
    sql_session_idle_timeout_s: float = 900.0
    sql_session_max_lifetime_s: float = 14400.0
    sql_session_reaper_tick_s: float = 30.0
    sql_session_open_timeout_s: float = 30.0
    # Total budget the open endpoint holds a request for when compute has to start
    # first, cold start included; sql_session_open_timeout_s still bounds the warm
    # path once an agent is bound. Deliberately ONE number for every backend: no
    # client-visible behaviour may depend on whether a deployment provisions Docker
    # containers (seconds) or ACI groups (30-60s). There is nothing provider-specific
    # to wait on in any case -- provision() returns as soon as the create call is
    # issued and readiness is the agent dialing home -- so this is a
    # client-experience number, not a backend one. 45s sits under the connector's
    # 60s socket timeout with margin, since that client sends one un-retried POST.
    sql_session_wait_timeout_s: float = 45.0
    # Ceiling on what a client may ask for via `wait_timeout_s`.
    sql_session_max_wait_timeout_s: float = 120.0
    # A row stuck in `opening` past this deadline (agent never acked SESSION_OPENED)
    # is reaped as `open_timeout`, freeing any slot the agent did acquire. Must
    # exceed sql_session_open_timeout_s so a merely-slow open isn't reaped mid-flight.
    sql_session_opening_deadline_s: float = 120.0
    # Object-storage path segment for a session's scoped staging area
    # (<catalog root>/<segment>/<session_id>/); the statement policy confines
    # COPY/read_* to this prefix.
    sql_session_staging_prefix_segment: str = "_staging"
    # Lifetime of the presigned staging PUT/GET URLs handed out by
    # POST /sql/sessions/{id}/staging-files. Long enough to upload + run the load.
    sql_session_staging_url_ttl_s: float = 900.0
    # Statement deadlines, enforced by the same reaper loop. A statement the agent
    # has not acked within sql_statement_ack_deadline_s is failed as undelivered —
    # this bounds a lost EXEC_STATEMENT frame in seconds rather than never (#156).
    # Applies only to agents advertising the "statement_ack" protocol feature;
    # statements on older agents fall back to the timeout bound below.
    sql_statement_ack_deadline_s: float = 15.0
    # Slack over a statement's own timeout_s before the server declares it lost.
    # Must comfortably exceed the reaper tick so the agent's own timeout (and its
    # QUERY_DONE) always wins the race for a statement that is merely slow.
    sql_statement_timeout_grace_s: float = 30.0
    # Fallback budget for statements with no recorded timeout_s (rows predating
    # the column). Mirrors the agent's own default.
    sql_statement_default_timeout_s: float = 600.0
    # How long the statement endpoints hold a request waiting for the statement to
    # finish, so a client learns of completion when it happens rather than on its
    # next poll. Measured: a client polling on its own backoff observed a 646ms
    # statement at 812ms and spent four round trips doing it; roughly half of
    # DuckHaven's per-statement overhead was the client sleeping (#289).
    #
    # Much shorter than sql_session_wait_timeout_s on purpose — that one waits on a
    # cold container start, this one on a statement whose median is under a second.
    # 10s also sits well inside the 60s idle default of nginx and most load
    # balancers, so no proxy in front of the API has to be retuned for it.
    sql_statement_wait_timeout_s: float = 10.0
    # Ceiling on what a client may ask for via `wait_timeout_s`.
    sql_statement_max_wait_timeout_s: float = 60.0
    # Rows returned on the statement response itself, so a client that reads its
    # result does not need a second call to GET /queries/{id}/rows. That call is
    # otherwise unavoidable rather than optional: the column names arrive with the
    # rows, so even a client that only wants the result's shape has to make it.
    #
    # On by default, because the round trip it removes is paid by every client
    # including ones that will never know the field exists. A request may still ask
    # for a different number, or 0 to opt out. Bounded because a statement response
    # is not a bulk transport -- a result larger than this pages from here as usual.
    sql_statement_first_page_limit: int = 200
    # Largest result a statement response carries whole as Arrow, when the request
    # asks for it with `inline_format: "arrow"`: checked against the result file
    # before reading it, and against the Arrow stream while encoding it. A bigger
    # result is read from GET /queries/{id}/result instead. Small, because the
    # stream travels base64 in JSON, a third larger: past a few hundred KB the
    # extra bytes cost more than the round trip they save on an ordinary link.
    sql_statement_inline_arrow_max_bytes: int = 262_144

    # ── Result cache ──────────────────────────────────────────────────────────
    # A repeated read is answered from an earlier run's result while every table
    # it read is unchanged (docs/querying/result-cache.md). On by default; turning
    # this off overrides every workspace's own toggle.
    result_cache_enabled: bool = True
    # Budget for deciding whether a query is a hit: parsing it, asking the catalogs
    # for table versions, reading the entry. Past it the query simply runs, as it
    # would without the cache.
    result_cache_lookup_timeout_s: float = 1.0
    # GET /workspaces/{workspace}/metadata?columns=true describes tables on an agent;
    # a request covering more tables than this is refused and asked to narrow.
    metadata_columns_max_tables: int = 1000
    # Results up to this size are copied into Postgres, so a hit needs no running
    # agent; larger ones stay in the agent's result file.
    result_cache_inline_max_bytes: int = 1024 * 1024
    # Ceilings on inline result bytes, per workspace and in total. Past them the
    # entries least worth keeping go first.
    result_cache_inline_workspace_max_bytes: int = 256 * 1024 * 1024
    result_cache_inline_total_max_bytes: int = 2 * 1024 * 1024 * 1024
    # An entry not hit for this long expires; each hit restarts the clock.
    result_cache_ttl_hours: float = 24.0
    # No entry outlives this, however often it is hit.
    result_cache_max_age_hours: float = 168.0
    # An entry younger than this is never evicted for space: it has not had the
    # chance to prove whether it is worth keeping.
    result_cache_min_lease_s: float = 600.0
    # The time zone assumed for a run whose agent is not chosen yet (the elastic
    # pool, an auto-picked agent that is not connected). A different real time zone
    # only costs a miss: entries record the zone they were computed in.
    result_cache_assumed_timezone: str = "UTC"
    result_cache_sweep_interval_s: float = 300.0

    # ── Dashboards ────────────────────────────────────────────────────────────
    # How many of one dashboard view's queries run at once on an agent where it
    # takes no batches. Where it does, a view's queries go in as few batches as
    # dashboard_batch_max_queries allows, and this many of those run at once.
    dashboard_max_inflight: int = 4
    # The most queries in one batch. The agent protocol carries at most 20.
    dashboard_batch_max_queries: int = 20

    # ── Compute (scale-to-zero agents) ────────────────────────────────────────
    # Every agent is provisioned on demand by the control plane and terminated when
    # idle. The reaper is a leader-elected loop like the scheduler/scanner.
    # `elastic_provider` selects the compute backend: "docker" creates containers on
    # one host (the bundled compose stacks), "azure_aci" provisions Azure Container
    # Instances, and "null" is a no-op backend for tests. An agent is terminated
    # when it has been idle (no work dispatched) for elastic_idle_timeout_s AND has
    # no in-flight queries or open SQL sessions; it is force-terminated at
    # elastic_max_lifetime_s once its work drains. A row stuck `provisioning` past
    # elastic_provisioning_deadline_s (the agent never dialed home) is failed and
    # its instance cleaned up.
    elastic_provider: str = "docker"
    # The wss:// URL a provisioned agent dials home to. Provisioning has no request
    # to derive it from, so it must be configured. Unused by the "null" backend.
    elastic_control_plane_url: str | None = None
    # Apache Polaris URL a provisioned agent attaches catalogs against. An agent
    # outside the API's network (e.g. ACI) cannot use its in-cluster
    # polaris_base_url, so this is the externally reachable Polaris endpoint.
    # Falls back to polaris_base_url.
    # The agent authenticates with polaris_client_id / polaris_client_secret.
    elastic_agent_polaris_base_url: str | None = None
    # Hosts an agent may name as its own result server address (RESULT_ADVERTISE_HOST),
    # comma-separated. The API sends requests there, so by default it uses only the
    # address the compute backend reports.
    agent_result_host_allowlist: Annotated[list[str], NoDecode] = []
    elastic_idle_timeout_s: float = 900.0
    elastic_max_lifetime_s: float = 14400.0
    elastic_provisioning_deadline_s: float = 300.0
    elastic_reaper_tick_s: float = 30.0
    # Cap on concurrent elastic agents per pool_key; ensure_agent will not
    # provision beyond it (a cost guardrail). Phase 1 keeps this at 1.
    elastic_max_agents_per_pool: int = 1
    # Work parked waiting for compute to take it (queued, no agent yet). A cold start
    # parks a burst of runs; a stuck client or a looping assistant could park
    # thousands, each re-read by the reaper and every binder pass. Past either cap a
    # new run is refused with 429 (this workspace's cap) or 503 (the global one) and a
    # Retry-After, instead of piling up. 0 means unlimited. Approximate under
    # concurrency: replicas count independently, so a burst can overshoot a little.
    compute_queue_max_per_workspace: int = Field(default=100, ge=0)
    compute_queue_max_total: int = Field(default=500, ge=0)
    # How long a parked run may wait before the reaper fails it. Unset, it is the
    # provisioning deadline, which is the longest an agent can be on its way. Below
    # that, a run can fail while the agent it waits for is still starting.
    compute_queue_wait_timeout_s: float | None = Field(default=None, gt=0)
    # How many parked runs are bound per pass when an agent registers, oldest first.
    # Binding is serial and the agent's own admission queue is 100 deep, so one pass
    # should not hand it more than it can take.
    compute_bind_batch_size: int = Field(default=50, ge=1)

    @property
    def agent_polaris_base_url(self) -> str:
        """The Polaris address an agent attaches against, which an agent outside the
        control plane's network cannot take from its in-cluster ``polaris_base_url``.

        The one definition for every agent: the control plane vends it in each
        dispatch frame, and the elastic backends put it in the agent's env."""
        return self.elastic_agent_polaris_base_url or self.polaris_base_url

    @property
    def compute_queue_wait_s(self) -> float:
        """The wait a parked run gets before it is failed, whichever way it is set."""
        if self.compute_queue_wait_timeout_s is not None:
            return self.compute_queue_wait_timeout_s
        return self.elastic_provisioning_deadline_s

    # Size used when nothing names one: pool-triggered provisioning, and a restart
    # of an agent whose row predates per-agent sizing. Provider-independent -- an
    # elastic agent is the same container everywhere, and the platform ceiling is
    # enforced separately by the backend (see services/compute/pricing.py).
    elastic_default_cpu: float = 2.0
    elastic_default_memory_gb: float = 4.0
    # Extra environment for every provisioned agent, as a JSON object. An agent gets
    # only what the backend sets, so this is the one way to tune anything else on
    # it -- SANDBOX_DISABLED_FILESYSTEMS is the realistic case. Applied after the
    # backend's own variables, so it can override them.
    elastic_agent_env: dict[str, str] = {}
    # Azure Container Instances backend (used when elastic_provider="azure_aci").
    # The subscription/resource-group DuckHaven provisions agent container groups
    # into, and the region. Credentials come from the ambient identity
    # (DefaultAzureCredential: managed identity in Azure, env vars locally).
    elastic_azure_subscription_id: str | None = None
    elastic_azure_resource_group: str | None = None
    elastic_azure_location: str = "eastus"
    # Subnet the agent container groups are injected into, as a full ARM resource id.
    # Required by the azure_aci backend: Container Instances offers either a public IP
    # with a DNS label or subnet injection with a private address, never both, and
    # DuckHaven takes the latter so an agent's result server is reachable only from the
    # control plane's own network. The subnet must be delegated to
    # Microsoft.ContainerInstance/containerGroups.
    elastic_azure_subnet_id: str | None = None
    # Azure Container Instances pay-as-you-go rates, surfaced so the UI shows the
    # hourly cost of a size before it is created. Defaults are
    # approximate Linux/eastus list prices — override per region/agreement.
    elastic_azure_price_vcpu_hour: float = 0.0486
    elastic_azure_price_memory_gb_hour: float = 0.0054
    # The currency the two rates above are quoted in. Azure publishes retail prices
    # per billing currency, so whoever copies those figures off the pricing page is
    # copying them in one specific currency. It sits with the rates rather than
    # being a global setting because it describes them: a provider that prices
    # nothing has no currency, and the UI then shows no cost at all rather than
    # putting a cloud symbol on hardware the operator already owns.
    elastic_azure_price_currency: str = "USD"
    # Docker Engine backend (used when elastic_provider="docker"), for a single-host
    # deployment. The daemon is addressed over TCP rather than a mounted socket, so
    # the API container holds no socket file; in the shipped topology that endpoint
    # is a docker-socket-proxy allowing only container and image calls. Read
    # docs/compute/elastic-docker.md before enabling it -- the proxy
    # filters paths, not request bodies.
    elastic_docker_host: str = "tcp://docker-socket-proxy:2375"
    # The user-defined network agents are attached to. On the bundled stack this is
    # the isolated `duckhaven_internal`, which is what keeps an agent's result server
    # reachable from the control plane and from nowhere else.
    elastic_docker_network: str = "duckhaven_internal"
    # Host capacity held back from agent sizing, for the control plane and its
    # dependencies -- on a single box the API, Postgres, Polaris and the object store share the
    # machine an agent is provisioned onto, so offering the whole host as an agent
    # size would let one query starve the stack running it. Subtracted from what
    # `docker info` reports to give the maximum the UI offers.
    elastic_docker_reserve_cpu: float = 1.0
    elastic_docker_reserve_memory_gb: float = 2.0
    # Pull credentials for a private registry hosting the agent image (e.g. ACR).
    # ACI cannot pull a private image without them; leave unset for a public image.
    #
    # The credential is a user-assigned managed identity, given as a full ARM
    # resource id: it is assigned to the container group, which then pulls as
    # itself. The identity needs AcrPull on the registry. There is deliberately no
    # username/password alternative -- a registry password would have to be stored,
    # rotated, and would sit in plain text in every agent's container group spec.
    # ACI supports only user-assigned identities for image pull, not system-assigned.
    elastic_registry_server: str | None = None
    elastic_registry_identity_id: str | None = None

    # ── High availability (multi-replica control plane) ───────────────────────
    # Identity of this API replica and the URL peers use to reach it for
    # inter-replica agent-dispatch forwarding. The defaults make a single-replica
    # deploy forward to itself, i.e. behave exactly as a single node.
    #
    # Set either to "auto" to have the replica derive it at startup. That is required
    # on platforms that give every replica of an app identical configuration and no
    # individually addressable hostname — Azure Container Apps is one. There, a static
    # value would make every replica claim the same owner_url on an agent row, and
    # services/agent_dispatch.send_to_agent would see its own URL recorded as the owner
    # and give up instead of forwarding, silently failing any query that landed on a
    # replica not holding that agent's socket.
    replica_id: str = "api"
    replica_internal_url: str = "http://localhost:8000"
    # Shared secret guarding the network-private /internal/* forwarding endpoints.
    # When unset, peer forwarding is disabled (single-replica mode); an agent on
    # another replica is then simply treated as unreachable.
    internal_api_secret: str | None = None
    # An agent counts as connected cluster-wide if it owns a replica AND has
    # pinged within this window. The TTL covers a replica that died without
    # clearing its ownership rows.
    agent_presence_ttl_s: float = 90.0
    # How often the presence sweeper looks for agents whose watermark went stale
    # without a clean disconnect (a crashed replica, a lost network) and closes
    # their lifecycle trail, so the monitoring timeline stops showing them as up.
    agent_presence_sweep_interval_s: float = 30.0
    # SQLAlchemy connection pool. pool_pre_ping discards connections to a failed
    # Postgres primary after failover so the app reconnects transparently; the
    # sizing bounds per-replica connections against the Postgres max.
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_recycle_s: int = 1800
    # How the database connection authenticates. "password" takes the credential
    # from database_url, which is every self-hosted deployment. "entra" leaves the
    # password out of the URL entirely and has the driver present a Microsoft Entra
    # access token instead, fetched from the ambient managed identity per
    # connection — tokens expire, so there is nothing durable to store, and
    # database_url carries only the user (the managed identity's name) and host.
    # Requires the server to have Entra authentication enabled and a database role
    # created for that identity.
    db_auth_mode: Literal["password", "entra"] = "password"
    # Token audience for db_auth_mode="entra". This is the fixed scope Azure
    # Database for PostgreSQL accepts; it is a setting only so a sovereign cloud
    # (which uses a different audience) does not need a code change.
    db_entra_scope: str = "https://ossrdbms-aad.database.windows.net/.default"

    # Prometheus metrics exposition at GET /api/metrics. Unauthenticated like the
    # health endpoints (Prometheus scrapers carry no session cookie); keep it on
    # the internal network. Set false to remove the endpoint entirely.
    metrics_enabled: bool = True
    # How long the per-agent monitoring page can look back. Agent samples are rolled
    # up to one row per agent per minute (~1.4k rows/agent/day), so a week costs
    # ~10k rows per agent — cheap enough to keep well past the 24h the UI offers,
    # which leaves room to widen the window without losing the history first.
    agent_metrics_retention_hours: float = 168.0

    # ── AI data assistant ─────────────────────────────────────────────────────
    # A governed, model-agnostic chat assistant that browses catalog metadata and
    # runs SQL as a service-account principal, through the same REST chokepoints as
    # any other client. Disabled by default; enabling it configures a model and
    # creates the "assistant" service account on startup. What that account may
    # reach stays an admin decision: it starts with no workspace membership and no
    # grants, and the panel says so until one is given.
    assistant_enabled: bool = False
    # Pydantic AI model string, e.g. "anthropic:claude-sonnet-5",
    # "openai:gpt-4o", or "mistral:mistral-large-latest". No provider is assumed;
    # for OpenAI-compatible endpoints (Ollama, vLLM, Azure) set the base URL below
    # and use an "openai:<model>" string. Provider API keys come from the standard
    # provider env vars (ANTHROPIC_API_KEY/OPENAI_API_KEY/MISTRAL_API_KEY) unless
    # assistant_api_key is set.
    assistant_model: str = "anthropic:claude-sonnet-5"
    # OpenAI-compatible base URL (Ollama/vLLM/Azure/…). When set, the model routes
    # through the OpenAI protocol against this endpoint (keyless self-hosted path).
    assistant_openai_base_url: str | None = None
    # Explicit API key for the configured model. Optional: hosted providers fall
    # back to their standard env var; keyless endpoints (Ollama) need nothing.
    assistant_api_key: str | None = None
    # Lifetime of the ephemeral PAT minted for each assistant turn's loopback
    # calls. It must comfortably exceed the longest plausible turn (bounded by
    # assistant_request_limit × per-query timeout), because the same token is used
    # for every loopback call in the turn; otherwise late calls would 401. A
    # crash-orphaned credential still expires harmlessly within this window.
    assistant_pat_ttl_s: int = 3600
    # Max concurrent assistant runs per API process, capping how much the shared
    # event loop can be occupied by (potentially slow) LLM turns.
    assistant_max_concurrency: int = 4
    # Of those, how many one person may have running at once, so one person's tabs
    # cannot take every slot. Also per API process.
    assistant_max_concurrency_per_user: int = 2
    # Hard cap on model requests within a single turn — stops a model stuck in a
    # tool loop from running queries and burning tokens indefinitely while holding
    # a concurrency slot. Enforced via Pydantic AI UsageLimits.
    assistant_request_limit: int = 20
    # Cap on model output tokens per turn — a coarse cost guard for self-hosters
    # bringing their own API keys.
    assistant_max_output_tokens: int = 4096
    # Coarse guard against unbounded history: only the most recent N turns are
    # replayed to the model, so per-turn cost stays bounded and a long conversation
    # doesn't eventually overflow the context window. Older turns are dropped.
    assistant_history_turn_cap: int = 40
    # Result-sample caps fed into model context (never the full Parquet payload).
    assistant_result_row_cap: int = 100
    assistant_result_byte_cap: int = 32_768
    # Include prompt/SQL/result content on assistant trace spans (gen_ai semconv).
    # Off means spans keep roles, token usage, tool names, timing, and status only.
    assistant_trace_include_content: bool = True
    # Whether the assistant knows what DuckHaven is. Off restores exactly the
    # instructions it had before, which is the complete revert with no rollback
    # needed — at the cost of an assistant that answers product questions from
    # general knowledge of other platforms.
    assistant_docs_enabled: bool = True
    # Where the page bodies live. The image copies docs/ to /app/docs; point this
    # at the repo's docs/ when running from a source checkout (`make dev-api`
    # does). If it is absent the index block and the docs tools are both withheld,
    # so the assistant never advertises pages it cannot open.
    assistant_docs_dir: Path = Path("/app/docs")
    # Cap on a single page returned by read_doc_page (~5k tokens). The longest
    # few pages exceed it and come back cut off, with a marker saying how much is
    # missing so a truncated page is not mistaken for a complete one.
    assistant_docs_max_page_chars: int = 20_000
    # Default number of pages search_docs returns; the tool clamps its own
    # argument to 1-10 regardless.
    assistant_docs_search_limit: int = 5
    # Public documentation site, used to cite a page the assistant read. Pages
    # are cited at the version this build shipped with, not at latest. Keep it in
    # step with zensical.toml's site_url, which is what docs/llms.txt is built from.
    docs_site_url: str = "https://tamasmrtn.github.io/duckhaven"

    # ── MCP server ────────────────────────────────────────────────────────────
    # A Model Context Protocol endpoint at /mcp, so an external AI agent (Claude
    # Code, Claude Desktop, Cursor) can browse metadata, run governed SQL and use
    # the semantic layer. Every tool call goes through the same REST API as any
    # other client, authenticated with the caller's own access token — so it is a
    # second front door onto the existing enforcement, not a new one.
    #
    # On by default, unlike the assistant: it needs no model, no API key and no
    # service account, and it can reach nothing the caller's token could not
    # already reach through /api. Set false to remove the endpoint (503).
    mcp_enabled: bool = True
    # Whether run_sql may execute non-SELECT statements. Off by default because
    # DuckHaven's only write-approval mechanism is the assistant's in-conversation
    # approve/deny panel, which a generic MCP client has no equivalent for — so a
    # write here would run unattended. Turning it on does not widen what a token
    # can do (the SQL guard and catalog grants still apply); it stops refusing
    # locally what the REST API would have accepted.
    mcp_allow_writes: bool = False
    # Whether an MCP client may save dashboard drafts, with save_dashboard_draft
    # and add_widget_to_draft. A draft changes nothing a reader sees until an
    # owner publishes it, so this is on; it is checked again on every call.
    mcp_allow_dashboard_drafts: bool = True
    # Limits on those saves, per person and workspace: how many dashboards may
    # hold a draft last saved over MCP, and how many saves an hour may make.
    mcp_dashboard_drafts_per_user: int = 25
    mcp_dashboard_draft_saves_per_hour: int = 30
    # Per-call ceiling on how long run_sql waits for a query, mirroring the
    # assistant's. A query still running at the deadline is cancelled rather than
    # left to occupy an agent.
    mcp_query_timeout_s: float = 120.0
    # Result-sample caps fed back to the calling agent. The full result stays
    # available through get_query_result's cursor, a page at a time.
    mcp_result_row_cap: int = 100
    mcp_result_byte_cap: int = 32_768

    # ── OIDC SSO (Part A) ─────────────────────────────────────────────────────
    # When enabled, the login page shows a "Sign in with SSO" button and the
    # /auth/oidc/* endpoints are live. Local accounts keep working regardless so
    # the break-glass admin is never locked out if the IdP is down.
    oidc_enabled: bool = False
    oidc_label: str = "SSO"
    # The IdP discovery document, e.g. https://idp.example.com/.well-known/openid-configuration
    oidc_server_metadata_url: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    oidc_scopes: str = "openid email profile groups"
    # Claim in the ID token holding the user's group memberships.
    oidc_groups_claim: str = "groups"
    # Maps IdP group value -> DuckHaven global role (e.g. {"dh-admins": "admin"}).
    # The highest-privilege matched role wins; unmatched users default to "user".
    # NoDecode: parse the env value ourselves (see the validator) so a blank
    # passthrough value coerces to {} instead of failing JSON decoding on boot.
    oidc_group_role_map: Annotated[dict[str, str], NoDecode] = {}
    # Public base URL the IdP redirects back to (scheme+host), used to build the
    # callback. When unset, derived from the incoming request.
    oidc_redirect_base_url: str | None = None
    # Multiple OIDC providers as a JSON list (each a button on the login page).
    # Takes precedence over the single-provider fields above; see
    # effective_oidc_providers(). Example:
    # OIDC_PROVIDERS=[{"id":"entra","label":"Microsoft","server_metadata_url":"…",
    #   "client_id":"…","client_secret":"…"}]
    oidc_providers: Annotated[list[OidcProvider], NoDecode] = []

    @model_validator(mode="after")
    def _resolve_replica_identity(self) -> Settings:
        """Fill in this replica's identity when either setting is ``auto``.

        ``replica_id`` only has to be distinct and recognisable in logs, so the
        platform's replica name is ideal and the hostname is a fine fallback.
        ``replica_internal_url`` has to be *reachable by peers*, which means the
        container's own address and the port it listens on — not any ingress hostname,
        which would load-balance the forward back to an arbitrary replica.
        """
        if self.replica_id == REPLICA_AUTO:
            self.replica_id = os.environ.get("CONTAINER_APP_REPLICA_NAME") or socket.gethostname()
        if self.replica_internal_url == REPLICA_AUTO:
            self.replica_internal_url = f"http://{_own_address()}:{REPLICA_INTERNAL_PORT}"
        return self

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, v: object) -> object:
        """Accept ``info`` as well as ``INFO``."""
        return v.upper() if isinstance(v, str) else v

    @field_validator("default_runtime")
    @classmethod
    def _check_default_runtime(cls, v: str) -> str:
        """Refuse to start on a default that auto-provisioning could not honour."""
        runtime = get_runtime(v)
        if runtime is None:
            raise ValueError(f"unknown runtime {v!r}; known: {', '.join(RUNTIMES)}")
        if runtime.status in ("beta", "retired"):
            raise ValueError(f"runtime {v!r} is {runtime.status} and cannot be the default")
        return v

    @field_validator("agent_result_host_allowlist", mode="before")
    @classmethod
    def _parse_result_host_allowlist(cls, v: object) -> object:
        if isinstance(v, str):
            return [host.strip().lower() for host in v.split(",") if host.strip()]
        return v

    @field_validator("oidc_providers", mode="before")
    @classmethod
    def _parse_oidc_providers(cls, v: object) -> object:
        """Parse the provider list from its env string (NoDecode); blank -> []."""
        if v is None or (isinstance(v, str) and not v.strip()):
            return []
        if isinstance(v, str):
            return json.loads(v)
        return v

    def effective_oidc_providers(self) -> list[OidcProvider]:
        """The providers to offer: the explicit list, or the single-provider
        fields synthesized into one provider (id ``sso``) for back-compat."""
        if self.oidc_providers:
            return self.oidc_providers
        if self.oidc_enabled and self.oidc_server_metadata_url and self.oidc_client_id:
            return [
                OidcProvider(
                    id="sso",
                    label=self.oidc_label,
                    server_metadata_url=self.oidc_server_metadata_url,
                    client_id=self.oidc_client_id,
                    client_secret=self.oidc_client_secret or "",
                    scopes=self.oidc_scopes,
                    groups_claim=self.oidc_groups_claim,
                    group_role_map=self.oidc_group_role_map,
                )
            ]
        return []

    @field_validator("oidc_group_role_map", mode="before")
    @classmethod
    def _parse_group_role_map(cls, v: object) -> object:
        """Parse the group->role map from its env string ourselves (NoDecode).

        Compose passes ``OIDC_GROUP_ROLE_MAP`` through as an empty string when an
        operator enables SSO without a group map; an empty string is not valid
        JSON, so coerce blank to ``{}`` and JSON-decode anything else, rather
        than crashing on boot."""
        if v is None or (isinstance(v, str) and not v.strip()):
            return {}
        if isinstance(v, str):
            return json.loads(v)
        return v

    # ── LDAP / Active Directory (Part A, secondary) ───────────────────────────
    ldap_enabled: bool = False
    ldap_server_uri: str | None = None  # ldaps://dc.example.com or ldap://...
    ldap_use_start_tls: bool = False
    ldap_bind_dn: str | None = None  # service account for search
    ldap_bind_password: str | None = None
    ldap_user_search_base: str | None = None
    ldap_user_filter: str = "(mail={email})"  # {email} is substituted, escaped
    ldap_email_attr: str = "mail"
    ldap_name_attr: str = "displayName"
    ldap_group_attr: str = "memberOf"
    # Maps a group DN -> DuckHaven global role.
    ldap_group_role_map: dict[str, str] = {}
    ldap_tls_ca_cert: str | None = None  # path to CA bundle for ldaps/STARTTLS
    ldap_timeout_s: float = 10.0


settings = Settings()
