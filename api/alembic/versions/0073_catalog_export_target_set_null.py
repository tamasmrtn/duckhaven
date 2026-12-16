"""Keep an export's history when its target catalog is dropped

Revision ID: 0073
Revises: 0072
Create Date: 2026-12-16

``catalog_exports.target_catalog_id`` was a plain foreign key, so the export
that created a catalog blocked its drop: ``DELETE /catalogs/{id}`` answered 500
with a foreign key violation (#619). ``SET NULL`` lets the drop through and
keeps the export row; the column is already nullable, and ``target_name``
records what the export made. No rows change.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0073"
down_revision: str | None = "0072"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FK = "catalog_exports_target_catalog_id_fkey"


def upgrade() -> None:
    with op.batch_alter_table("catalog_exports") as b:
        b.drop_constraint(FK, type_="foreignkey")
        b.create_foreign_key(FK, "catalogs", ["target_catalog_id"], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    with op.batch_alter_table("catalog_exports") as b:
        b.drop_constraint(FK, type_="foreignkey")
        b.create_foreign_key(FK, "catalogs", ["target_catalog_id"], ["id"])
