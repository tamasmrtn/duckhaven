"""Cross-component (Layer 2) harness: real API + real agent over the live
WebSocket control channel, against real Postgres + Polaris + object store.

Unlike the per-service integration suites this boots both processes for real:

- the API via ``uvicorn api.main:app`` (the *outer* app, so the agent can dial
  ``/agents/connect`` and the API can call back to the agent's result server),
- the agent via ``python -m agent.main``, dialing the live API.

A live uvicorn server (not ASGI transport) is mandatory here: ASGI transport
cannot host a real cross-process WebSocket nor the reverse HTTP fetch
(`proxy_rows`). The whole suite is env-gated and skips cleanly without
``DATABASE_URL`` / ``POLARIS_BASE_URL`` / ``POLARIS_S3_BUCKET``.

Orchestration/readiness uses a synchronous client (simpler than session-scoped
async fixtures); the tests themselves use ``httpx.AsyncClient``.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import time
import uuid as uuid_mod
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

REPO_ROOT = Path(__file__).resolve().parents[2]

SETUP_TOKEN = "dh_xc_setup_token"
ADMIN_EMAIL = "admin@xc.test"
ADMIN_PASSWORD = "xc-password-123"
# Lets a test play a second API replica: frames it sends for the agent are
# relayed through the live API's `/internal` endpoint (see test_batch_dispatch).
INTERNAL_SECRET = "xc-internal-secret"

_STARTUP_TIMEOUT_S = 90.0


@dataclass
class Stack:
    base_url: str  # http://127.0.0.1:<port> (the /api prefix is added by callers)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_until(predicate, timeout: float, what: str, proc: subprocess.Popen, log: Path) -> None:
    """Poll ``predicate`` until truthy or timeout; on failure include the
    subprocess's captured output so CI logs explain the startup failure."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"{what}: process exited early\n{log.read_text()[-4000:]}")
        try:
            if predicate():
                return
        except Exception:  # noqa: BLE001 - not ready yet
            pass
        time.sleep(0.5)
    raise RuntimeError(f"{what}: not ready within {timeout}s\n{log.read_text()[-4000:]}")


def _api_env(db_url: str, setup_token_file: Path) -> dict[str, str]:
    env = os.environ.copy()
    bucket = os.environ["POLARIS_S3_BUCKET"]
    env.update(
        {
            "DATABASE_URL": db_url,
            "POLARIS_BASE_URL": os.environ["POLARIS_BASE_URL"],
            "POLARIS_REALM": os.getenv("POLARIS_REALM", "POLARIS"),
            "POLARIS_CLIENT_ID": os.getenv("POLARIS_CLIENT_ID", "root"),
            "POLARIS_CLIENT_SECRET": os.getenv("POLARIS_CLIENT_SECRET", "s3cr3t"),
            "S3_BUCKET": bucket.split("://", 1)[-1].strip("/"),
            "S3_REGION": os.getenv("POLARIS_S3_REGION", "us-east-1"),
            "SETUP_TOKEN_PATH": str(setup_token_file),
            # Every agent is provisioned. The null backend creates nothing, so the
            # harness starts each agent itself with the token minted for its row.
            "ELASTIC_PROVIDER": "null",
            # The address those agents advertise for their results (see _agent_env).
            "AGENT_RESULT_HOST_ALLOWLIST": "127.0.0.1",
            "SECRET_KEY": "xc-test-secret",
            "COOKIE_SECURE": "false",
            # Exercise the SQL session layer end to end (off by default in prod).
            "SQL_SESSIONS_ENABLED": "true",
        }
    )
    # DuckLake only when DUCKLAKE_DATABASE_URL is set; its tests skip otherwise,
    # so the suite still runs against a Polaris-only stack.
    if ducklake_url := os.getenv("DUCKLAKE_DATABASE_URL"):
        env.update(
            {
                "DUCKLAKE_ENABLED": "true",
                "DUCKLAKE_DATABASE_URL": ducklake_url,
                "DUCKLAKE_AGENT_HOST": os.getenv("DUCKLAKE_AGENT_HOST", "127.0.0.1"),
                "DUCKLAKE_AGENT_PORT": os.getenv("DUCKLAKE_AGENT_PORT", "5432"),
                "DUCKLAKE_AGENT_DATABASE": os.getenv("DUCKLAKE_AGENT_DATABASE", "ducklake"),
            }
        )
    # Likewise the system catalog, whose tests skip without its database.
    if system_url := os.getenv("SYSTEM_CATALOG_DATABASE_URL"):
        env.update(
            {
                "SYSTEM_CATALOG_ENABLED": "true",
                "SYSTEM_CATALOG_DATABASE_URL": system_url,
                "SYSTEM_CATALOG_AGENT_HOST": os.getenv("SYSTEM_CATALOG_AGENT_HOST", "127.0.0.1"),
                "SYSTEM_CATALOG_AGENT_PORT": os.getenv("SYSTEM_CATALOG_AGENT_PORT", "5432"),
                "SYSTEM_CATALOG_AGENT_DATABASE": os.getenv(
                    "SYSTEM_CATALOG_AGENT_DATABASE", "duckhaven_system"
                ),
            }
        )
    if endpoint := os.getenv("POLARIS_S3_ENDPOINT"):
        env["S3_ENDPOINT"] = endpoint
    if internal := os.getenv("POLARIS_S3_ENDPOINT_INTERNAL"):
        env["S3_ENDPOINT_INTERNAL"] = internal
    return env


