"""Data written on one agent runtime reads back on another, in both directions.

Agents on different runtimes share catalogs, and the API decodes every agent's
result pages with its own (default-runtime) DuckDB. These pin what that sharing
may assume, against a live Polaris, object store and DuckLake metadata database:

- Iceberg tables written by either runtime read on the other;
- a table either runtime creates, changes and deletes from is read and changed
  further by the other, on both catalog kinds, with DuckLake's inlined rows and
  DuckHaven's maintenance statements included;
- a DuckLake catalog either runtime creates in the format the API names is read and
  written by both, and stays in that format;
- a DuckLake catalog a runtime creates of its own accord is in the format the
  manifest gives it, which a newer runtime's catalog shows an older one cannot open:
  why the API names one. Should a future build stop doing that, this fails, and the
  manifest's formats need updating;
- result pages written by either runtime decode on the other.

Each runtime runs in its own virtualenv (`make test-agent-runtime RUNTIME=<id>`
builds `.venv-duckdb<id>`); a runtime without one is skipped. Opt-in:
`pytest tests/runtime_compat -m runtime_compat`, nightly in CI.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from testkit import polaris as dh_polaris

from api.services.maintenance import verbs
from duckhaven_shared.runtimes import DEFAULT_RUNTIME_ID, DUCKLAKE_CREATE_FORMAT, RUNTIMES

pytestmark = pytest.mark.runtime_compat

ROOT = Path(__file__).resolve().parents[2]
WORKER = Path(__file__).with_name("worker.py")

OTHERS = [r.id for r in RUNTIMES.values() if r.id != DEFAULT_RUNTIME_ID and r.status != "retired"]


def _python(runtime_id: str) -> str:
    if runtime_id == DEFAULT_RUNTIME_ID:
        return sys.executable
    path = ROOT / f".venv-duckdb{runtime_id}" / "bin" / "python"
    if not path.exists():
        pytest.skip(f"no virtualenv for runtime {runtime_id}; run make test-agent-runtime")
    return str(path)


def _run(runtime_id: str, action: str, **args) -> dict:
    out = subprocess.run(
        [_python(runtime_id), str(WORKER), action, json.dumps(args)],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=180,
        check=True,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def _ok(result: dict) -> dict:
    assert result["ok"], result
    return result


@pytest.fixture
async def iceberg_catalog():
    base = os.getenv("POLARIS_BASE_URL")
    if not base or not os.getenv("POLARIS_S3_BUCKET"):
        pytest.skip("POLARIS_BASE_URL / POLARIS_S3_BUCKET not set")
    creds = dh_polaris.env_creds()
    async with dh_polaris.s3_catalog(base, creds, prefix="dh_rtc") as (catalog, namespace):
        yield {
            "catalog": catalog,
            "namespace": namespace,
            "polaris": base,
            "client_id": creds[0],
            "client_secret": creds[1],
        }


@pytest.fixture
def ducklake_meta():
    url = os.getenv("DUCKLAKE_DATABASE_URL")
    if not url:
        pytest.skip("DUCKLAKE_DATABASE_URL not set")
    parts = urlsplit(url)
    return {
        "host": os.getenv("DUCKLAKE_AGENT_HOST", parts.hostname),
        "port": int(os.getenv("DUCKLAKE_AGENT_PORT", parts.port or 5432)),
        "database": parts.path.lstrip("/"),
        "user": parts.username,
        "password": parts.password,
    }


@pytest.mark.parametrize("other", OTHERS)
async def test_iceberg_tables_read_across_runtimes(iceberg_catalog, other):
    _ok(_run(DEFAULT_RUNTIME_ID, "iceberg_write", id=101, label="from-default", **iceberg_catalog))
    rows = _ok(_run(other, "iceberg_read", **iceberg_catalog))["rows"]
    assert [101, "from-default"] in rows

    _ok(_run(other, "iceberg_write", id=102, label="from-other", **iceberg_catalog))
    rows = _ok(_run(DEFAULT_RUNTIME_ID, "iceberg_read", **iceberg_catalog))["rows"]
    assert [101, "from-default"] in rows and [102, "from-other"] in rows


BOTH_WAYS = pytest.mark.parametrize("direction", ["default-first", "other-first"])


def _order(other: str, direction: str) -> tuple[str, str]:
    """Which runtime goes first, and which second."""
    runtimes = (DEFAULT_RUNTIME_ID, other)
    return runtimes if direction == "default-first" else runtimes[::-1]


@BOTH_WAYS
@pytest.mark.parametrize("other", OTHERS)
def test_a_ducklake_catalog_dispatch_creates_serves_both_runtimes(
    ducklake_meta, tmp_path, other, direction
):
    """With the format the API sends on an attach, whichever runtime creates it."""
    first, second = _order(other, direction)
    lake = {
        "meta": ducklake_meta,
        "schema": f"rtc_{uuid.uuid4().hex[:8]}",
        "data_path": f"{tmp_path}/",
        "create_format": DUCKLAKE_CREATE_FORMAT,
    }
    for number, runtime in enumerate((first, second, first), start=1):
        written = _ok(_run(runtime, "ducklake_write", id=number, label=runtime, **lake))
        assert written["format"] == DUCKLAKE_CREATE_FORMAT
    for runtime in (first, second):
        rows = _ok(_run(runtime, "ducklake_read", **lake))["rows"]
        assert rows == [[1, first], [2, second], [3, first]]


@BOTH_WAYS
@pytest.mark.parametrize("other", OTHERS)
def test_a_catalog_created_without_the_option_matches_the_manifest(
    ducklake_meta, tmp_path, other, direction
):
    """The manifest names the format a runtime gives a catalog of its own accord and
    which formats each opens; this holds it to what the extensions actually do. The
    exact format matters: the dispatch gate compares it to each runtime's formats."""
    creator, reader = _order(other, direction)
    lake = {
        "meta": ducklake_meta,
        "schema": f"rtc_{uuid.uuid4().hex[:8]}",
        "data_path": f"{tmp_path}/",
    }
    written = _ok(_run(creator, "ducklake_write", id=1, label="creator", **lake))
    assert written["format"] == RUNTIMES[creator].ducklake_format

    declared_open = RUNTIMES[creator].ducklake_format in RUNTIMES[reader].ducklake_formats
    read = _run(reader, "ducklake_read", **lake)
    assert read["ok"] is declared_open, read

    # The option opens an existing catalog or refuses it; it never changes one.
    asked = _run(creator, "ducklake_read", create_format=DUCKLAKE_CREATE_FORMAT, **lake)
    assert asked["ok"] is (written["format"] == DUCKLAKE_CREATE_FORMAT), asked
    again = _ok(_run(creator, "ducklake_write", id=2, label="creator", **lake))
    assert again["format"] == written["format"]


