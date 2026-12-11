"""预览令牌一次性 nonce：主键 nonce + 过期时间，原子 INSERT 防重放。"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0003_preview_nonce"
down_revision = "0002_version_split"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "preview_nonce",
        sa.Column("nonce", sa.String(64), primary_key=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_preview_nonce_expires_at", "preview_nonce", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_preview_nonce_expires_at", table_name="preview_nonce")
    op.drop_table("preview_nonce")