def _agent_env(api_port: int, results_dir: Path, result_port: int, token: str) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "CONTROL_PLANE_URL": f"ws://127.0.0.1:{api_port}/agents/connect",
            "BOOTSTRAP_TOKEN": token,
            "RESULTS_DIR": str(results_dir),
            "RESULTS_HTTP_HOST": "127.0.0.1",
            "RESULTS_HTTP_PORT": str(result_port),
            # The null backend reports no address, and the API deliberately refuses
            # to fall back to the socket peer, so advertise it: otherwise result
            # fetches have nowhere to go.
            "RESULT_ADVERTISE_HOST": "127.0.0.1",
        }
    )
    return env


def _provision(base_url: str, db_url: str, name: str) -> str:
    """Create an agent row through the API and return the bootstrap token minted
    for it, as the cloud would receive it. Idle for a day before the reaper stops
    it, so it outlives the suite."""
    with httpx.Client(base_url=base_url, timeout=10.0) as c:
        c.post(
            "/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
        ).raise_for_status()
        resp = c.post(
            "/api/admin/agents/elastic",
            json={"cpu": 2, "memory_gb": 4, "idle_timeout_minutes": 1440, "name": name},
        )
        resp.raise_for_status()
        agent_id = resp.json()["id"]
    # Callers may already be inside an event loop (an async test calling
    # spawn_agent), so the async lookup runs on a thread of its own.
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, bootstrap_token_for(db_url, agent_id)).result()


def _migrate(env: Mapping[str, str]) -> None:
    subprocess.run(
        ["uv", "run", "--package", "duckhaven-api", "alembic", "-c", "api/alembic.ini",
         "upgrade", "head"],
        cwd=REPO_ROOT,
        env=dict(env),
        check=True,
        capture_output=True,
    )  # fmt: skip


def _start_api(env: Mapping[str, str], port: int, log: Path) -> subprocess.Popen:
    """Boot the outer app (REST under /api + the agent WS) and wait for healthz."""
    with log.open("w") as fh:
        proc = subprocess.Popen(
            ["uv", "run", "--package", "duckhaven-api", "uvicorn", "api.main:app",
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=REPO_ROOT,
            env=dict(env),
            stdout=fh,
            stderr=subprocess.STDOUT,
        )  # fmt: skip
    _wait_until(
        lambda: httpx.get(f"http://127.0.0.1:{port}/api/healthz", timeout=2.0).status_code == 200,
        _STARTUP_TIMEOUT_S,
        "api",
        proc,
        log,
    )
    return proc


def _create_first_admin(base_url: str) -> None:
    """Consume the setup token. 201 = created; 409 = an admin already exists (a
    reused database from a prior local run) — fine, the same credentials log in
    below."""
    with httpx.Client(base_url=base_url, timeout=10.0) as c:
        r = c.post(
            "/api/setup/admin",
            json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD, "name": "XC Admin"},
            headers={"X-Setup-Token": SETUP_TOKEN},
        )
        if r.status_code not in (201, 409):
            r.raise_for_status()


