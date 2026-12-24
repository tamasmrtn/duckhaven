import sys
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

# Allow sibling `fake_polaris.py` to be importable from any test under api/tests/unit.
sys.path.insert(0, str(Path(__file__).parent))

from fake_polaris import FakePolaris  # noqa: E402

from api.config import settings  # noqa: E402
from api.db.base import Base  # noqa: E402
from api.deps import get_db, get_polaris_client, get_session_factory  # noqa: E402
from api.main import api_app, app  # noqa: E402
from api.models.catalog import Catalog, WorkspaceCatalog  # noqa: E402
from api.models.storage_backend import StorageBackend  # noqa: E402
from api.models.workspace import Workspace, WorkspaceMember  # noqa: E402
from api.services.rbac import seed_roles  # noqa: E402


async def seed_workspace(
    db,
    *,
    user_id,
    slug: str = "test-ws",
    name: str = "Test WS",
    role: str | None = "owner",
    backend_kind: str = "object_store",
    catalog_slug: str | None = None,
):
    """Seed a workspace with one default catalog (its own backend) and, when
    ``role`` is set, a membership row. Returns ``(workspace, catalog)``.

    Mirrors the decoupled M:N model: storage lives on the catalog, and the
    workspace reaches tables through a ``WorkspaceCatalog`` binding."""
    backend = StorageBackend(
        kind=backend_kind, name=f"{slug}-store", root_uri="/tmp/test", created_by=user_id
    )
    db.add(backend)
    await db.flush()
    catalog = Catalog(
        slug=catalog_slug or slug.replace("-", "_"),
        name=name,
        polaris_name=slug,
        storage_backend_id=backend.id,
        created_by=user_id,
    )
    db.add(catalog)
    await db.flush()
    ws = Workspace(slug=slug, name=name)
    db.add(ws)
    await db.flush()
    db.add(
        WorkspaceCatalog(
            workspace_id=ws.id, catalog_id=catalog.id, is_default=True, attached_by=user_id
        )
    )
    if role is not None:
        db.add(WorkspaceMember(workspace_id=ws.id, user_id=user_id, role=role))
    await db.commit()
    await db.refresh(ws)
    await db.refresh(catalog)
    return ws, catalog


async def seed_owned_workspace(db, *, user_id, slug: str, name: str) -> Workspace:
    """A workspace with no catalog and ``user_id`` as its owner: what
    ``POST /workspaces`` leaves behind, for a creator who may not call it."""
    ws = Workspace(slug=slug, name=name)
    db.add(ws)
    await db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=user_id, role="owner"))
    await db.commit()
    await db.refresh(ws)
    return ws


# Disable secure cookies in tests (plain HTTP transport)
settings.cookie_secure = False
# The result cache is on by default in production. Off here so tests that run the
# same SQL twice keep exercising dispatch; the cache's own tests turn it on.
settings.result_cache_enabled = False
# Provisioning goes to the no-op backend: production defaults to `docker`, which
# would try to reach a daemon. Tests of a real backend select it themselves.
settings.elastic_provider = "null"

TEST_DB_URL = "sqlite+aiosqlite:///:memory:"


@pytest.fixture(autouse=True)
def _fresh_login_limiter():
    """Sign-in attempts are counted per process; start every test from zero."""
    from api.services import login_limiter
    from api.services.audit.record import reset_dedupe

    login_limiter.reset()
    # Repeated denials are recorded once a minute per source; that is per process too.
    reset_dedupe()


class FakeSts:
    """The bundled store's STS: a new credential for each request, which it records."""

    def __init__(self) -> None:
        self.requests: list[dict] = []

    def assume_role(self, **kwargs) -> dict:
        self.requests.append(kwargs)
        n = len(self.requests)
        return {
            "Credentials": {
                "AccessKeyId": f"scoped-{n}",
                "SecretAccessKey": f"secret-{n}",
                "SessionToken": f"token-{n}",
            }
        }


@pytest.fixture(autouse=True)
def bundled_sts(monkeypatch) -> FakeSts:
    """No unit test has an object store to mint a credential at."""
    from api.services import session_credentials

    sts, real = FakeSts(), session_credentials._sts_client
    monkeypatch.setattr(
        session_credentials,
        "_sts_client",
        lambda **kwargs: sts if "endpoint_url" in kwargs else real(**kwargs),
    )
    session_credentials.reset_storage_cache()
    return sts


@pytest_asyncio.fixture(scope="function")
async def db_engine():
    engine = create_async_engine(TEST_DB_URL, connect_args={"check_same_thread": False})
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    # Seed built-in roles so permission checks resolve (mirrors the lifespan seed,
    # since tests build the schema from metadata rather than running migrations).
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        await seed_roles(session)
    yield engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest_asyncio.fixture(scope="function")
async def db_session(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as session:
        yield session


@pytest.fixture
def fake_polaris() -> FakePolaris:
    """A clean FakePolaris per test; routes via `get_polaris_client` override."""
    return FakePolaris()


@pytest.fixture(autouse=True)
def polaris_logins(fake_polaris: FakePolaris):
    """Dispatches create workspace logins in the test's own Polaris, from none."""
    from api.services import polaris_access

    polaris_access.use_client(fake_polaris)


@pytest.fixture(scope="session")
def tracer_provider():
    """Session-wide in-memory tracer provider for span-asserting tests.

    trace.set_tracer_provider is once-per-process (later calls are ignored with
    a warning), so every test that wants to inspect spans must share this one
    provider/exporter rather than installing its own.
    """
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    return exporter


@pytest.fixture
def span_exporter(tracer_provider):
    tracer_provider.clear()
    return tracer_provider


@pytest_asyncio.fixture(scope="function")
async def client(db_engine, fake_polaris: FakePolaris):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    async def override_get_db():
        async with factory() as session:
            yield session

    async def override_get_polaris_client():
        return fake_polaris

    # The REST routers live on api_app (mounted at /api on the outer app);
    # target it directly so test paths stay unprefixed.
    api_app.dependency_overrides[get_db] = override_get_db
    api_app.dependency_overrides[get_polaris_client] = override_get_polaris_client

    async with AsyncClient(transport=ASGITransport(app=api_app), base_url="http://test") as c:
        yield c

    api_app.dependency_overrides.clear()


@pytest_asyncio.fixture(scope="function")
async def ws_client(db_engine):
    """ASGIWebSocketTransport for WebSocket tests.
    Tests must wrap aconnect_ws in their own AsyncClient context so the
    anyio cancel scope inside the transport is entered and exited in the
    same asyncio task (pytest-asyncio tears down fixtures in a different task)."""
    from httpx_ws.transport import ASGIWebSocketTransport

    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    # The agent WS opens short-lived per-frame sessions from the injected factory,
    # so swap the factory (not a single session) onto the test engine.
    app.dependency_overrides[get_session_factory] = lambda: factory
    yield ASGIWebSocketTransport(app=app)
    app.dependency_overrides.clear()
