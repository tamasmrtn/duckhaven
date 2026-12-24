import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.config import Settings, settings
from api.db.session import async_session_factory
from api.metrics import PrometheusMiddleware
from api.openapi import apply_conventions, error_body, operation_id
from api.routers import (
    agents,
    agents_ws,
    assistant,
    auth,
    catalogs,
    dashboards,
    grants,
    health,
    internal,
    lineage,
    maintenance,
    metadata,
    oidc,
    queries,
    schedules,
    schemas,
    search,
    semantic,
    setup,
    sql_sessions,
    system_catalog,
    worksheets,
    workspaces,
)
from api.routers import (
    metrics as metrics_router,
)
from api.routers.admin import agent_access as admin_agent_access
from api.routers.admin import agents as admin_agents
from api.routers.admin import audit as admin_audit
from api.routers.admin import maintenance as admin_maintenance
from api.routers.admin import service_accounts as admin_service_accounts
from api.routers.admin import storage as admin_storage
from api.routers.admin import users as admin_users
from api.services import agent_http, polaris_access
from api.services.agent_dispatch import drain_local_agents
from api.services.agent_telemetry import rollup_writer
from api.services.assistant.identity import ASSISTANT_EMAIL
from api.services.assistant.knowledge.sync import sync_corpus
from api.services.audit import AuditContextMiddleware
from api.services.bootstrap import ensure_assistant_service_account
from api.services.catalog_backends import (
    CatalogBackendBadRequest,
    CatalogBackendConflict,
    CatalogBackendError,
    CatalogBackendNotFound,
)
from api.services.catalog_backends.ducklake import dispose_engine as dispose_ducklake_engine
from api.services.mcp.server import MCP_PATH, mcp_asgi_app, mcp_session_manager
from api.services.oidc import register_oidc
from api.services.polaris import (
    PolarisBadRequestError,
    PolarisClient,
    PolarisError,
    PolarisNotFoundError,
)
from api.services.rbac import seed_roles
from api.services.system_catalog.store import dispose_engine as dispose_system_catalog_engine
from api.services.text_safety import clean_json
from api.telemetry import setup_telemetry
from duckhaven_shared.telemetry import LOG_FORMAT, install_log_correlation


def _stale_setting(name: str) -> bool:
    """Whether the removed setting ``name`` is still configured."""
    if os.environ.get(name):
        return True
    env_file = Settings.model_config.get("env_file")
    if not env_file:
        return False
    try:
        for line in Path(env_file).read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() == name and value.strip():
                return True
    except OSError:
        # No dotenv file, or unreadable — the environment check above stands.
        return False
    return False


def _warn_of_default_store_login() -> None:
    # Only the compose files put the bundled store's login in the environment.
    if os.environ.get("S3_SECRET_KEY") == "duckhaven":
        logging.getLogger(__name__).warning(
            "The bundled object store uses its published default login. Set "
            "OBJECT_STORE_SECRET_KEY before anything but this host can reach it."
        )