@pytest.fixture(scope="session", autouse=True)
def _require_env() -> None:
    missing = [
        v for v in ("DATABASE_URL", "POLARIS_BASE_URL", "POLARIS_S3_BUCKET") if not os.getenv(v)
    ]
    if missing:
        pytest.skip(f"cross-component tests need {', '.join(missing)}; skipping")


def _preinstall_agent_extensions() -> None:
    """Install the DuckDB extensions the agent advertises into the shared
    ``~/.duckdb`` cache, mirroring what the agent Docker image bakes in at build
    time. The agent here runs from the uv env (not the image), and its capability
    probe only ``LOAD``s (relying on pre-installed extensions), so without this
    ``httpfs`` is never advertised and dispatch is rejected as agent_incompatible.

    The list is the default runtime's, the same one the image bakes:
    ``ducklake`` and ``postgres`` are gated at dispatch for a DuckLake catalog, so
    omitting them here would reject every DuckLake test as agent_incompatible
    rather than failing it usefully.
    """
    subprocess.run(
        [
            "uv",
            "run",
            "--package",
            "duckhaven-agent",
            "python",
            "-c",
            "import duckdb; from duckhaven_shared import runtimes; c = duckdb.connect(); "
            "exts = runtimes.RUNTIMES[runtimes.DEFAULT_RUNTIME_ID].extensions; "
            "[c.execute(f'INSTALL {e}') for e in exts]; "
            "[c.execute(f'LOAD {e}') for e in exts]",
        ],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    )


@pytest.fixture(scope="session")
def stack(_require_env, tmp_path_factory) -> Iterator[Stack]:
    """Migrate the DB, boot the API, create the first admin, provision the
    session agent and start it, and wait for it to register healthy. Tears both
    down."""
    tmp = tmp_path_factory.mktemp("xc")
    db_url = os.environ["DATABASE_URL"]
    setup_token_file = tmp / "setup_token"
    setup_token_file.write_text(SETUP_TOKEN)

    api_env = _api_env(db_url, setup_token_file)

    # Pre-install agent DuckDB extensions (the image bakes these in; the uv-run
    # agent needs them cached so its LOAD-only capability probe advertises httpfs).
    _preinstall_agent_extensions()

    # 1. Apply migrations to the target database.
    _migrate(api_env)

    api_port = _free_port()
    api_env["REPLICA_INTERNAL_URL"] = f"http://127.0.0.1:{api_port}"
    api_env["INTERNAL_API_SECRET"] = INTERNAL_SECRET
    api_log = tmp / "api.log"
    agent_log = tmp / "agent.log"
    procs: list[subprocess.Popen] = []
    base_url = f"http://127.0.0.1:{api_port}"
    try:
        # 2. Start the API (outer app: REST under /api + agent WS at /agents/connect).
        procs.append(_start_api(api_env, api_port, api_log))

        # 3. Create the first admin. CI gets a fresh DB (200).
        _create_first_admin(base_url)

        # 4. Provision the session agent, start it with its row's token, and wait
        # until the API reports it healthy.
        token = _provision(base_url, db_url, "xc-agent")
        results_dir = tmp / "agent-results"
        results_dir.mkdir()
        result_port = _free_port()
        with agent_log.open("w") as fh:
            agent = subprocess.Popen(
                ["uv", "run", "--package", "duckhaven-agent", "python", "-m", "agent.main"],
                cwd=REPO_ROOT,
                env=_agent_env(api_port, results_dir, result_port, token),
                stdout=fh,
                stderr=subprocess.STDOUT,
            )
        procs.append(agent)
        _wait_until(
            lambda: _agent_healthy(base_url),
            _STARTUP_TIMEOUT_S,
            "agent",
            agent,
            agent_log,
        )

        yield Stack(base_url=base_url)
    finally:
        for proc in reversed(procs):
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


