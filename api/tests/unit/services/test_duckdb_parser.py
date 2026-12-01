"""The one place the API opens DuckDB (``services/duckdb_parser.py``)."""

from __future__ import annotations

import subprocess
import sys

import duckdb
import pytest

from api.services import duckdb_parser

_SIZE = (
    "SELECT name, value FROM duckdb_settings() WHERE name IN ('threads', 'async_threads') "
    "AND value <> '1'"
)


def test_a_connection_keeps_one_thread_of_each_kind() -> None:
    with duckdb_parser.connect() as conn:
        assert conn.execute(_SIZE).fetchall() == []


def test_parsing_opens_no_full_size_database() -> None:
    """``duckdb.extract_statements`` opens the module's default connection. In a
    process of its own, so no other test has opened it first."""
    code = (
        "import duckdb; from api.services.duckdb_parser import extract_statements; "
        "extract_statements('SELECT 1'); "
        f'print(duckdb.execute("{_SIZE}").fetchall())'
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_statement_type() -> None:
    (statement,) = duckdb_parser.extract_statements("SELECT 1")
    assert duckdb_parser.statement_type(statement) == duckdb.StatementType.SELECT


@pytest.mark.parametrize("sql", ["UPDATE EXTENSIONS", "CONNECT 'x'"])
def test_a_type_the_binding_cannot_name_does_not_raise(sql: str) -> None:
    try:
        (statement,) = duckdb_parser.extract_statements(sql)
    except duckdb.ParserException:
        return  # a statement this line does not have
    kind = duckdb_parser.statement_type(statement)
    assert kind is None or kind.name == "???"