# What the first runtime leaves behind, and what the second changes in it. Each
# step touches rows the other wrote, and the first reads the result back.
_READ = "SELECT id, label, amount FROM t ORDER BY id"
_FIRST = [
    "CREATE TABLE t AS SELECT i::INTEGER AS id, 'a' AS label, (i * 1.5)::DECIMAL(10, 2) AS amount "
    "FROM range(5) r(i)",
    "UPDATE t SET label = 'b' WHERE id = 1",
    "DELETE FROM t WHERE id = 4",
]
_AFTER_FIRST = [["0", "a", "0.00"], ["1", "b", "1.50"], ["2", "a", "3.00"], ["3", "a", "4.50"]]
_SECOND = [
    "INSERT INTO t VALUES (10, 'c', 10.00)",
    "UPDATE t SET label = 'd' WHERE id = 1",
    "DELETE FROM t WHERE id = 0",
    "MERGE INTO t USING (SELECT * FROM (VALUES (2, 'e'), (11, 'f')) v(id, label)) s ON t.id = s.id "
    "WHEN MATCHED THEN UPDATE SET label = s.label "
    "WHEN NOT MATCHED THEN INSERT VALUES (s.id, s.label, 11.00)",
]
_AFTER_SECOND = [
    ["1", "d", "1.50"],
    ["2", "e", "3.00"],
    ["3", "a", "4.50"],
    ["10", "c", "10.00"],
    ["11", "f", "11.00"],
]
_ADD_COLUMN = "ALTER TABLE t ADD COLUMN note VARCHAR"


