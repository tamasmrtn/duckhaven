"""Every function the engine offers that could reach past the statement gates.

A DuckDB or extension release can add functions, and the gates match functions by
name, so one nobody has looked at would be let through. This lists what the
runtime's engine has and fails on a name that is neither matched by a gate nor
reviewed below. CI runs this folder on every runtime, so a version bump that adds
a function fails here until it is classified.

To classify one: add it to the gate it belongs to (`sql_denylist`,
`statement_policy._FILE_FUNCTION_NAMES`, or the sets in `grants`), or to `REVIEWED`
if any user may call it. It needs network access to install the extensions.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from agent.executor.runner import _BACKEND_IO_EXTENSION, _CATALOG_KIND_EXTENSIONS
from api.services import grants, sql_denylist, statement_policy

pytestmark = pytest.mark.integration

GATED = (
    sql_denylist.DENIED_FUNCTIONS
    | sql_denylist.SQL_STRING_FUNCTIONS
    | sql_denylist.SQL_STRING_TABLE_MACROS
    | sql_denylist.CREDENTIAL_FUNCTIONS
    | sql_denylist.ENGINE_WRITE_FUNCTIONS
    | statement_policy._FILE_FUNCTION_NAMES
    | grants._CATALOG_META_FUNCTIONS
    | grants._STRING_NAMED_FUNCTIONS
    | grants._DUCKLAKE_READ_METHODS
)

# Read no catalog, file or credential, and change nothing another user can see.
REVIEWED = frozenset(
    {
        # Generate or unpack rows.
        *("generate_series", "range", "repeat", "repeat_row", "unnest", "json_each", "json_tree"),
        *("icu_calendar_names", "pg_timezone_names", "summary"),
        *("test_all_types", "test_vector_types", "seq_scan"),
        # Change from call to call.
        *("random", "setseed", "gen_random_uuid", "uuid", "uuidv4", "uuidv7", "sleep_ms"),
        *("error", "stats", "vector_type", "iceberg_verify_equality_deletes"),
        *("currval", "nextval", "write_log"),
        # Describe the connection.
        *("current_connection_id", "current_query", "current_query_id", "current_transaction_id"),
        # Describe the engine: its functions, settings and memory, not its data.
        *("duckdb_approx_database_count", "duckdb_available_metrics", "duckdb_connection_count"),
        *("duckdb_coordinate_systems", "duckdb_dialects", "duckdb_eviction_queues"),
        *("duckdb_extension_repositories", "duckdb_extensions", "duckdb_external_resource_types"),
        *("duckdb_functions", "duckdb_grammar_extensions", "duckdb_keywords"),
        *("duckdb_log_contexts", "duckdb_logs", "duckdb_logs_parsed", "duckdb_memory"),
        *("duckdb_optimizers", "duckdb_prepared_statements", "duckdb_profiling_settings"),
        # Names the parameters a kind of secret takes, not any secret.
        *("duckdb_secret_type_parameters", "duckdb_secret_types"),
        *("duckdb_settings", "duckdb_temporary_files", "duckdb_types", "duckdb_variables"),
        *("pragma_collations", "pragma_database_size", "pragma_platform", "pragma_user_agent"),
        "pragma_version",
    }
)


@pytest.fixture(scope="module")
def engine_functions(tmp_path_factory: pytest.TempPathFactory) -> set[str]:
    """Table functions, and scalar functions with side effects, with every extension an
    agent loads. A `pragma` is not callable from a query: `PRAGMA` has its own allowlist."""
    directory: Path = tmp_path_factory.mktemp("extensions")
    extensions = {
        ext
        for ext in (
            *_BACKEND_IO_EXTENSION.values(),
            *(ext for names in _CATALOG_KIND_EXTENSIONS.values() for ext in names),
        )
        if ext is not None
    }
    with duckdb.connect(config={"extension_directory": str(directory)}) as conn:
        # `iceberg` loads `avro` itself.
        for ext in sorted(extensions | {"icu", "json", "parquet", "avro"}):
            conn.execute(f"INSTALL {ext}")
            conn.execute(f"LOAD {ext}")
        rows = conn.execute(
            "SELECT DISTINCT lower(function_name) FROM duckdb_functions() "
            "WHERE function_type IN ('table', 'table_macro') "
            "OR (function_type = 'scalar' AND stability = 'VOLATILE')"
        ).fetchall()
    return {name for (name,) in rows}


def test_every_function_is_gated_or_reviewed(engine_functions: set[str]) -> None:
    unknown = {
        name
        for name in engine_functions - GATED - REVIEWED
        if not name.startswith(sql_denylist.DUCKLAKE_FUNCTION_PREFIX)
    }
    assert not unknown, f"Classify these functions (see this module's docstring): {sorted(unknown)}"


def test_a_function_is_not_both_gated_and_reviewed() -> None:
    assert not GATED & REVIEWED