def _agent_healthy(base_url: str) -> bool:
    """True once an agent has registered *and* advertised what it can do.

    Health is reported on AUTH_OK, before the agent opens DuckDB to describe
    itself, so waiting on status alone can start the suite against an agent
    whose ``capabilities`` are still null.
    """
    with httpx.Client(base_url=base_url, timeout=5.0) as c:
        login = c.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
        login.raise_for_status()
        agents = c.get("/api/agents").json()
        return any(a["status"] == "healthy" and a.get("capabilities") for a in agents)


@pytest_asyncio.fixture
async def api_client(stack: Stack):
    """An admin-authenticated async client against the live API."""
    async with httpx.AsyncClient(base_url=stack.base_url, timeout=30.0) as c:
        r = await c.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
        r.raise_for_status()
        yield c


@pytest_asyncio.fixture
async def healthy_agent(api_client) -> dict:
    """The registered, healthy agent with advertised capabilities. The stack
    fixture already waits for both, so a match without them is a disposable
    agent a `spawn_agent` test started."""
    agents = (await api_client.get("/api/agents")).json()
    healthy = [a for a in agents if a["status"] == "healthy" and a.get("capabilities")]
    assert healthy, "expected a healthy agent with advertised capabilities in the live stack"
    return healthy[0]


@pytest.fixture
def spawn_agent(
    stack: Stack, tmp_path_factory
) -> Iterator[Callable[[Mapping[str, str] | None], subprocess.Popen]]:
    """Start an *extra*, disposable agent against the live API (so disconnect
    tests never disturb the session-scoped agent). ``extra_env`` overrides agent
    settings (e.g. a short ``SESSION_IDLE_TIMEOUT_S``). Each call provisions a new
    row unless ``extra_env`` brings a ``BOOTSTRAP_TOKEN``, as a restart does; the
    process keeps its environment as ``proc.env``. All spawned agents are
    terminated on teardown."""
    api_port = int(stack.base_url.rsplit(":", 1)[1])
    db_url = os.environ["DATABASE_URL"]
    started: list[subprocess.Popen] = []

    def _spawn(extra_env: Mapping[str, str] | None = None) -> subprocess.Popen:
        d = tmp_path_factory.mktemp("xc-agent")
        results_dir = d / "results"
        results_dir.mkdir()
        log = d / "agent.log"
        token = (extra_env or {}).get("BOOTSTRAP_TOKEN") or _provision(
            stack.base_url, db_url, f"xc-spawn-{uuid_mod.uuid4().hex[:8]}"
        )
        env = _agent_env(api_port, results_dir, _free_port(), token)
        if extra_env:
            env.update(extra_env)
        with log.open("w") as fh:
            proc = subprocess.Popen(
                ["uv", "run", "--package", "duckhaven-agent", "python", "-m", "agent.main"],
                cwd=REPO_ROOT,
                env=env,
                stdout=fh,
                stderr=subprocess.STDOUT,
            )
        proc.env = env  # type: ignore[attr-defined]
        started.append(proc)
        return proc

    yield _spawn

    for proc in started:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


# ── Elastic compute: a second stack with no agent of its own ──────────────────
#
# Elastic scale-out can only be observed where compute is *absent*, so these
# cannot share the stack above: its session-scoped agent is connected and
# compatible, so `pick_agent_for` would always find it and nothing would ever
# provision. The elastic stack therefore gets its own database and its own API,
# and starts with no agent at all.
#
# The provider is `null`: it records the instance id and creates nothing, which
# leaves the test playing the part the cloud plays in production — it reads the
# bootstrap token the control plane minted for the pre-created row and starts a
# real agent process with it. Everything on the control-plane side of that seam
# is the real thing: the row, the token, the revive-on-registration path, the
# work binders, and the WebSocket the agent dials home on.


