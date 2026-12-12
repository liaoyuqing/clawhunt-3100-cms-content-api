"""页面、区块与媒体的写路径。"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..errors import api_error
from ..models import SiteMedia, SitePage, SitePageBlock
from ..policy import CONFLICT_STATE, PolicyError, check_transition, check_version
from ..schemas import BlocksPut, MediaCreate, PageCreate, PageUpdate, media_refs_from_payload, media_refs_of_block
from ..security import StaffPrincipal


def get_page(session: Session, staff: StaffPrincipal, page_id: uuid.UUID, *, for_update: bool = False) -> SitePage:
    stmt = select(SitePage).where(
        SitePage.id == page_id,
        SitePage.org_id == staff.org_id,
        SitePage.deleted_at.is_(None),
    )
    if for_update:
        stmt = stmt.with_for_update()
    page = session.execute(stmt).scalar_one_or_none()
    if page is None:
        raise api_error(404, "PAGE_NOT_FOUND", "页面不存在")
    return page


def guard_version(page: SitePage, expected: int) -> None:
    """AC4 乐观锁：判定本身在 app/policy.py::check_version（离线可测），这里只转成 HTTP 错误。"""
    try:
        check_version(page.lock_version, expected)
    except PolicyError as exc:
        raise api_error(exc.status_code, exc.code, exc.message, **exc.extra) from exc


def guard_draft(page: SitePage, action: str) -> None:
    """改内容只在草稿态：状态机同一套规则（policy.check_transition），提示语换成具体动作名，conflict_type 与其它 409 一致。"""
    try:
        check_transition("submit", page.status)
    except PolicyError as exc:
        raise api_error(409, exc.code, f"{action} 只允许 draft 状态，当前为 {page.status}",
                        conflict_type=CONFLICT_STATE, current_status=page.status) from exc


def load_blocks(session: Session, page_id: uuid.UUID) -> list[SitePageBlock]:
    stmt = (
        select(SitePageBlock)
        .where(SitePageBlock.page_id == page_id, SitePageBlock.deleted_at.is_(None))
        .order_by(SitePageBlock.position)
    )
    return list(session.execute(stmt).scalars())


def media_counts(blocks: Iterable[SitePageBlock]) -> Counter[str]:
    counter: Counter[str] = Counter()
    for block in blocks:
        counter.update(block.media_refs or [])
    return counter


def sync_media_usage(session: Session, before: Counter[str], after: Counter[str], now: datetime) -> None:
    """按引用计数增减 usage_count，且不会降到 0 以下。"""
    for media_id in set(before) | set(after):
        delta = after.get(media_id, 0) - before.get(media_id, 0)
        if delta == 0:
            continue
        session.execute(
            update(SiteMedia)
            .where(SiteMedia.id == uuid.UUID(media_id))
            .values(usage_count=func.greatest(SiteMedia.usage_count + delta, 0), updated_at=now)
        )


def ensure_media_exists(session: Session, staff: StaffPrincipal, site_id: uuid.UUID, refs: set[str]) -> None:
    if not refs:
        return
    stmt = select(SiteMedia.id).where(
        SiteMedia.id.in_([uuid.UUID(item) for item in refs]),
        SiteMedia.site_id == site_id,
        SiteMedia.org_id == staff.org_id,
        SiteMedia.deleted_at.is_(None),
    )
    found = {str(item) for item in session.execute(stmt).scalars()}
    missing = sorted(refs - found)
    if missing:
        raise api_error(422, "MEDIA_NOT_FOUND", "引用的媒体不存在或不属于该站点", media_ids=missing)


def create_page(session: Session, staff: StaffPrincipal, body: PageCreate, now: datetime) -> SitePage:
    taken = session.execute(
        select(SitePage.id).where(
            SitePage.site_id == body.site_id,
            SitePage.slug == body.slug,
            SitePage.deleted_at.is_(None),
        )
    ).first()
    if taken:
        raise api_error(409, "SLUG_TAKEN", "同一站点下该 slug 已被占用", slug=body.slug)
    page = SitePage(
        org_id=staff.org_id,
        site_id=body.site_id,
        slug=body.slug,
        title=body.title,
        summary=body.summary,
        status="draft",
        lock_version=1,
        published_version=0,
        created_at=now,
        created_by=staff.id,
        updated_at=now,
    )
    session.add(page)
    session.flush()
    return page


def list_pages(
    session: Session,
    staff: StaffPrincipal,
    *,
    status: str | None = None,
    q: str | None = None,
    site_id: uuid.UUID | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[SitePage]:
    stmt = select(SitePage).where(SitePage.org_id == staff.org_id, SitePage.deleted_at.is_(None))
    if status is not None:
        stmt = stmt.where(SitePage.status == status)
    if site_id is not None:
        stmt = stmt.where(SitePage.site_id == site_id)
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(func.lower(SitePage.title).like(func.lower(pattern)) | func.lower(SitePage.slug).like(func.lower(pattern)))
    stmt = stmt.order_by(SitePage.updated_at.desc(), SitePage.created_at.desc()).limit(limit).offset(offset)
    return list(session.execute(stmt).scalars())


def update_page(session: Session, staff: StaffPrincipal, page_id: uuid.UUID, body: PageUpdate, now: datetime) -> SitePage:
  page = get_page(session, staff, page_id, for_update=True)
  guard_draft(page, "内容编辑")
  guard_version(page, body.version)
  if body.slug is not None and body.slug != page.slug:
    taken = session.execute(
        select(SitePage.id).where(
            SitePage.site_id == page.site_id,
            SitePage.slug == body.slug,
            SitePage.id != page.id,
            SitePage.deleted_at.is_(None),
        )
    ).first()
    if taken:
        raise api_error(409, "SLUG_TAKEN", "同一站点下该 slug 已被占用", slug=body.slug)
    page.slug = body.slug
  if body.title is not None:
    page.title = body.title
  if body.summary is not None:
    page.summary = body.summary
  page.lock_version += 1
  page.updated_at = now
  session.flush()
  return page


def replace_blocks(session: Session, staff: StaffPrincipal, page_id: uuid.UUID, body: BlocksPut, now: datetime) -> SitePage:
    page = get_page(session, staff, page_id, for_update=True)
    guard_draft(page, "区块保存")
    guard_version(page, body.version)
    current = load_blocks(session, page.id)
    before = media_counts(current)
    after: Counter[str] = Counter()
    for block in body.blocks:
        after.update(media_refs_of_block(block))
    ensure_media_exists(session, staff, page.site_id, set(after))
    for row in current:
        row.deleted_at = now
        row.updated_at = now
    session.flush()
    for index, block in enumerate(body.blocks):
        payload = block.payload.model_dump(mode="json")
        session.add(
            SitePageBlock(
                org_id=page.org_id,
                site_id=page.site_id,
                page_id=page.id,
                block_type=block.block_type,
                position=index,
                payload=payload,
                media_refs=media_refs_from_payload(block.block_type, payload),
                created_at=now,
                created_by=staff.id,
                updated_at=now,
            )
        )
    sync_media_usage(session, before, after, now)
    page.lock_version += 1
    page.updated_at = now
    session.flush()
    return page


def create_media(session: Session, staff: StaffPrincipal, body: MediaCreate, now: datetime) -> SiteMedia:
    media = SiteMedia(
        org_id=staff.org_id,
        site_id=body.site_id,
        media_key=body.media_key,
        kind=body.kind,
        title=body.title,
        usage_count=0,
        created_at=now,
        created_by=staff.id,
        updated_at=now,
    )
    session.add(media)
    session.flush()
    return media


def list_media(session: Session, staff: StaffPrincipal, site_id: uuid.UUID | None = None) -> list[SiteMedia]:
    stmt = select(SiteMedia).where(SiteMedia.org_id == staff.org_id, SiteMedia.deleted_at.is_(None))
    if site_id is not None:
        stmt = stmt.where(SiteMedia.site_id == site_id)
    return list(session.execute(stmt.order_by(SiteMedia.created_at.desc())).scalars())
