"""Store each workspace's own Polaris login

Revision ID: 0075
Revises: 0074
Create Date: 2026-12-24

Agents used to sign in to Polaris with the API's login, which reaches every
catalog. Each workspace now has a principal of its own (``services/polaris_access``),
and its login is a ``credentials`` row that names the workspace. No rows are created
here: a workspace's principal is made on its first dispatch.

The downgrade deletes those rows. The principals stay in Polaris, unused, and are
replaced if the migration is applied again.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0075"
down_revision: str | None = "0074"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("credentials") as batch:
        batch.add_column(sa.Column("workspace_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            "fk_credentials_workspace_id",
            "workspaces",
            ["workspace_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch.create_unique_constraint("uq_credentials_workspace_id", ["workspace_id"])


def downgrade() -> None:
    op.execute("DELETE FROM credentials WHERE kind = 'polaris_principal'")
    with op.batch_alter_table("credentials") as batch:
        batch.drop_constraint("uq_credentials_workspace_id", type_="unique")
        batch.drop_constraint("fk_credentials_workspace_id", type_="foreignkey")
        batch.drop_column("workspace_id")
