"""A name that does not bind is looked up only where the statement named it.

DuckDB's "Did you mean" error lists the tables of up to ``catalog_error_max_schemas``
schemas across every attached catalog. On Iceberg that is one REST call per
namespace for every statement that names a table that does not exist yet (issue
#598), so the agent's connections switch that scan off.
"""

import duckdb
import pytest

from agent.executor.runner import open_and_attach


@pytest.fixture
def conn():
    conn = open_and_attach()
    conn.execute("CREATE TABLE main.orders (id INTEGER)")
    conn.execute("ATTACH ':memory:' AS other")
    conn.execute("CREATE SCHEMA other.sales")
    conn.execute("CREATE TABLE other.sales.invoices (id INTEGER)")
    yield conn
    conn.close()


def test_a_misspelled_table_still_gets_a_hint_from_its_own_schema(conn):
    with pytest.raises(duckdb.CatalogException, match='Did you mean "orders"'):
        conn.execute("SELECT * FROM main.ordrs")


def test_other_schemas_are_not_searched_for_a_hint(conn):
    with pytest.raises(duckdb.CatalogException) as excinfo:
        conn.execute("SELECT * FROM main.invoices")
    assert "other.sales" not in str(excinfo.value)


def test_a_locked_connection_cannot_turn_the_scan_back_on():
    conn = open_and_attach(lock_config=True)
    with pytest.raises(duckdb.Error, match="locked"):
        conn.execute("SET catalog_error_max_schemas = 100")
