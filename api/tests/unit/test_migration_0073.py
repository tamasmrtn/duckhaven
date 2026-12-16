"""Migration 0073 lets an export's target catalog be dropped (#619).

Drives just 0073's ``upgrade``/``downgrade`` against a bare SQLite connection via
an Alembic operations context (the full chain can't run on SQLite), mirroring
``test_migration_0032``. SQLite does not enforce the key, so this checks the
constraint's declared ``ON DELETE``; ``test_catalog_export_drop_pg`` checks the
behaviour on Postgres.
"""

import importlib.util
from pathlib import Path

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "0073_catalog_export_target_set_null.py"
)


@pytest.fixture
def migration_module():
    spec = importlib.util.spec_from_file_location("migration_0073", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _target_fk_ondelete(conn) -> str | None:
    for fk in inspect(conn).get_foreign_keys("catalog_exports"):
        if fk["constrained_columns"] == ["target_catalog_id"]:
            return fk["options"].get("ondelete")
    raise AssertionError("no foreign key on target_catalog_id")


def test_revision_links_to_0072(migration_module):
    assert migration_module.revision == "0073"
    assert migration_module.down_revision == "0072"


def test_upgrade_sets_null_and_downgrade_restores_it(migration_module):
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE catalogs (id CHAR(32) PRIMARY KEY)"))
        conn.execute(
            text(
                "CREATE TABLE catalog_exports "
                "(id CHAR(32) PRIMARY KEY, target_catalog_id CHAR(32), "
                "CONSTRAINT catalog_exports_target_catalog_id_fkey "
                "FOREIGN KEY (target_catalog_id) REFERENCES catalogs (id))"
            )
        )
        migration_module.op = Operations(MigrationContext.configure(conn))
        assert _target_fk_ondelete(conn) is None

        migration_module.upgrade()
        assert _target_fk_ondelete(conn) == "SET NULL"

        migration_module.downgrade()
        assert _target_fk_ondelete(conn) is None
