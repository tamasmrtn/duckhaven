"""``scripts/duckdb2-sql-check.py`` finds the SQL in every place that stores it."""

from __future__ import annotations

import importlib.util
import os
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import duckdb
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from api.config import settings
from api.models.catalog import KIND_DUCKLAKE, Catalog
from api.models.dashboard import Dashboard
from api.models.query import SavedQuery, Schedule
from api.models.semantic import SemanticDataset, SemanticDimension, SemanticMetric, SemanticModel
from api.models.storage_backend import StorageBackend
from api.models.worksheet import Worksheet
from api.models.workspace import Workspace
from api.services.catalog_backends import ducklake

pytestmark = pytest.mark.integration

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "duckdb2-sql-check.py"
_spec = importlib.util.spec_from_file_location("duckdb2_sql_check", SCRIPT)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


@pytest.fixture(autouse=True)
def _ducklake_settings(monkeypatch):
    if not (url := os.getenv("DUCKLAKE_DATABASE_URL")):
        pytest.skip("DUCKLAKE_DATABASE_URL not set; skipping the SQL check test")
    monkeypatch.setattr(settings, "ducklake_enabled", True)
    monkeypatch.setattr(settings, "ducklake_database_url", url)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])


def _create_views_and_macros(schema: str, data_path: str) -> None:
    """The way an agent stores them: DuckDB writes out the SQL it parsed. The
    statements parse and bind on both lines."""
    parts = urlsplit(settings.ducklake_database_url)
    conn = duckdb.connect()
    conn.execute("LOAD ducklake; LOAD postgres")
    conn.execute(
        f"CREATE SECRET meta (TYPE POSTGRES, HOST '{parts.hostname}', PORT {parts.port or 5432}, "
        f"DATABASE '{parts.path.lstrip('/')}', USER '{parts.username}', "
        f"PASSWORD '{parts.password}')"
    )
    conn.execute(
        f"ATTACH 'ducklake:postgres:dbname={parts.path.lstrip('/')}' AS lake "
        f"(DATA_PATH '{data_path}', METADATA_SCHEMA '{schema}', META_SECRET 'meta', "
        "CREATE_IF_NOT_EXISTS true)"
    )
    conn.execute("USE lake")
    conn.execute("CREATE VIEW v_bad AS SELECT i // j AS n FROM (SELECT 1 AS i, 2 AS j)")
    conn.execute("CREATE VIEW v_ok AS SELECT i // 2 AS n FROM (SELECT 1 AS i)")
    conn.execute("CREATE VIEW v_dropped AS SELECT i // j AS n FROM (SELECT 1 AS i, 2 AS j)")
    conn.execute("DROP VIEW v_dropped")
    conn.execute("CREATE MACRO m_bad(a, b) AS a % b")
    conn.execute("CREATE MACRO m_table(a) AS TABLE SELECT 10 % a AS n")
    conn.execute("CREATE MACRO m_ok(a) AS a + 1")
    conn.close()


