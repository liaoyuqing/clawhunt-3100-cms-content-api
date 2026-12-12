"""预览端点限流表：preview_access(page_id, minute_bucket, hits)。"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0003_preview_access"
down_revision = "0002_version_split"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "preview_access",
        sa.Column("page_id", sa.UUID(as_uuid=True), sa.ForeignKey("site_page.id", ondelete="CASCADE"), nullable=False),
        sa.Column("minute_bucket", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hits", sa.Integer(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("page_id", "minute_bucket"),
    )


def downgrade() -> None:
    op.drop_table("preview_access")
