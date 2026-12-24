"""Migration 0075 gives ``credentials`` a workspace, for its agents' Polaris login.

Drives just 0075's ``upgrade``/``downgrade`` against a bare SQLite connection via an
Alembic operations context (the full chain can't run on SQLite), mirroring
``test_migration_0073``.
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
    / "0075_workspace_polaris_principal.py"
)


@pytest.fixture
def migration_module():
    spec = importlib.util.spec_from_file_location("migration_0075", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_revision_links_to_0074(migration_module):
    assert (migration_module.revision, migration_module.down_revision) == ("0075", "0074")


def test_upgrade_adds_the_workspace_and_downgrade_drops_the_logins(migration_module):
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE workspaces (id CHAR(32) PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE credentials (id CHAR(32) PRIMARY KEY, kind VARCHAR(50))"))
        conn.execute(text("INSERT INTO credentials VALUES ('s', 'session')"))
        migration_module.op = Operations(MigrationContext.configure(conn))

        migration_module.upgrade()
        [key] = inspect(conn).get_foreign_keys("credentials")
        assert (key["constrained_columns"], key["options"]) == (
            ["workspace_id"],
            {"ondelete": "CASCADE"},
        )
        [unique] = inspect(conn).get_unique_constraints("credentials")
        assert unique["column_names"] == ["workspace_id"]
        conn.execute(text("INSERT INTO workspaces VALUES ('w')"))
        conn.execute(text("INSERT INTO credentials VALUES ('p', 'polaris_principal', 'w')"))

        migration_module.downgrade()
        assert "workspace_id" not in {c["name"] for c in inspect(conn).get_columns("credentials")}
        assert conn.execute(text("SELECT id FROM credentials")).scalars().all() == ["s"]