async def test_every_place_sql_is_stored(db_session, admin_user, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(
        check, "async_session_factory", async_sessionmaker(db_session.bind, expire_on_commit=False)
    )
    slug = f"chk_{uuid.uuid4().hex[:8]}"
    ws = Workspace(id=uuid.uuid4(), slug="sales", name="Sales")
    storage = StorageBackend(
        id=uuid.uuid4(),
        kind="s3",
        name="store",
        root_uri="s3://warehouse",
        created_by=admin_user.id,
    )
    db_session.add_all([ws, storage])
    await db_session.flush()
    lake, gone = (
        Catalog(
            id=uuid.uuid4(),
            slug=name,
            name=name,
            kind=KIND_DUCKLAKE,
            metadata_schema=name,
            storage_backend_id=storage.id,
            created_by=admin_user.id,
        )
        for name in (slug, "never_attached")
    )

    def saved(name: str, sql: str) -> SavedQuery:
        return SavedQuery(
            id=uuid.uuid4(),
            workspace_id=ws.id,
            name=name,
            sql=sql,
            created_by=admin_user.id,
            updated_by=admin_user.id,
        )

    nightly = saved("nightly", "SELECT 'hunter2' ~ name FROM t")
    db_session.add_all(
        [
            lake,
            gone,
            nightly,
            saved("lambdas", "SELECT list_transform(l, x -> x + 1) FROM t"),
            saved("fine", "SELECT list_transform(l, lambda x: x // 2) FROM t"),
            Worksheet(
                workspace_id=ws.id, owner_id=admin_user.id, title="Draft", sql="SELECT a % b"
            ),
            Dashboard(
                workspace_id=ws.id,
                name="kpis",
                title="KPIs",
                spec={"pages": [{"id": "p", "widgets": [{"id": "w", "sql": "SELECT a // b"}]}]},
                draft_spec={
                    "pages": [{"id": "p", "widgets": [{"id": "w2", "sql": "SELECT a ~ b"}]}]
                },
                spec_version=1,
            ),
        ]
    )
    model = SemanticModel(id=uuid.uuid4(), workspace_id=ws.id, slug="orders", name="Orders")
    db_session.add(model)
    await db_session.flush()
    db_session.add(
        Schedule(
            workspace_id=ws.id,
            saved_query_id=nightly.id,
            cron="0 0 * * *",
            created_by=admin_user.id,
        )
    )
    dataset = SemanticDataset(
        id=uuid.uuid4(),
        model_id=model.id,
        name="orders",
        catalog_id=lake.id,
        schema_name="main",
        table_name="orders",
    )
    db_session.add(dataset)
    await db_session.flush()
    here = {"model_id": model.id, "dataset_id": dataset.id}
    db_session.add_all(
        [
            SemanticDimension(**here, name="bucket", kind="categorical", expr="id % buckets"),
            SemanticDimension(**here, name="plain", kind="categorical", expr="id"),
            SemanticMetric(**here, name="matched", agg="count", filter="code ~ 'x'"),
        ]
    )
    await db_session.commit()
    _create_views_and_macros(slug, f"{tmp_path}/")

    try:
        assert await check.main() == 1
    finally:
        async with ducklake.get_engine().begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{slug}" CASCADE'))

    out = capsys.readouterr().out
    assert out.splitlines() == [
        "dashboard: sales: kpis (draft) pages.p.widgets.w2",
        f"  {check.REGEX}",
        "dashboard: sales: kpis (published) pages.p.widgets.w",
        f"  {check.DIVISION}",
        f"macro: {slug}: main.m_bad",
        f"  {check.DIVISION}",
        f"macro: {slug}: main.m_table",
        f"  {check.DIVISION}",
        "saved query: sales: lambdas",
        f"  {check.ARROW}",
        "scheduled query: sales: nightly",
        f"  {check.REGEX}",
        "semantic dimension: sales: orders.bucket",
        f"  {check.DIVISION}",
        "semantic metric: sales: orders.matched",
        f"  {check.REGEX}",
        f"view: {slug}: main.v_bad",
        f"  {check.DIVISION}",
        "worksheet: sales: Draft",
        f"  {check.DIVISION}",
        "14 checked, 10 listed.",
    ]


async def test_nothing_to_list(db_session, monkeypatch, capsys):
    monkeypatch.setattr(
        check, "async_session_factory", async_sessionmaker(db_session.bind, expire_on_commit=False)
    )
    assert await check.main() == 0
    assert capsys.readouterr().out == "0 checked, 0 listed.\n"


async def test_a_catalog_it_cannot_read_is_listed(db_session, admin_user, monkeypatch, capsys):
    monkeypatch.setattr(
        check, "async_session_factory", async_sessionmaker(db_session.bind, expire_on_commit=False)
    )

    async def unreachable(_catalog):
        raise ConnectionError("postgres://user:hunter2@host")

    monkeypatch.setattr(check, "_in_ducklake", unreachable)
    storage = StorageBackend(
        id=uuid.uuid4(),
        kind="s3",
        name="store",
        root_uri="s3://warehouse",
        created_by=admin_user.id,
    )
    db_session.add(storage)
    await db_session.flush()
    db_session.add(
        Catalog(
            slug="lake",
            name="lake",
            kind=KIND_DUCKLAKE,
            metadata_schema="lake",
            storage_backend_id=storage.id,
            created_by=admin_user.id,
        )
    )
    await db_session.commit()
    assert await check.main() == 1
    assert capsys.readouterr().out == (
        "catalog lake: could not read it (ConnectionError)\n0 checked, 0 listed.\n"
    )
