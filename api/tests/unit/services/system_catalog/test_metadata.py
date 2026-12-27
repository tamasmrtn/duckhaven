"""What a finished statement marks for info_schema to re-read."""

from __future__ import annotations

import uuid

import pytest

from api.services.system_catalog.metadata import Change, _Attachments, changes, resolve


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("CREATE TABLE sales.analytics.orders (id INT);", [Change("sales", "analytics", "orders")]),
        ("CREATE OR REPLACE TABLE orders AS SELECT 1;", [Change(None, None, "orders")]),
        ("DROP TABLE IF EXISTS analytics.orders;", [Change(None, "analytics", "orders")]),
        ("INSERT INTO analytics.orders SELECT 1;", [Change(None, "analytics", "orders")]),
        ("UPDATE orders SET id = 2;", [Change(None, None, "orders")]),
        ("DELETE FROM orders;", [Change(None, None, "orders")]),
        ("TRUNCATE orders;", [Change(None, None, "orders")]),
        ("COPY orders FROM 's3://bucket/orders.parquet';", [Change(None, None, "orders")]),
        (
            "ALTER TABLE sales.analytics.orders RENAME TO orders_old;",
            [Change("sales", "analytics", "orders"), Change("sales", "analytics", "orders_old")],
        ),
        ("ALTER TABLE orders ADD COLUMN note VARCHAR;", [Change(None, None, "orders")]),
        ("ALTER TABLE orders SET SORTED BY (id);", [Change(None, None, "orders")]),
        ("ALTER TABLE orders RESET SORTED BY;", [Change(None, None, "orders")]),
        ("CREATE TABLE orders SORTED BY (id) AS SELECT 1 AS id;", [Change(None, None, "orders")]),
        # A schema re-reads its whole catalog.
        ("CREATE SCHEMA sales.analytics;", [Change("sales", None, None)]),
        ("DROP SCHEMA analytics CASCADE;", [Change(None, None, None)]),
        # A macro re-reads its catalog: the one it names, or its schema's.
        ("CREATE MACRO twice(x) AS x * 2;", [Change(None, None, None)]),
        (
            "CREATE OR REPLACE MACRO sales.analytics.recent(n) AS TABLE SELECT * FROM ops.raw.e;",
            [Change("sales", "analytics", None)],
        ),
        ("DROP MACRO sales.analytics.recent;", [Change("sales", "analytics", None)]),
        # sqlglot cannot parse a parameter default, so the current catalog.
        ("CREATE MACRO add_tax(x, rate := 0.2) AS x * (1 + rate);", [Change(None, None, None)]),
        # A view is listed in info_schema.tables; what it selects from is untouched.
        (
            "COMMENT ON TABLE sales.analytics.orders IS 'x';",
            [Change("sales", "analytics", "orders")],
        ),
        ("COMMENT ON COLUMN analytics.orders.id IS 'x';", [Change(None, "analytics", "orders")]),
        ("COMMENT ON VIEW v IS 'x';", [Change(None, None, "v")]),
        ("COMMENT ON MACRO m IS 'x';", []),
        ("CREATE VIEW v AS SELECT * FROM t;", [Change(None, None, "v")]),
        (
            "CREATE OR REPLACE VIEW sales.analytics.v AS SELECT 1;",
            [Change("sales", "analytics", "v")],
        ),
        ("DROP VIEW analytics.v;", [Change(None, "analytics", "v")]),
        # Not listed in info_schema.
        ("COPY orders TO 'out.parquet';", []),
        # Unreadable: the current catalog, for all this can tell.
        ("CREATE TABLE (;", [Change(None, None, None)]),
    ],
)
def test_what_a_statement_changes(sql, expected):
    assert changes(sql) == expected


SALES, OPS = uuid.uuid4(), uuid.uuid4()
ATTACHED = _Attachments(by_name={"sales": SALES, "ops": OPS}, default=SALES)


@pytest.mark.parametrize(
    ("change", "active", "expected"),
    [
        (Change("sales", "analytics", "orders"), (None, None), [(SALES, "analytics", "orders")]),
        (Change("SALES", "analytics", "orders"), (None, None), [(SALES, "analytics", "orders")]),
        # Unqualified: the current catalog and schema.
        (Change(None, None, "orders"), ("ops", "raw"), [(OPS, "raw", "orders")]),
        (Change(None, None, "orders"), (None, "raw"), [(SALES, "raw", "orders")]),
        # No schema to go on: the whole catalog.
        (Change(None, None, "orders"), ("ops", None), [(OPS, None, None)]),
        (Change(None, None, None), ("ops", None), [(OPS, None, None)]),
        # `ops.orders` is a schema of the current catalog, or the catalog `ops`.
        (
            Change(None, "ops", "orders"),
            (None, None),
            [(OPS, None, None), (SALES, "ops", "orders")],
        ),
        # A catalog the workspace does not have.
        (Change("elsewhere", "analytics", "orders"), (None, None), []),
        (Change("ops", None, None), (None, None), [(OPS, None, None)]),
    ],
)
def test_which_catalog_a_change_marks(change, active, expected):
    assert resolve(change, ATTACHED, *active) == expected
