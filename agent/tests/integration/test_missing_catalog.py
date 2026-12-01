"""A view or macro over a catalog the connection has not attached: the agent reads
which one from DuckDB's error, attaches it and retries.

The wording depends on the engine and on the kind of the current catalog, so this
runs the real engine with each kind current. The other catalogs are DuckLake
catalogs in a local file, so a missing one needs no service.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from agent.executor import runner
from duckhaven_shared import runtimes

pytestmark = pytest.mark.integration


def _attach(conn: duckdb.DuckDBPyConnection, slug: str, folder: Path, version: str = "") -> None:
    native = runtimes.infer(duckdb.__version__).ducklake_format
    option = f", DUCKLAKE_VERSION '{version}'" if version and version != native else ""
    conn.execute(
        f"ATTACH 'ducklake:{folder}/{slug}.ducklake' AS \"{slug}\" "
        f"(DATA_PATH '{folder}/{slug}/'{option})"
    )


@pytest.fixture
def lakes(tmp_path: Path) -> Path:
    """``order`` with a table, and ``views`` with views and macros that read it."""
    conn = duckdb.connect()
    try:
        conn.execute("LOAD ducklake")
    except duckdb.Error as exc:
        pytest.skip(f"ducklake extension unavailable: {exc}")
    # Named after a keyword, which DuckDB quotes in its messages, and one it does not.
    for slug in ("order", "other"):
        _attach(conn, slug, tmp_path)
        conn.execute(f'CREATE SCHEMA "{slug}".analytics')
        conn.execute(f'CREATE TABLE "{slug}".analytics.t AS SELECT 42 AS v')
    _attach(conn, "views", tmp_path)
    for slug in ("order", "other"):
        table = f'"{slug}".analytics.t'
        conn.execute(f"CREATE VIEW views.main.over_{slug} AS SELECT v FROM {table}")
        conn.execute(f"CREATE MACRO views.main.scalar_{slug}() AS (SELECT max(v) FROM {table})")
        conn.execute(f"CREATE MACRO views.main.rows_{slug}() AS TABLE SELECT v FROM {table}")
    conn.close()
    return tmp_path


@pytest.fixture(params=["memory", "ducklake", "ducklake_1_0", "iceberg"])
def conn(request, lakes: Path):
    """A connection with each kind of catalog current, as dispatch leaves it."""
    conn = duckdb.connect()
    kind = request.param
    if kind.startswith("ducklake"):
        _attach(conn, "active", lakes, "1.0" if kind == "ducklake_1_0" else "")
        conn.execute("CREATE SCHEMA active.analytics")
        conn.execute("USE active.analytics")
    elif kind == "iceberg":
        catalog, namespace = request.getfixturevalue("polaris_s3_catalog")
        client_id, client_secret = request.getfixturevalue("polaris_creds")
        for ext in ("httpfs", "iceberg"):
            conn.execute(f"INSTALL {ext}")
            conn.execute(f"LOAD {ext}")
        runner._attach_catalogs(
            conn,
            catalogs=[
                {
                    "slug": catalog,
                    "polaris_name": catalog,
                    "backend": {"kind": "s3"},
                    "default_schema": namespace,
                }
            ],
            active_catalog=catalog,
            polaris={
                "endpoint": request.getfixturevalue("polaris_base_url"),
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
    _attach(conn, "views", lakes)
    yield conn
    conn.close()


@pytest.mark.parametrize("slug", ["other", "order"])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT v FROM views.main.over_{slug}",
        "SELECT v FROM (SELECT * FROM views.main.over_{slug})",
        "SELECT views.main.scalar_{slug}()",
        "SELECT v FROM views.main.rows_{slug}()",
    ],
)
def test_a_catalog_only_a_view_or_macro_reads_is_attached(conn, lakes, tmp_path, sql, slug):
    asked: list[str] = []

    def attach(conn, name):
        asked.append(name)
        _attach(conn, name, lakes)
        return True

    result = runner._run_one_statement(
        conn,
        sql.format(slug=slug),
        tmp_path / "r.parquet",
        memory_bytes=256 * 1024**2,
        threads=1,
        enable_profiling=False,
        attach_missing=attach,
    )
    assert asked == [slug]
    assert result["row_count"] == 1


def test_a_table_missing_from_an_attached_catalog_is_not_a_missing_catalog(conn):
    with pytest.raises(duckdb.Error) as exc:
        conn.execute("SELECT * FROM views.main.nope")
    assert runner.missing_catalog(exc.value) is None
