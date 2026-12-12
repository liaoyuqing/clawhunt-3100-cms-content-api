"""请求与响应模型；区块 payload 按 block_type 用 Pydantic 各自校验。"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .preview import DEFAULT_TTL_SECONDS, MAX_TTL_SECONDS, MIN_TTL_SECONDS

MAX_BLOCKS = 60
SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SCRIPT_RE = re.compile(r"<\s*script", re.IGNORECASE)
_EVENT_ATTR_RE = re.compile(r"\son[a-z]+\s*=", re.IGNORECASE)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- 区块 payload


class HeroPayload(StrictModel):
    heading: str = Field(min_length=1, max_length=120)
    subheading: str | None = Field(default=None, max_length=240)
    cta_label: str | None = Field(default=None, max_length=40)
    cta_url: str | None = Field(default=None, max_length=500)
    background_media_id: uuid.UUID | None = None


class RichTextPayload(StrictModel):
    html: str = Field(min_length=1, max_length=20000)

    @field_validator("html")
    @classmethod
    def _reject_active_content(cls, value: str) -> str:
        if _SCRIPT_RE.search(value):
            raise ValueError("富文本不允许内联脚本")
        if _EVENT_ATTR_RE.search(value):
            raise ValueError("富文本不允许内联事件属性")
        return value


class ImageGalleryPayload(StrictModel):
    media_ids: list[uuid.UUID] = Field(min_length=1, max_length=12)
    layout: Literal["grid", "carousel"] = "grid"
    caption: str | None = Field(default=None, max_length=200)


class CtaPayload(StrictModel):
    label: str = Field(min_length=1, max_length=40)
    url: str = Field(min_length=1, max_length=500)
    style: Literal["primary", "secondary"] = "primary"

    @field_validator("url")
    @classmethod
    def _relative_or_https(cls, value: str) -> str:
        if not (value.startswith("/") or value.startswith("https://")):
            raise ValueError("跳转地址必须是站内相对路径或 https 地址")
        return value


class FaqItem(StrictModel):
    question: str = Field(min_length=1, max_length=200)
    answer: str = Field(min_length=1, max_length=2000)


class FaqPayload(StrictModel):
    items: list[FaqItem] = Field(min_length=1, max_length=20)


class VideoPayload(StrictModel):
    media_id: uuid.UUID
    poster_media_id: uuid.UUID | None = None
    autoplay: bool = False
    caption: str | None = Field(default=None, max_length=200)


# --------------------------------------------------------------------------- 区块


class HeroBlock(StrictModel):
    block_type: Literal["hero"] = "hero"
    payload: HeroPayload


class RichTextBlock(StrictModel):
    block_type: Literal["rich_text"] = "rich_text"
    payload: RichTextPayload


class ImageGalleryBlock(StrictModel):
    block_type: Literal["image_gallery"] = "image_gallery"
    payload: ImageGalleryPayload


class CtaBlock(StrictModel):
    block_type: Literal["cta"] = "cta"
    payload: CtaPayload


class FaqBlock(StrictModel):
    block_type: Literal["faq"] = "faq"
    payload: FaqPayload


class VideoBlock(StrictModel):
    block_type: Literal["video"] = "video"
    payload: VideoPayload


BlockUnion = Union[HeroBlock, RichTextBlock, ImageGalleryBlock, CtaBlock, FaqBlock, VideoBlock]
BlockIn = Annotated[BlockUnion, Field(discriminator="block_type")]

MEDIA_REF_FIELDS: dict[str, tuple[str, ...]] = {
    "hero": ("background_media_id",),
    "image_gallery": ("media_ids",),
    "video": ("media_id", "poster_media_id"),
}


def media_refs_from_payload(block_type: str, payload: dict[str, Any]) -> list[str]:
    refs: list[str] = []
    for key in MEDIA_REF_FIELDS.get(block_type, ()):
        value = payload.get(key)
        if isinstance(value, list):
            refs.extend(str(item) for item in value if item)
        elif value is not None:
            refs.append(str(value))
    return refs


def media_refs_of_block(block: BlockUnion) -> list[str]:
    return media_refs_from_payload(block.block_type, block.payload.model_dump(mode="json"))


# --------------------------------------------------------------------------- 页面


def _normalise_slug(value: str) -> str:
    slug = value.strip()
    if not SLUG_PATTERN.match(slug):
        raise ValueError("slug 只允许小写字母、数字与连字符")
    return slug


class PageCreate(StrictModel):
    site_id: uuid.UUID
    slug: str = Field(min_length=1, max_length=160)
    title: str = Field(min_length=1, max_length=200)
    summary: str | None = Field(default=None, max_length=600)

    @field_validator("slug")
    @classmethod
    def _check_slug(cls, value: str) -> str:
        return _normalise_slug(value)


class PageUpdate(StrictModel):
    version: int = Field(ge=1)
    slug: str | None = Field(default=None, min_length=1, max_length=160)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    summary: str | None = Field(default=None, max_length=600)

    @field_validator("slug")
    @classmethod
    def _check_slug(cls, value: str | None) -> str | None:
        return None if value is None else _normalise_slug(value)

    @model_validator(mode="after")
    def _at_least_one(self) -> "PageUpdate":
        if self.slug is None and self.title is None and self.summary is None:
            raise ValueError("slug/title/summary 至少提供一项")
        return self


class BlocksPut(StrictModel):
    version: int = Field(ge=1)
    blocks: list[BlockIn] = Field(max_length=MAX_BLOCKS)


class TransitionIn(StrictModel):
    version: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=500)


class RollbackIn(StrictModel):
    version: int = Field(ge=1)


class MediaCreate(StrictModel):
    site_id: uuid.UUID
    media_key: str = Field(min_length=1, max_length=120)
    kind: Literal["image", "video", "file"] = "image"
    title: str = Field(min_length=1, max_length=120)


# --------------------------------------------------------------------------- 响应


class BlockOut(BaseModel):
    id: uuid.UUID
    block_type: str
    position: int
    payload: dict[str, Any]


class SnapshotBlockOut(BaseModel):
    block_type: str
    position: int
    payload: dict[str, Any]


class PageSummaryOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    slug: str
    title: str
    summary: str | None
    status: str
    version: int  # 乐观锁号（每次成功写 +1），请求回传它做并发控制
    published_version: int  # 已发布版本号（仅成功发布 +1），连续不跳号
    live_version: int | None
    published_at: datetime | None
    updated_at: datetime | None
    last_rejection_reason: str | None = None
    last_rejected_at: datetime | None = None


class PageOut(PageSummaryOut):
    blocks: list[BlockOut] = Field(default_factory=list)


class RevisionOut(BaseModel):
    version: int
    source: str
    note: str | None
    title: str
    summary: str | None
    blocks: list[SnapshotBlockOut]
    published_at: datetime | None
    created_at: datetime
    is_live: bool


class MediaOut(BaseModel):
    id: uuid.UUID
    site_id: uuid.UUID
    media_key: str
    kind: str
    title: str
    usage_count: int


class PreviewTokenOut(BaseModel):
    page_id: uuid.UUID
    token: str
    issued_at: datetime
    expires_at: datetime
    ttl_seconds: float
    preview_path: str


class PreviewTokenIn(StrictModel):
    ttl_seconds: Any = Field(
        default=DEFAULT_TTL_SECONDS,
        title="预览令牌有效期（秒）",
        description=(
            f"实现为不超过 {MAX_TTL_SECONDS} 秒才放行（AC3：超过 30 分钟的预览令牌被拒绝）：{MAX_TTL_SECONDS} 秒允许，"
            f"超过才拒绝，默认取 {DEFAULT_TTL_SECONDS} 秒；ttl_seconds > {MAX_TTL_SECONDS} 返回 400 PREVIEW_TTL_TOO_LONG"
            f"（业务规则拒绝，附 max_seconds），低于 {MIN_TTL_SECONDS} 秒或不是数字返回 422 PREVIEW_TTL_INVALID"
            f"（请求体字段校验），(0, 1800] 区间内允许小数秒"
        ),
        json_schema_extra={"minimum": MIN_TTL_SECONDS, "maximum": MAX_TTL_SECONDS, "type": "number"},
    )


class RevalidateReport(BaseModel):
    status: Literal["delivered", "failed", "duplicate"]
    response_status: int | None = None
    paths: list[str]
    error: str | None = None


class ApproveOut(BaseModel):
    page: PageOut
    revalidate: RevalidateReport


class LivePageOut(BaseModel):
    site_id: uuid.UUID
    slug: str
    title: str
    summary: str | None
    version: int
    published_at: datetime | None
    blocks: list[SnapshotBlockOut]


class PreviewPageOut(BaseModel):
    """未登录侧可见的预览页视图：不暴露内部乐观锁版本号 version。

    预览内容取自工作区（草稿或线上），版本校验只在服务端用签名 payload 里的 version 做，
    响应体只回 slug 与区块摘要，避免把 site_page 的内部计数器泄露给未登录访问者。
    """

    page_id: uuid.UUID
    site_id: uuid.UUID
    slug: str
    title: str
    summary: str | None
    status: str
    blocks: list[SnapshotBlockOut]
    is_preview: bool = True


class ApiError(BaseModel):
    code: str
    message: str
