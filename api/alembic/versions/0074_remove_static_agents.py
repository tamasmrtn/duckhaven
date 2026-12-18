"""Remove static agents: every agent is provisioned by the control plane

Revision ID: 0074
Revises: 0073
Create Date: 2026-12-17

A static agent was one an operator ran: it enrolled with a bootstrap token bound
to no row, and the API created its ``agents`` row with ``provider`` NULL. Agents
are only ever provisioned now, so those rows can never connect again.

The API that would have seen such an agent disconnect is gone before the
migration runs, so its SQL sessions and unfinished runs are first failed the way
a disconnect fails them (``sql_sessions.service.fail_sessions_for_agent``):
otherwise a session stays ``open`` with no agent and a run stays ``running`` for
good. The rows are then deleted the way ``compute.service.delete_agent`` deletes
one:

- the references without an ``ON DELETE`` rule are nulled first, so query history,
  saved queries and table metadata keep their rows and show an unknown agent;
- workspace defaults, worksheets, schedules, SQL sessions, run targets and result
  cache entries are ``SET NULL`` by their foreign keys, so a workspace whose default
  was a static agent picks compute automatically from now on;
- grants, credentials, lifecycle events and metrics cascade.

Unbound bootstrap tokens, which could only enroll a static agent, are deleted too.
``agents.provider`` and ``agents.lifecycle`` then become NOT NULL.

The downgrade only relaxes the constraints: the deleted rows cannot come back.
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0074"
down_revision: str | None = "0073"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

_STATIC = "SELECT id FROM agents WHERE provider IS NULL"


def upgrade() -> None:
    conn = op.get_bind()
    defaults = (
        conn.execute(sa.text(f"SELECT slug FROM workspaces WHERE default_agent_id IN ({_STATIC})"))
        .scalars()
        .all()
    )
    if defaults:
        logger.warning(
            "Removing static agents that were the default compute of workspace(s) %s; "
            "they now pick compute automatically",
            ", ".join(sorted(defaults)),
        )

    # What a disconnect would have done: the held connections are gone.
    op.execute(
        "UPDATE queries SET status = 'failed', error = 'agent disconnected', "
        "finished_at = CURRENT_TIMESTAMP "
        f"WHERE status IN ('queued', 'running') AND (agent_id IN ({_STATIC}) OR session_id IN "
        f"(SELECT id FROM sql_sessions WHERE agent_id IN ({_STATIC})))"
    )
    op.execute(
        "UPDATE sql_sessions SET status = 'failed', error = 'agent disconnected', "
        "close_reason = 'agent_disconnect', closed_at = CURRENT_TIMESTAMP "
        f"WHERE status IN ('opening', 'open', 'closing') AND agent_id IN ({_STATIC})"
    )

    op.execute(f"UPDATE queries SET agent_id = NULL WHERE agent_id IN ({_STATIC})")
    op.execute(
        f"UPDATE saved_queries SET default_agent_id = NULL WHERE default_agent_id IN ({_STATIC})"
    )
    op.execute(
        "UPDATE table_metadata SET last_write_agent_id = NULL "
        f"WHERE last_write_agent_id IN ({_STATIC})"
    )
    removed = conn.execute(sa.text("DELETE FROM agents WHERE provider IS NULL")).rowcount
    if removed:
        logger.warning("Removed %d static agent(s)", removed)
    op.execute("DELETE FROM credentials WHERE kind = 'agent_bootstrap' AND agent_id IS NULL")
    # Every provisioned row is written with a lifecycle; this only guards a row that
    # somehow lost it, so the constraint below cannot fail the upgrade.
    op.execute("UPDATE agents SET lifecycle = 'failed' WHERE lifecycle IS NULL")

    with op.batch_alter_table("agents") as b:
        b.alter_column("provider", existing_type=sa.String(32), nullable=False)
        b.alter_column("lifecycle", existing_type=sa.String(20), nullable=False)


def downgrade() -> None:
    with op.batch_alter_table("agents") as b:
        b.alter_column("lifecycle", existing_type=sa.String(20), nullable=True)
        b.alter_column("provider", existing_type=sa.String(32), nullable=True)