@dataclass
class ElasticStack:
    base_url: str
    db_url: str


def _elastic_db_url(db_url: str) -> str:
    """A sibling database URL for the elastic stack (…/testdb → …/testdb_elastic)."""
    base, _, name = db_url.rpartition("/")
    return f"{base}/{name.split('?', 1)[0]}_elastic"


async def _recreate_database(db_url: str) -> None:
    """Drop and create the elastic stack's database, so every run starts clean."""
    import asyncpg

    dsn = db_url.replace("+asyncpg", "")
    admin_dsn, _, name = dsn.rpartition("/")
    conn = await asyncpg.connect(f"{admin_dsn}/postgres")
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


async def bootstrap_token_for(db_url: str, agent_id: str) -> str:
    """The bootstrap token the control plane minted for a pre-created elastic row.

    In production the backend passes this into the instance it creates; with the
    `null` backend there is no instance, so the test reads it and starts the agent
    itself. Stored raw (only PATs are hashed), which is what makes this possible.
    """
    import asyncpg

    conn = await asyncpg.connect(db_url.replace("+asyncpg", ""))
    try:
        token = await conn.fetchval(
            "SELECT token FROM credentials WHERE agent_id = $1 AND kind = 'agent_bootstrap'",
            uuid_mod.UUID(agent_id),
        )
    finally:
        await conn.close()
    assert token, f"no bootstrap token minted for agent {agent_id}"
    return token


def _elastic_api_env(db_url: str, setup_token_file: Path, api_port: int) -> dict[str, str]:
    env = _api_env(db_url, setup_token_file)
    env.update(
        {
            "ELASTIC_CONTROL_PLANE_URL": f"ws://127.0.0.1:{api_port}/agents/connect",
            "ELASTIC_MAX_AGENTS_PER_POOL": "1",
        }
    )
    # Not the system catalog. Its reader login is one per Postgres server, and an
    # API sets its password from its own database, so this stack would reset the
    # login under the main stack and fail every agent's attach there.
    for key in [k for k in env if k.startswith("SYSTEM_CATALOG_")]:
        del env[key]
    env["SYSTEM_CATALOG_ENABLED"] = "false"
    return env


@pytest.fixture(scope="session")
def elastic_stack(_require_env, tmp_path_factory) -> Iterator[ElasticStack]:
    """A live API with its own database and no agent."""
    import asyncio

    tmp = tmp_path_factory.mktemp("xc-elastic")
    db_url = _elastic_db_url(os.environ["DATABASE_URL"])
    setup_token_file = tmp / "setup_token"
    setup_token_file.write_text(SETUP_TOKEN)

    asyncio.run(_recreate_database(db_url))

    api_port = _free_port()
    api_env = _elastic_api_env(db_url, setup_token_file, api_port)
    _migrate(api_env)

    base_url = f"http://127.0.0.1:{api_port}"
    api = _start_api(api_env, api_port, tmp / "api.log")
    try:
        _create_first_admin(base_url)
        yield ElasticStack(base_url=base_url, db_url=db_url)
    finally:
        api.terminate()
        try:
            api.wait(timeout=10)
        except subprocess.TimeoutExpired:
            api.kill()


@pytest_asyncio.fixture
async def elastic_client(elastic_stack: ElasticStack):
    async with httpx.AsyncClient(base_url=elastic_stack.base_url, timeout=30.0) as c:
        r = await c.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
        r.raise_for_status()
        yield c


@pytest_asyncio.fixture
async def elastic_workspace(elastic_client) -> str:
    slug = f"xce-{uuid_mod.uuid4().hex[:8]}"
    r = await elastic_client.post("/api/workspaces", json={"slug": slug, "name": "XC Elastic"})
    r.raise_for_status()
    c = await elastic_client.post(
        f"/api/workspaces/{slug}/catalogs", json={"name": f"c_{slug.replace('-', '_')}"}
    )
    c.raise_for_status()
    return slug


