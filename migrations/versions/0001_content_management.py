"""官网内容管理：页面、区块、版本、媒体、重新生成投递。"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_content_management"
down_revision = None
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB


def _base_columns() -> list[sa.Column]:
    return [
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", UUID, nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "site_page",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("slug", sa.String(160), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("status", sa.String(16), server_default="draft", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("live_version", sa.Integer(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_rejection_reason", sa.Text(), nullable=True),
        sa.Column("last_rejected_at", sa.DateTime(timezone=True), nullable=True),
        *_base_columns(),
        sa.CheckConstraint("status IN ('draft','in_review','published','archived')", name="ck_site_page_status_valid"),
    )
    op.create_index("ix_site_page_org_id", "site_page", ["org_id"])
    op.create_index("ix_site_page_site_id", "site_page", ["site_id"])
    op.create_index("ix_site_page_deleted_at", "site_page", ["deleted_at"])
    op.create_index(
        "ux_site_page_slug",
        "site_page",
        ["site_id", "slug"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "site_page_block",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("page_id", UUID, sa.ForeignKey("site_page.id", ondelete="CASCADE"), nullable=False),
        sa.Column("block_type", sa.String(32), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("media_refs", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        *_base_columns(),
        sa.CheckConstraint("position >= 0", name="ck_site_page_block_position"),
    )
    op.create_index("ix_site_page_block_page_id", "site_page_block", ["page_id"])
    op.create_index("ix_site_page_block_org_id", "site_page_block", ["org_id"])
    op.create_index("ix_site_page_block_site_id", "site_page_block", ["site_id"])
    op.create_index("ix_site_page_block_deleted_at", "site_page_block", ["deleted_at"])
    op.create_index(
        "ux_site_page_block_order",
        "site_page_block",
        ["page_id", "position"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "site_page_revision",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("page_id", UUID, sa.ForeignKey("site_page.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("blocks", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("source", sa.String(16), server_default="publish", nullable=False),
        sa.Column("note", sa.String(200), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        *_base_columns(),
        sa.UniqueConstraint("page_id", "version", name="uq_site_page_revision_page_version"),
    )
    op.create_index("ix_site_page_revision_page_id", "site_page_revision", ["page_id"])
    op.create_index("ix_site_page_revision_org_id", "site_page_revision", ["org_id"])
    op.create_index("ix_site_page_revision_site_id", "site_page_revision", ["site_id"])
    op.create_index("ix_site_page_revision_deleted_at", "site_page_revision", ["deleted_at"])

    op.create_table(
        "site_media",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("media_key", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(16), server_default="image", nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("usage_count", sa.Integer(), server_default="0", nullable=False),
        *_base_columns(),
        sa.CheckConstraint("usage_count >= 0", name="ck_site_media_usage_non_negative"),
    )
    op.create_index("ix_site_media_org_id", "site_media", ["org_id"])
    op.create_index("ix_site_media_site_id", "site_media", ["site_id"])
    op.create_index("ix_site_media_deleted_at", "site_media", ["deleted_at"])

    op.create_table(
        "site_revalidate_delivery",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("page_id", UUID, sa.ForeignKey("site_page.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("paths", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attempt", sa.Integer(), server_default="1", nullable=False),
        *_base_columns(),
    )
    op.create_index("ix_site_revalidate_delivery_page_id", "site_revalidate_delivery", ["page_id"])
    op.create_index("ix_site_revalidate_delivery_org_id", "site_revalidate_delivery", ["org_id"])
    op.create_index("ix_site_revalidate_delivery_site_id", "site_revalidate_delivery", ["site_id"])
    op.create_index("ix_site_revalidate_delivery_deleted_at", "site_revalidate_delivery", ["deleted_at"])


def downgrade() -> None:
    op.drop_table("site_revalidate_delivery")
    op.drop_table("site_media")
    op.drop_table("site_page_revision")
    op.drop_table("site_page_block")
    op.drop_table("site_page")