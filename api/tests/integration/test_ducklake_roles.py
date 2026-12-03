"""Each DuckLake catalog's role reaches its own schema and nothing else.

`tests/deploy/test_compose_ducklake.py` asserts the REVOKEs are written; this
asserts PostgreSQL enforces them and the per-catalog grants isolate catalogs,
and that `ensure` writes them only when they are missing.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from api.config import settings
from api.models.catalog import KIND_DUCKLAKE, Catalog
from api.models.storage_backend import StorageBackend
from api.models.user import Credential
from api.services.catalog_backends.ducklake import (
    DuckLakeCatalogBackend,
    agent_role_for,
    dispose_engine,
    get_engine,
    metadata_schema_for,
    new_role_password,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module", autouse=True)
def _ducklake_settings():
    url = os.getenv("DUCKLAKE_DATABASE_URL")
    if not url:
        pytest.skip("DUCKLAKE_DATABASE_URL not set; skipping DuckLake role test")
    original = (settings.ducklake_enabled, settings.ducklake_database_url)
    settings.ducklake_enabled = True
    settings.ducklake_database_url = url
    yield
    settings.ducklake_enabled, settings.ducklake_database_url = original


def _catalog(slug: str) -> Catalog:
    cat = Catalog(
        slug=slug, name=slug, kind=KIND_DUCKLAKE, metadata_schema=metadata_schema_for(slug)
    )
    cat.id = uuid.uuid4()
    cat.storage_backend = StorageBackend(kind="object_store", name="bundled", root_uri="")
    cat.pending_ducklake_password = new_role_password()
    cat.ducklake_credential = Credential(kind="ducklake_role", token=cat.pending_ducklake_password)
    return cat


def _role_url(catalog: Catalog, database: str) -> str:
    """The admin DUCKLAKE_DATABASE_URL with this catalog's role and a target db."""
    parts = urlsplit(settings.ducklake_database_url)
    host = parts.hostname or "localhost"
    port = f":{parts.port}" if parts.port else ""
    role = agent_role_for(catalog.slug)
    password = catalog.ducklake_credential.token
    return urlunsplit(
        ("postgresql+asyncpg", f"{role}:{password}@{host}{port}", f"/{database}", "", "")
    )


async def _query(catalog: Catalog, database: str, sql: str):
    engine = create_async_engine(_role_url(catalog, database), poolclass=None)
    try:
        async with engine.connect() as conn:
            return (await conn.execute(text(sql))).scalar_one()
    finally:
        await engine.dispose()


async def _exec(catalog: Catalog, database: str, *statements: str) -> None:
    """Run statements that return no rows, on one connection (temp tables need it)."""
    engine = create_async_engine(_role_url(catalog, database), poolclass=None)
    try:
        async with engine.begin() as conn:
            for sql in statements:
                await conn.execute(text(sql))
    finally:
        await engine.dispose()


@pytest.fixture
async def two_catalogs():
    """Two provisioned DuckLake catalogs, torn down afterwards."""
    backend = DuckLakeCatalogBackend()
    raw, curated = (
        _catalog(f"iso_a_{uuid.uuid4().hex[:6]}"),
        _catalog(f"iso_b_{uuid.uuid4().hex[:6]}"),
    )
    for cat in (raw, curated):
        await backend.ensure(cat)
        # A table to attempt to read across the boundary.
        async with get_engine().begin() as conn:
            await conn.execute(
                text(f'CREATE TABLE IF NOT EXISTS "{cat.metadata_schema}".probe (i int)')
            )
    yield raw, curated
    for cat in (raw, curated):
        async with get_engine().begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{cat.metadata_schema}" CASCADE'))
        await backend._drop_role(cat)
    await dispose_engine()


@pytest.mark.asyncio
async def test_a_catalogs_role_reads_its_own_metadata_schema(two_catalogs) -> None:
    raw, _ = two_catalogs
    assert await _query(raw, "ducklake", f'SELECT count(*) FROM "{raw.metadata_schema}".probe') == 0


