"""revalidate 投递幂等键：site_revalidate_delivery.idempotency_key 唯一。"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0004_revalidate_idempotency"
down_revision = "0003_preview_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("site_revalidate_delivery", sa.Column("idempotency_key", sa.String(64), nullable=True))
    op.create_unique_constraint(
        "uq_site_revalidate_delivery_idempotency_key",
        "site_revalidate_delivery",
        ["idempotency_key"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_site_revalidate_delivery_idempotency_key", "site_revalidate_delivery", type_="unique")
    op.drop_column("site_revalidate_delivery", "idempotency_key")
