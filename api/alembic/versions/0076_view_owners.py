"""Record who made each view

Revision ID: 0076
Revises: 0075
Create Date: 2026-12-26

No catalog records who made a view, so DuckHaven does, from the ``CREATE VIEW``
statements it runs. Views made before this, or by another engine, have no owner.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0076"
down_revision: str | None = "0075"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "view_owners",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "catalog_id",
            sa.Uuid(),
            sa.ForeignKey("catalogs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("schema_name", sa.String(255), nullable=False),
        sa.Column("view_name", sa.String(255), nullable=False),
        sa.Column(
            "owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("catalog_id", "schema_name", "view_name", name="uq_view_owners_ident"),
    )


def downgrade() -> None:
    op.drop_table("view_owners")
