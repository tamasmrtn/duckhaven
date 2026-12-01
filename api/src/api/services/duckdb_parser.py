"""The API's own DuckDB: the parser behind its SQL checks, and the result decoder.

It runs the default runtime's DuckDB, and reads statements the same way on every
line a runtime may have. What differs between lines is kept here, so the checks
that use it need not know which one they are on.
"""

from __future__ import annotations

import functools
import threading
from typing import Any

import duckdb

_default_lock = threading.Lock()
_default_installed = False


@functools.cache
def _config() -> dict[str, Any]:
    with duckdb.connect(config={"threads": 1}) as conn:
        sql = "SELECT count(*) FROM duckdb_settings() WHERE name = 'async_threads'"
        has_async_threads = conn.execute(sql).fetchone()[0]
    return {"threads": 1, **({"async_threads": 1} if has_async_threads else {})}


def connect() -> duckdb.DuckDBPyConnection:
    """An in-memory database on the calling thread alone.

    A default one keeps a worker per core for as long as it is open, and DuckDB 2
    another four per core for async I/O. Parsing needs none of them, and decoding a
    page is no faster with them (measured: 10,000 rows in about 20 ms either way).
    """
    return duckdb.connect(config=_config())


def extract_statements(sql: str) -> list[duckdb.Statement]:
    """``sql`` parsed into statements. Raises ``duckdb.Error`` when it does not parse."""
    global _default_installed
    if not _default_installed:
        # `duckdb.extract_statements` parses on the module's default connection, which
        # it opens at the default size the first time.
        with _default_lock:
            if not _default_installed:
                duckdb.set_default_connection(connect())
                _default_installed = True
    return duckdb.extract_statements(sql)


def statement_type(statement: duckdb.Statement) -> duckdb.StatementType | None:
    """The statement's type, or ``None`` for one the Python binding has no name for.

    DuckDB 2 raises for those (``CONNECT``, ``UPDATE EXTENSIONS``); 1.5 answers a
    member named ``???``. Callers refuse every type they don't list, and both.
    """
    try:
        return statement.type
    except ValueError:
        return None
