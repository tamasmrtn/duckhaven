"""Migration 0074 removes static agents and makes provider/lifecycle NOT NULL.

Drives just 0074's ``upgrade``/``downgrade`` against a bare SQLite connection via
an Alembic operations context (the full chain can't run on SQLite), mirroring
``test_migration_0073``. Foreign keys are left unenforced here, because SQLite's
batch mode recreates the ``agents`` table and an enforced cascade would empty the
children; this covers the statements the migration runs itself. What the foreign
keys do on Postgres is covered by ``test_remove_static_agents_pg``.
"""

import importlib.util
from pathlib import Path

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

MIGRATION = (
    Path(__file__).resolve().parents[2] / "alembic" / "versions" / "0074_remove_static_agents.py"
)

STATIC, ELASTIC = "s" * 32, "e" * 32


@pytest.fixture
def migration_module():
    spec = importlib.util.spec_from_file_location("migration_0074", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _schema(conn) -> None:
    conn.execute(
        text(
            "CREATE TABLE agents (id CHAR(32) PRIMARY KEY, name VARCHAR(255), "
            "provider VARCHAR(32), lifecycle VARCHAR(20))"
        )
    )
    conn.execute(
        text(
            "CREATE TABLE workspaces "
            "(id CHAR(32) PRIMARY KEY, slug TEXT, default_agent_id CHAR(32))"
        )
    )
    conn.execute(
        text(
            "CREATE TABLE queries (id CHAR(32) PRIMARY KEY, agent_id CHAR(32), "
            "status VARCHAR(20), error TEXT, finished_at TIMESTAMP, session_id CHAR(32))"
        )
    )
    conn.execute(
        text(
            "CREATE TABLE sql_sessions (id CHAR(32) PRIMARY KEY, agent_id CHAR(32), "
            "status VARCHAR(20), error TEXT, close_reason VARCHAR(32), closed_at TIMESTAMP)"
        )
    )
    conn.execute(
        text("CREATE TABLE saved_queries (id CHAR(32) PRIMARY KEY, default_agent_id CHAR(32))")
    )
    conn.execute(
        text("CREATE TABLE table_metadata (id CHAR(32) PRIMARY KEY, last_write_agent_id CHAR(32))")
    )
    conn.execute(
        text(
            "CREATE TABLE credentials (id CHAR(32) PRIMARY KEY, kind VARCHAR(50), "
            "agent_id CHAR(32), token TEXT)"
        )
    )


def _seed(conn) -> None:
    conn.execute(
        text(
            f"INSERT INTO agents VALUES ('{STATIC}', 'operator-box', NULL, NULL), "
            f"('{ELASTIC}', 'elastic-1', 'docker', 'running')"
        )
    )
    conn.execute(text(f"INSERT INTO workspaces VALUES ('w1', 'analytics', '{STATIC}')"))
    conn.execute(
        text(
            "INSERT INTO queries (id, agent_id, status) "
            f"VALUES ('q1', '{STATIC}', 'done'), ('q2', '{ELASTIC}', 'done')"
        )
    )
    conn.execute(
        text(f"INSERT INTO saved_queries VALUES ('sq1', '{STATIC}'), ('sq2', '{ELASTIC}')")
    )
    conn.execute(text(f"INSERT INTO table_metadata VALUES ('t1', '{STATIC}')"))
    conn.execute(
        text(
            "INSERT INTO credentials VALUES "
            "('c1', 'agent_bootstrap', NULL, 'unbound'), "
            f"('c2', 'agent_bootstrap', '{ELASTIC}', 'bound'), "
            f"('c3', 'agent_session', '{ELASTIC}', 'session')"
        )
    )


def _nullable(conn, column: str) -> bool:
    return next(c for c in inspect(conn).get_columns("agents") if c["name"] == column)["nullable"]


def test_revision_links_to_0073(migration_module):
    assert migration_module.revision == "0074"
    assert migration_module.down_revision == "0073"


def test_upgrade_removes_static_agents_and_keeps_history(migration_module):
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        _schema(conn)
        _seed(conn)
        migration_module.op = Operations(MigrationContext.configure(conn))

        migration_module.upgrade()

        assert conn.execute(text("SELECT id FROM agents")).scalars().all() == [ELASTIC]
        # History survives, pointing at no agent; the elastic agent's is untouched.
        assert dict(conn.execute(text("SELECT id, agent_id FROM queries")).all()) == {
            "q1": None,
            "q2": ELASTIC,
        }
        assert dict(conn.execute(text("SELECT id, default_agent_id FROM saved_queries")).all()) == {
            "sq1": None,
            "sq2": ELASTIC,
        }
        assert conn.execute(text("SELECT last_write_agent_id FROM table_metadata")).scalar() is None
        # Only the token that could enroll a static agent goes.
        assert sorted(conn.execute(text("SELECT token FROM credentials")).scalars()) == [
            "bound",
            "session",
        ]


def test_upgrade_makes_provider_and_lifecycle_required(migration_module):
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        _schema(conn)
        migration_module.op = Operations(MigrationContext.configure(conn))
        assert _nullable(conn, "provider") and _nullable(conn, "lifecycle")

        migration_module.upgrade()
        assert not _nullable(conn, "provider")
        assert not _nullable(conn, "lifecycle")

        migration_module.downgrade()
        assert _nullable(conn, "provider") and _nullable(conn, "lifecycle")


def test_upgrade_fails_what_was_still_running_on_a_static_agent(migration_module):
    """Nothing saw the static agent disconnect, so its open sessions and unfinished
    runs are failed as a disconnect would have; a provisioned agent's are kept."""
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        _schema(conn)
        _seed(conn)
        conn.execute(
            text(
                "INSERT INTO sql_sessions (id, agent_id, status) VALUES "
                f"('s1', '{STATIC}', 'open'), ('s2', '{ELASTIC}', 'open'), "
                f"('s3', '{STATIC}', 'closed')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO queries (id, agent_id, status, session_id) VALUES "
                f"('q3', '{STATIC}', 'running', NULL), "
                "('q4', NULL, 'queued', 's1'), "
                f"('q5', '{ELASTIC}', 'running', 's2')"
            )
        )
        migration_module.op = Operations(MigrationContext.configure(conn))

        migration_module.upgrade()

        sessions = {
            r.id: (r.status, r.close_reason)
            for r in conn.execute(text("SELECT id, status, close_reason FROM sql_sessions"))
        }
        assert sessions == {
            "s1": ("failed", "agent_disconnect"),
            "s2": ("open", None),
            "s3": ("closed", None),
        }
        runs = {
            r.id: (r.status, r.error)
            for r in conn.execute(text("SELECT id, status, error FROM queries"))
        }
        assert runs["q3"] == ("failed", "agent disconnected")
        assert runs["q4"] == ("failed", "agent disconnected")
        assert runs["q5"] == ("running", None)
        assert runs["q1"] == ("done", None)
        assert conn.execute(
            text("SELECT finished_at IS NOT NULL FROM queries WHERE id = 'q3'")
        ).scalar()


def test_a_provisioned_row_without_a_lifecycle_does_not_fail_the_upgrade(migration_module):
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        _schema(conn)
        conn.execute(text(f"INSERT INTO agents VALUES ('{ELASTIC}', 'e', 'docker', NULL)"))
        migration_module.op = Operations(MigrationContext.configure(conn))

        migration_module.upgrade()

        assert conn.execute(text("SELECT lifecycle FROM agents")).scalar() == "failed"