def _configure_logging() -> None:
    """Give the root logger one handler with LOG_FORMAT, at LOG_LEVEL.

    uvicorn configures only its own loggers and leaves the root logger without a
    handler, so module-level logs (scanner leadership, cross-replica dispatch
    warnings, Polaris errors) need one here; uvicorn's loggers don't propagate, so
    this won't double-log access. ``force=True`` is load-bearing: the MCP SDK
    installs its own ``%(message)s`` root handler when the server is built at
    import time, and without it this call would find that handler and do nothing,
    leaving the API with no timestamp, level or trace id, and LOG_LEVEL ignored.
    """
    logging.basicConfig(level=settings.log_level, format=LOG_FORMAT, force=True)
    # basicConfig has no filter= param; attach trace_id/span_id correlation now.
    install_log_correlation()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    _configure_logging()

    # Migrations have already run (api.entrypoint) by the time the app
    # starts, so the tables exist. Seed before serving traffic.
    async with async_session_factory() as db:
        await seed_roles(db)
        await ensure_assistant_service_account(db)
        # Load the shipped documentation into the search index. Keyed by a content
        # hash, so this is a no-op on every boot that is not a new release, and
        # best-effort: a replica must never fail to start over its docs cache.
        await sync_corpus(db)

    # The assistant's account is fixed now. Settings ignores unknown env vars, so a
    # deployment still setting the old one would silently keep it and wonder why its
    # grants stopped applying. Check the dotenv file as well as the environment:
    # pydantic-settings reads .env itself and never writes into os.environ, so an
    # operator who set it there is exactly the one this warning is for.
    if _stale_setting("ASSISTANT_SERVICE_ACCOUNT_SLUG"):
        logging.getLogger(__name__).warning(
            "ASSISTANT_SERVICE_ACCOUNT_SLUG is no longer used; the assistant always "
            "acts as %s. Grant that account the workspace access you want it to have.",
            ASSISTANT_EMAIL,
        )
    # Every agent is provisioned by the control plane now. A deployment that turned
    # elastic compute off, or still seeds a token for an agent it runs itself, gets
    # compute it did not ask for and an agent that can no longer enroll.
    for name in ("ELASTIC_COMPUTE_ENABLED", "AGENT_BOOTSTRAP_TOKEN"):
        if _stale_setting(name):
            logging.getLogger(__name__).warning(
                "%s is no longer used: every agent is provisioned by the control plane "
                "(ELASTIC_PROVIDER=%s). Agents you ran yourself cannot connect.",
                name,
                settings.elastic_provider,
            )

    _warn_of_default_store_login()

    register_oidc()

    # Readiness gate: flipped on at the end of startup, off again at shutdown so a
    # load balancer drains this replica before it stops.
    app.state.draining = False

    app.state.polaris_client = PolarisClient(
        base_url=settings.polaris_base_url,
        realm=settings.polaris_realm,
        client_id=settings.polaris_client_id,
        client_secret=settings.polaris_client_secret,
        principal=settings.polaris_principal,
        timeout_s=settings.polaris_http_timeout_s,
    )
    polaris_access.use_client(app.state.polaris_client)

    scanner_task: asyncio.Task | None = None
    if settings.maintenance_scanner_enabled:
        from api.services.maintenance.scanner import scanner_loop

        scanner_task = asyncio.create_task(
            scanner_loop(async_session_factory, app.state.polaris_client)
        )

    scheduler_task: asyncio.Task | None = None
    if settings.scheduler_enabled:
        from api.services.scheduler.scanner import scheduler_loop

        scheduler_task = asyncio.create_task(
            scheduler_loop(async_session_factory, app.state.polaris_client)
        )

    migration_task: asyncio.Task | None = None
    if settings.migration_runner_enabled:
        from api.services.migration.runner import migration_loop

        migration_task = asyncio.create_task(
            migration_loop(async_session_factory, app.state.polaris_client)
        )

    reaper_task: asyncio.Task | None = None
    if settings.sql_sessions_enabled:
        from api.services.sql_sessions.reaper import reaper_loop

        reaper_task = asyncio.create_task(reaper_loop(async_session_factory))

    # Unconditional: an agent's lifecycle trail is closed here when its replica died
    # without recording the disconnect, and this loop owns the metrics/lifecycle
    # retention purge.
    from api.services.agent_presence import presence_loop

    presence_task = asyncio.create_task(presence_loop(async_session_factory))

    # Unconditional: a deployment that turns the cache off still has entries to
    # expire and agent files to release.
    from api.services.result_cache.sweeper import sweeper_loop

    result_cache_task = asyncio.create_task(sweeper_loop(async_session_factory))

    # Unconditional: the audit log is always on, and so is its retention.
    from api.services.audit.retention import retention_loop

    audit_retention_task = asyncio.create_task(retention_loop(async_session_factory))

    # Creates its store if it can, and keeps retrying if it cannot: an install
    # without the database runs as before, and gets the copy once it exists.
    system_catalog_task: asyncio.Task | None = None
    system_metadata_task: asyncio.Task | None = None
    if settings.system_catalog_enabled:
        from api.services.system_catalog.metadata import metadata_loop
        from api.services.system_catalog.publisher import publisher_loop

        system_catalog_task = asyncio.create_task(publisher_loop(async_session_factory))
        system_metadata_task = asyncio.create_task(
            metadata_loop(async_session_factory, app.state.polaris_client)
        )

    from api.services.compute.reaper import reaper_loop as compute_reaper_loop

    compute_reaper_task = asyncio.create_task(compute_reaper_loop(async_session_factory))
    try:
        yield
    finally:
        # Stop reporting ready so the load balancer routes new work elsewhere,
        # then hand our agents to other replicas before tearing down.
        app.state.draining = True
        await drain_local_agents(async_session_factory)
        for task in (
            scanner_task,
            scheduler_task,
            migration_task,
            reaper_task,
            compute_reaper_task,
            presence_task,
            result_cache_task,
            audit_retention_task,
            system_catalog_task,
            system_metadata_task,
        ):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        from api.services.result_cache.service import drain_admissions

        await drain_admissions()
        await rollup_writer.drain()
        await app.state.polaris_client.aclose()
        await agent_http.aclose()
        await dispose_ducklake_engine()
        await dispose_system_catalog_engine()