@BOTH_WAYS
@pytest.mark.parametrize("other", OTHERS)
async def test_iceberg_changes_carry_across_runtimes(iceberg_catalog, other, direction):
    first, second = _order(other, direction)

    def run(runtime: str, *statements: str, read: str = _READ) -> list[list[str]]:
        args = {"statements": statements, "read": read, **iceberg_catalog}
        return _ok(_run(runtime, "iceberg_run", **args))["rows"]

    assert run(first, *_FIRST) == _AFTER_FIRST
    assert run(second) == _AFTER_FIRST
    assert run(second, *_SECOND, _ADD_COLUMN) == _AFTER_SECOND
    assert run(first) == _AFTER_SECOND
    assert run(first, read="SELECT DISTINCT note FROM t") == [["None"]]


@BOTH_WAYS
@pytest.mark.parametrize("other", OTHERS)
def test_ducklake_changes_carry_across_runtimes(ducklake_meta, tmp_path, other, direction):
    """Rows this few stay inlined in the metadata database, in tables whose columns
    the two formats name differently, until a maintenance statement writes them out."""
    first, second = _order(other, direction)
    lake = {
        "meta": ducklake_meta,
        "schema": f"rtc_{uuid.uuid4().hex[:8]}",
        "data_path": f"{tmp_path}/",
        "create_format": DUCKLAKE_CREATE_FORMAT,
    }
    use = 'USE "lake"."main"'

    def run(runtime: str, *statements: str, read: str = _READ) -> dict:
        args = {"statements": [use, *statements], "read": read, **lake}
        return _ok(_run(runtime, "ducklake_run", **args))

    def maintain(*kinds: str) -> list[str]:
        return [
            sql
            for kind in kinds
            for sql in verbs.render(
                kind, catalog="lake", schema="main", table="t", retention_days=0
            )
        ]

    written = run(first, *_FIRST)
    assert written["rows"] == _AFTER_FIRST
    assert written["data_files"] == 0, "the rows were meant to be inlined"
    assert run(second)["rows"] == _AFTER_FIRST
    changed = run(second, *_SECOND, _ADD_COLUMN)
    assert changed["rows"] == _AFTER_SECOND
    assert run(first)["rows"] == _AFTER_SECOND

    # Each writes out, compacts and cleans up what the other left.
    flushed = run(first, *maintain("flush_inlined_data"))
    assert flushed["rows"] == _AFTER_SECOND
    # 2.0 inlines a small MERGE too; 1.5 writes it to a file.
    assert flushed["data_files"] > changed["data_files"]
    grown = run(second, "INSERT INTO t SELECT i, 'g', i, 'n' FROM range(100, 200) r(i)")
    assert grown["data_files"] > flushed["data_files"]
    rows = run(second, "DELETE FROM t WHERE id >= 100 AND id <> 150")["rows"]
    assert rows == [*_AFTER_SECOND, ["150", "g", "150.00"]]
    maintenance = maintain(
        "rewrite_data_files", "compact_small_files", "expire_snapshots", "cleanup_orphans"
    )
    assert run(first, *maintenance)["rows"] == rows
    assert run(second, *maintenance)["rows"] == rows

    last = run(DEFAULT_RUNTIME_ID)
    assert last["rows"] == rows
    assert last["format"] == DUCKLAKE_CREATE_FORMAT, "it was migrated"


@pytest.mark.parametrize("other", OTHERS)
@pytest.mark.parametrize("direction", ["default-to-other", "other-to-default"])
def test_result_pages_decode_across_runtimes(tmp_path, other, direction):
    writer, reader = (
        (DEFAULT_RUNTIME_ID, other)
        if direction == "default-to-other"
        else (other, DEFAULT_RUNTIME_ID)
    )
    path = str(tmp_path / "page.parquet")
    _ok(_run(writer, "parquet_write", path=path))

    assert (
        _ok(_run(reader, "parquet_read", path=path))["rows"]
        == _ok(_run(writer, "parquet_read", path=path))["rows"]
    )
