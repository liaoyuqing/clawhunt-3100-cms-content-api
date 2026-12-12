"""内容管理的数据模型。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

PAGE_STATUSES = ("draft", "in_review", "published", "archived")


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class BusinessMixin:
    """统一技术约定要求每张业务表都带的公共列。"""

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)


class SitePage(BusinessMixin, Base):
  __tablename__ = "site_page"
  __table_args__ = (
      CheckConstraint("status IN ('draft','in_review','published','archived')", name="status_valid"),
      Index("ux_site_page_slug", "site_id", "slug", unique=True, postgresql_where=text("deleted_at IS NULL")),
  )

  lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)  # 乐观锁号：每次成功写 +1，仅用于并发控制
  published_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 已发布版本号：每次成功发布 +1，连续不跳号
  slug: Mapped[str] = mapped_column(String(160), nullable=False)
  title: Mapped[str] = mapped_column(String(200), nullable=False)
  summary: Mapped[str | None] = mapped_column(Text)
  status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
  live_version: Mapped[int | None] = mapped_column(Integer)  # 线上指向哪一条 revision（唯一事实来源）
  published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
  last_rejection_reason: Mapped[str | None] = mapped_column(Text)
  last_rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SitePageBlock(BusinessMixin, Base):
  __tablename__ = "site_page_block"
  __table_args__ = (
      CheckConstraint("position >= 0", name="position_non_negative"),
      Index(
          "ux_site_page_block_order",
          "page_id",
          "position",
          unique=True,
          postgresql_where=text("deleted_at IS NULL"),
      ),
  )

  page_id: Mapped[uuid.UUID] = mapped_column(
      PGUUID(as_uuid=True), ForeignKey("site_page.id", ondelete="CASCADE"), nullable=False, index=True
  )
  block_type: Mapped[str] = mapped_column(String(32), nullable=False)
  position: Mapped[int] = mapped_column(Integer, nullable=False)
  payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
  media_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)


class SitePageRevision(BusinessMixin, Base):
  __tablename__ = "site_page_revision"
  __table_args__ = (UniqueConstraint("page_id", "version", name="page_version"),)  # 只收已发布快照

  page_id: Mapped[uuid.UUID] = mapped_column(
      PGUUID(as_uuid=True), ForeignKey("site_page.id", ondelete="CASCADE"), nullable=False, index=True
  )
  version: Mapped[int] = mapped_column(Integer, nullable=False)  # 已发布版本号：1..n 连续，只由成功发布推进
  title: Mapped[str] = mapped_column(String(200), nullable=False)
  summary: Mapped[str | None] = mapped_column(Text)
  blocks: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
  source: Mapped[str] = mapped_column(String(16), nullable=False, default="publish")
  status: Mapped[str] = mapped_column(String(16), nullable=False, default="published")
  note: Mapped[str | None] = mapped_column(String(200))
  published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SiteMedia(BusinessMixin, Base):
    __tablename__ = "site_media"
    __table_args__ = (CheckConstraint("usage_count >= 0", name="usage_non_negative"),)

    media_key: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="image")
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    usage_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class PreviewAccess(Base):
    """预览端点分钟级限流：以 page_id + minute_bucket 为键，hits 原子累加。"""

    __tablename__ = "preview_access"

    page_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("site_page.id", ondelete="CASCADE"), primary_key=True
    )
    minute_bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    hits: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class SiteRevalidateDelivery(BusinessMixin, Base):
    __tablename__ = "site_revalidate_delivery"

    page_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("site_page.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    paths: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    response_status: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 幂等键 = sha256(path|version|ts)：唯一约束下重复投递只会命中已有行，不再触发下游 webhook。
    idempotency_key: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