logger = logging.getLogger(__name__)

# The browser-facing REST API. Mounted under /api on the outer app so it shares
# an origin with the SPA; owns the lifespan-managed PolarisClient state.
api_app = FastAPI(
    title="duckhaven-api",
    version=settings.app_version,
    lifespan=lifespan,
    generate_unique_id_function=operation_id,
    # setup_telemetry owns the exporter. Left on, FastAPI adds a second one from
    # the same OTEL_* environment and every span is processed and sent twice.
    telemetry={"auto_configure": False},
)


class NulInPathMiddleware:
    """Answer 404 to a path holding a NUL, before any handler looks it up.

    No resource is named with one, and a path segment goes to the database as a
    lookup key, where Postgres refuses a NUL: every route taking a workspace,
    catalog or table name would answer ``%00`` with a 500.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and "\x00" in scope["path"]:
            code = status.HTTP_404_NOT_FOUND
            response = JSONResponse(status_code=code, content=error_body(code, "Not Found"))
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


# Record request count/latency by route template (skips the /metrics scrape).
api_app.add_middleware(PrometheusMiddleware)

api_app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Short-lived signed cookie holding only the transient OIDC handshake state
# (state/nonce/PKCE verifier). Distinct from the app `session` cookie; this is
# the first real consumer of `secret_key`.
api_app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="dh_oidc",
    https_only=settings.cookie_secure,
    same_site="lax",
    max_age=600,
)

api_app.add_middleware(NulInPathMiddleware)

# Outermost, so every handler and exception handler below sees the request's
# audit context (request id, source address, and the actor once authenticated).
api_app.add_middleware(AuditContextMiddleware)


# Every 4xx and 5xx leaves through one of the three handlers below, so the body
# is the same shape whatever raised it. Handlers keep raising HTTPException as
# they always have; `error_body` normalises the detail they carry.
@api_app.exception_handler(StarletteHTTPException)
async def _http_error_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(exc.status_code, exc.detail),
        headers=getattr(exc, "headers", None),
    )


@api_app.exception_handler(RequestValidationError)
async def _validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    code = status.HTTP_422_UNPROCESSABLE_CONTENT
    # Each error echoes the input it rejected, and the input may hold a character
    # that cannot be written as UTF-8 (a lone surrogate): without this the 422
    # itself fails to render and the caller gets a 500 for a request it got wrong.
    errors = clean_json(jsonable_encoder(exc.errors()))
    return JSONResponse(status_code=code, content=error_body(code, errors))


@api_app.exception_handler(Exception)
async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """The envelope has to hold for a crash too, or it is not a contract.

    Without this, an uncaught exception leaves through Starlette's own handler as
    `text/plain` "Internal Server Error" -- the one response a client cannot
    parse, arriving exactly when it most needs to know what happened. The
    exception is logged with its traceback and none of it reaches the caller.
    """
    logger.exception("Unhandled error serving %s %s", request.method, request.url.path)
    code = status.HTTP_500_INTERNAL_SERVER_ERROR
    return JSONResponse(
        status_code=code,
        content=error_body(code, "The server failed to handle this request."),
    )


# Surface PolarisError escaping a route as a meaningful HTTP response instead of a
# bare 500. NotFound/BadRequest map to their natural client codes; everything else
# (server errors, conflicts, the base class) is an upstream failure -> 502.
@api_app.exception_handler(PolarisError)
async def _polaris_error_handler(_: Request, exc: PolarisError) -> JSONResponse:
    if isinstance(exc, PolarisNotFoundError):
        code = status.HTTP_404_NOT_FOUND
    elif isinstance(exc, PolarisBadRequestError):
        code = status.HTTP_422_UNPROCESSABLE_CONTENT
    else:
        code = status.HTTP_502_BAD_GATEWAY
    return JSONResponse(status_code=code, content=error_body(code, str(exc)))


# The same mapping for catalog-metadata failures from `services/catalog_backends`.
@api_app.exception_handler(CatalogBackendError)
async def _catalog_backend_error_handler(_: Request, exc: CatalogBackendError) -> JSONResponse:
    if isinstance(exc, CatalogBackendNotFound):
        code = status.HTTP_404_NOT_FOUND
    elif isinstance(exc, CatalogBackendBadRequest):
        code = status.HTTP_422_UNPROCESSABLE_CONTENT
    elif isinstance(exc, CatalogBackendConflict):
        code = status.HTTP_409_CONFLICT
    else:
        code = status.HTTP_502_BAD_GATEWAY
    return JSONResponse(status_code=code, content=error_body(code, str(exc)))


api_app.include_router(health.router, tags=["health"])
api_app.include_router(metrics_router.router, tags=["metrics"])
api_app.include_router(setup.router)
api_app.include_router(auth.router, prefix="/auth", tags=["auth"])
api_app.include_router(auth.me_router, tags=["auth"])
api_app.include_router(oidc.router, prefix="/auth/oidc", tags=["auth"])
api_app.include_router(workspaces.router, tags=["workspaces"])
api_app.include_router(search.router, tags=["search"])
api_app.include_router(catalogs.router, tags=["catalog"])
api_app.include_router(schemas.router, tags=["catalog"])
api_app.include_router(system_catalog.router, tags=["catalog"])
api_app.include_router(metadata.router, tags=["catalog"])
api_app.include_router(grants.router, tags=["grants"])
api_app.include_router(lineage.router, tags=["lineage"])
api_app.include_router(semantic.router, tags=["semantic"])
api_app.include_router(dashboards.router, tags=["dashboards"])
api_app.include_router(queries.router, tags=["queries"])
api_app.include_router(worksheets.router, tags=["worksheets"])
api_app.include_router(sql_sessions.router, tags=["sql-sessions"])
api_app.include_router(schedules.router, tags=["schedules"])
api_app.include_router(agents.router, tags=["agents"])
api_app.include_router(assistant.router, tags=["assistant"])
api_app.include_router(maintenance.router, tags=["maintenance"])
api_app.include_router(admin_agents.router, prefix="/admin", tags=["admin-agents"])
api_app.include_router(admin_agent_access.router, prefix="/admin", tags=["admin-agents"])
api_app.include_router(admin_storage.router, prefix="/admin", tags=["admin-storage"])
api_app.include_router(admin_users.router, prefix="/admin", tags=["admin-users"])
api_app.include_router(
    admin_service_accounts.router, prefix="/admin", tags=["admin-service-accounts"]
)
api_app.include_router(admin_maintenance.router, prefix="/admin", tags=["admin-maintenance"])
api_app.include_router(admin_audit.router, prefix="/admin", tags=["admin-audit"])

# Security schemes and the 401/403/404 responses every guard implies, derived from
# the routes above rather than hand-declared per endpoint.
apply_conventions(api_app)


# Everything the built app loads comes from its own origin: its scripts, styles,
# fonts and the Monaco editor worker, and every request it makes goes to /api.
# Styles allow 'unsafe-inline' because Monaco and Radix set them at runtime; that
# lets injected markup restyle the page but not run a script or reach another
# origin. data: covers the small images and fonts the build inlines.
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "worker-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)


class SPAStaticFiles(StaticFiles):
    """Serve index.html for client-side routes, so the router handles deep links
    and refreshes. Missing files that look like assets (anything with a file
    extension) return a real 404 instead of HTML, so broken asset URLs surface
    as errors rather than being masked as an HTTP 200 index.html.

    Caching follows the build's naming. index.html is revalidated on every load:
    without a Cache-Control a browser caches it heuristically for hours, and
    after an upgrade keeps loading asset hashes that no longer exist — a blank
    page. Files under assets/ carry a content hash in their name, so they never
    change and can be cached for good.

    index.html also carries the Content-Security-Policy: a policy governs the
    page its document loads, and index.html is the web app's only document. The
    API's /api/docs page gets none, since it loads Swagger UI from a CDN."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            last_segment = path.rsplit("/", 1)[-1]
            if exc.status_code == 404 and "." not in last_segment:
                response = await super().get_response("index.html", scope)
            else:
                raise
        if str(getattr(response, "path", "")).endswith("index.html"):
            response.headers["Cache-Control"] = "no-cache"
            if settings.csp_enabled:
                header = (
                    "Content-Security-Policy-Report-Only"
                    if settings.csp_report_only
                    else "Content-Security-Policy"
                )
                response.headers[header] = CONTENT_SECURITY_POLICY
        elif path.startswith("assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


class SecurityHeadersMiddleware:
    """Set two headers on every HTTP response. nosniff stops a browser from
    running a response as a type other than the one it was served as. A
    same-origin Referrer-Policy keeps the workspace and query names in the app's
    URLs from reaching the sites its links open."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "same-origin"
            await send(message)

        await self.app(scope, receive, send_with_headers)


@asynccontextmanager
async def _outer_lifespan(outer: FastAPI) -> AsyncIterator[None]:
    # Starlette does not run a mounted sub-app's lifespan, so drive it here.
    async with api_app.router.lifespan_context(api_app):
        # The lifespan owns the client but sets it on the inner app, and the agent
        # WebSocket is mounted on this one — so anything the WS path needs has to
        # be reachable from here as well. Lineage extraction reads a source
        # table's columns through it when it cannot resolve them from the SQL.
        outer.state.polaris_client = api_app.state.polaris_client
        # Same reason: the MCP endpoint's own lifespan never runs, and its
        # transport needs a live task group before it can serve a request.
        # Entered unconditionally — MCP_ENABLED is checked per request, so
        # toggling it never leaves the transport half-started.
        async with mcp_session_manager():
            yield


# Outer ASGI app: agent WebSocket at root (agents dial /agents/connect), the
# REST API under /api, the MCP endpoint at /mcp, and the built SPA at / (only
# present in the image).
app = FastAPI(lifespan=_outer_lifespan, telemetry={"auto_configure": False})
app.add_middleware(SecurityHeadersMiddleware)
app.include_router(agents_ws.router, tags=["agents"])
# Network-private inter-replica dispatch; never exposed past the internal network.
app.include_router(internal.router)
app.mount("/api", api_app)
# Exact routes rather than a mount: Streamable HTTP is one path that accepts
# POST, and a mount would only match *below* /mcp — redirecting the documented
# URL to /mcp/, which not every client follows on a POST. Registered before the
# SPA catch-all below, since Starlette matches routes in order.
#
# The trailing-slash form is registered too, and deliberately: without it the
# SPA catch-all answers `POST /mcp/` with its own 405 and `GET /mcp/` with
# index.html, so one stray character turns a working config into a client that
# reports the server as broken rather than as misaddressed.
for _mcp_path in (MCP_PATH, f"{MCP_PATH}/"):
    app.router.routes.append(Route(_mcp_path, endpoint=mcp_asgi_app))
if settings.static_dir.is_dir():
    app.mount("/", SPAStaticFiles(directory=settings.static_dir, html=True), name="ui")

# Instrument at module level: FastAPIInstrumentor injects middleware, which must
# be in place before the middleware stack is built at startup. Both apps need it
# — the outer app owns the agent WebSocket and /internal routes. No-op unless
# OTEL_EXPORTER_OTLP_ENDPOINT is set.
setup_telemetry(api_app, app)