@pytest_asyncio.fixture
async def start_provisioned_agent(elastic_stack: ElasticStack, elastic_client, tmp_path_factory):
    """Start the agent process the control plane just "provisioned".

    Stands in for the cloud backend: takes the id of a row in `provisioning` and
    runs a real agent with that row's bootstrap token, so it registers into that
    row rather than minting a new one.

    On teardown every agent it started is killed *and* its row terminated, so the
    next test starts from zero compute — the per-pool cap is 1, and a leftover
    running agent would silently satisfy the next test's scale-out.
    """
    api_port = int(elastic_stack.base_url.rsplit(":", 1)[1])
    started: list[subprocess.Popen] = []

    async def _start(agent_id: str) -> subprocess.Popen:
        token = await bootstrap_token_for(elastic_stack.db_url, agent_id)
        d = tmp_path_factory.mktemp("xc-elastic-agent")
        results_dir = d / "results"
        results_dir.mkdir()
        env = _agent_env(api_port, results_dir, _free_port(), token)
        with (d / "agent.log").open("w") as fh:
            proc = subprocess.Popen(
                ["uv", "run", "--package", "duckhaven-agent", "python", "-m", "agent.main"],
                cwd=REPO_ROOT,
                env=env,
                stdout=fh,
                stderr=subprocess.STDOUT,
            )
        started.append(proc)
        return proc

    yield _start

    for proc in started:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    agents = (await elastic_client.get("/api/admin/agents")).json()
    for agent in agents:
        if agent.get("lifecycle") in ("provisioning", "running"):
            await elastic_client.post(f"/api/admin/agents/{agent['id']}/terminate")


@pytest_asyncio.fixture
async def workspace(api_client) -> str:
    """A freshly created workspace slug with a default catalog.

    Workspaces no longer auto-create a catalog, so attach one (which provisions
    a real Polaris catalog + default namespace) for queries to run against."""
    import uuid

    slug = f"xc-{uuid.uuid4().hex[:8]}"
    r = await api_client.post("/api/workspaces", json={"slug": slug, "name": "XC"})
    r.raise_for_status()
    c = await api_client.post(
        f"/api/workspaces/{slug}/catalogs", json={"name": f"c_{slug.replace('-', '_')}"}
    )
    c.raise_for_status()
    return slug


@pytest_asyncio.fixture
async def catalog(api_client, workspace) -> str:
    """The slug of `workspace`'s attached catalog.

    Schemas and tables are addressed under their catalog; the default-catalog
    shim that let it be omitted was removed at api_version 2. Separate from the
    `workspace` fixture so the many tests that only need the workspace slug are
    unaffected.
    """
    r = await api_client.get(f"/api/workspaces/{workspace}/catalogs")
    r.raise_for_status()
    return r.json()[0]["slug"]


@pytest_asyncio.fixture
async def replica(stack, monkeypatch):
    """A session factory for the API's services run in this process, configured as
    the live API is, so this process can act as a second replica. A frame it sends
    the agent is relayed through the live API's `/internal` endpoint."""
    for key, value in _api_env(os.environ["DATABASE_URL"], Path(os.devnull)).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("REPLICA_ID", "xc-second-replica")
    monkeypatch.setenv("INTERNAL_API_SECRET", INTERNAL_SECRET)
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from api.config import settings
    from api.services import polaris_access
    from api.services.polaris import PolarisClient

    # In case another test imported the settings before the environment was set.
    monkeypatch.setattr(settings, "internal_api_secret", INTERNAL_SECRET)
    engine = create_async_engine(os.environ["DATABASE_URL"])
    # As the API does when it starts.
    polaris = PolarisClient(
        os.environ["POLARIS_BASE_URL"],
        realm=os.environ["POLARIS_REALM"],
        client_id=os.environ["POLARIS_CLIENT_ID"],
        client_secret=os.environ["POLARIS_CLIENT_SECRET"],
    )
    polaris_access.use_client(polaris)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await polaris.aclose()
    await engine.dispose()