@pytest.mark.asyncio
async def test_a_catalogs_role_cannot_read_another_catalogs_metadata(two_catalogs) -> None:
    """The point of per-catalog roles. If this ever passes, one compromised
    agent reaches every catalog's metadata in the deployment."""
    raw, curated = two_catalogs
    with pytest.raises((asyncpg.PostgresError, DBAPIError)) as excinfo:
        await _query(raw, "ducklake", f'SELECT count(*) FROM "{curated.metadata_schema}".probe')
    assert "permission denied" in str(excinfo.value).lower()


def _control_plane_database() -> str:
    """The control-plane database: `duckhaven` in the bundled stack, `testdb` in CI."""
    raw = os.getenv("DATABASE_URL")
    if not raw:
        pytest.skip("DATABASE_URL not set; skipping DuckLake role test")
    name = urlsplit(raw).path.lstrip("/")
    if not name:
        pytest.skip("DATABASE_URL names no database")
    return name


@pytest.mark.asyncio
async def test_a_catalogs_role_cannot_open_the_control_plane_database(two_catalogs) -> None:
    """Otherwise an agent could read every other catalog's password.

    asyncpg raises before SQLAlchemy can wrap it, so catch both.
    """
    raw, _ = two_catalogs
    with pytest.raises((asyncpg.PostgresError, DBAPIError)) as excinfo:
        await _query(raw, _control_plane_database(), "SELECT 1")
    assert "permission denied" in str(excinfo.value).lower()


@pytest.mark.asyncio
async def test_a_catalogs_role_cannot_open_the_polaris_database(two_catalogs) -> None:
    """Skipped where Polaris is not deployed: a database that does not exist
    refuses every role, which would make this pass for the wrong reason."""
    raw, _ = two_catalogs
    async with get_engine().connect() as conn:
        exists = await conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = 'polaris'"))
    if not exists:
        pytest.skip("no polaris database in this deployment")

    with pytest.raises((asyncpg.PostgresError, DBAPIError)) as excinfo:
        await _query(raw, "polaris", "SELECT 1")
    assert "permission denied" in str(excinfo.value).lower()


@pytest.mark.asyncio
async def test_a_catalogs_role_cannot_create_in_the_public_schema(two_catalogs) -> None:
    """PostgreSQL grants CREATE on `public` to PUBLIC before version 15, so
    without the revoke a role could stage objects outside its own schema."""
    raw, _ = two_catalogs
    with pytest.raises((asyncpg.PostgresError, DBAPIError)):
        await _query(raw, "ducklake", "CREATE TABLE public.sneaky (i int)")


@pytest.mark.asyncio
async def test_a_catalogs_role_is_not_a_superuser(two_catalogs) -> None:
    """A superuser bypasses every grant above."""
    raw, _ = two_catalogs
    role = agent_role_for(raw.slug)
    assert (
        await _query(
            raw,
            "ducklake",
            f"SELECT rolsuper OR rolcreatedb OR rolcreaterole FROM pg_roles "
            f"WHERE rolname = '{role}'",
        )
        is False
    )


@pytest.mark.asyncio
async def test_rotating_a_role_invalidates_the_old_password(two_catalogs) -> None:
    """New dispatches must get a password that works, and the old one must stop."""
    raw, _ = two_catalogs
    old_password = raw.ducklake_credential.token

    raw.ducklake_credential.token = new_role_password()
    raw.pending_ducklake_password = None
    await DuckLakeCatalogBackend().ensure(raw, reset_password=True)

    assert await _query(raw, "ducklake", "SELECT 1") == 1

    stale = _catalog(raw.slug)
    stale.ducklake_credential.token = old_password
    stale.pending_ducklake_password = None
    with pytest.raises((asyncpg.PostgresError, DBAPIError)):
        await _query(stale, "ducklake", "SELECT 1")


@pytest.mark.asyncio
async def test_a_catalogs_role_can_create_a_temporary_table(two_catalogs) -> None:
    """`ducklake_set_option` uses one; without TEMPORARY options silently don't apply."""
    raw, _ = two_catalogs
    await _exec(raw, "ducklake", "CREATE TEMPORARY TABLE t (i int)", "INSERT INTO t VALUES (1)")


@pytest.mark.asyncio
async def test_a_temporary_table_reaches_no_other_catalog(two_catalogs) -> None:
    """TEMPORARY is a database-level grant, so it is worth pinning that it does
    not widen what the role can see."""
    raw, curated = two_catalogs
    with pytest.raises((asyncpg.PostgresError, DBAPIError)):
        await _exec(
            raw,
            "ducklake",
            f'CREATE TEMPORARY TABLE leak AS SELECT * FROM "{curated.metadata_schema}".probe',
        )


async def _catalog_row_versions(catalog: Catalog) -> dict[str, object]:
    """The xmin of each system-catalog row `ensure` writes for this catalog. An
    UPDATE gives a row a new xmin, so an unchanged map means nothing was written."""
    schema = catalog.metadata_schema
    async with get_engine().connect() as conn:
        return {
            "database": await conn.scalar(
                text("SELECT xmin::text FROM pg_database WHERE datname = 'ducklake'")
            ),
            "schema": await conn.scalar(
                text("SELECT xmin::text FROM pg_namespace WHERE nspname = :s").bindparams(s=schema)
            ),
            "table": await conn.scalar(
                text(
                    "SELECT xmin::text FROM pg_class "
                    "WHERE relname = 'probe' AND relnamespace = CAST(:s AS regnamespace)"
                ).bindparams(s=schema)
            ),
            "default_acl": await conn.scalar(
                text(
                    "SELECT string_agg(xmin::text, ',' ORDER BY defaclobjtype) FROM pg_default_acl "
                    "WHERE defaclnamespace = CAST(:s AS regnamespace)"
                ).bindparams(s=schema)
            ),
        }


@pytest.mark.asyncio
async def test_ensure_writes_nothing_when_access_is_in_place(two_catalogs) -> None:
    """The browse path's steady state. PostgreSQL fails concurrent GRANTs on one
    object with "tuple concurrently updated" even when they change nothing, so
    re-granting on every browse made concurrent browses fail each other."""
    raw, _ = two_catalogs
    before = await _catalog_row_versions(raw)

    await DuckLakeCatalogBackend().ensure(raw)
    await DuckLakeCatalogBackend().ensure(raw, grant_dml=False)

    assert await _catalog_row_versions(raw) == before


@pytest.mark.asyncio
async def test_concurrent_ensures_all_succeed(two_catalogs) -> None:
    """Concurrent browses of one catalog, and of two: `GRANT ... ON DATABASE`
    rewrites the same pg_database row whichever catalog it is for."""
    backend = DuckLakeCatalogBackend()
    await asyncio.gather(*(backend.ensure(cat) for cat in two_catalogs for _ in range(6)))


@pytest.mark.asyncio
async def test_concurrent_first_ensures_all_succeed() -> None:
    """Concurrent heals of catalogs whose role and grants do not exist yet are
    serialized, so none fails on another's CREATE ROLE or GRANT."""
    backend = DuckLakeCatalogBackend()
    fresh = [_catalog(f"iso_c_{uuid.uuid4().hex[:6]}") for _ in range(2)]
    try:
        await asyncio.gather(*(backend.ensure(cat) for cat in fresh for _ in range(4)))
        for cat in fresh:
            assert await _query(cat, "ducklake", "SELECT 1") == 1
    finally:
        for cat in fresh:
            async with get_engine().begin() as conn:
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{cat.metadata_schema}" CASCADE'))
            await backend._drop_role(cat)
        await dispose_engine()


@pytest.mark.asyncio
async def test_ensure_recreates_a_dropped_role(two_catalogs) -> None:
    """The self-heal still heals: a role dropped from Postgres (as after a restore,
    which pg_dump leaves out) comes back with its password and grants."""
    raw, _ = two_catalogs
    backend = DuckLakeCatalogBackend()
    await backend._drop_role(raw)

    await backend.ensure(raw)

    assert await _query(raw, "ducklake", f'SELECT count(*) FROM "{raw.metadata_schema}".probe') == 0


@pytest.mark.asyncio
async def test_provisioning_applies_the_password_to_a_leftover_role(two_catalogs) -> None:
    """A role a dropped catalog left behind must take the new catalog's password,
    though its grants are already in place."""
    raw, _ = two_catalogs
    successor = _catalog(raw.slug)  # Same name, new password.

    await DuckLakeCatalogBackend().provision(successor)

    assert await _query(successor, "ducklake", "SELECT 1") == 1
