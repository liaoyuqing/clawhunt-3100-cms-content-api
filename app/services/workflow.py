"""页面状态机、版本归档与回滚。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import api_error
from ..models import SitePage, SitePageBlock, SitePageRevision
from ..policy import (
    PolicyError,
    check_org,
    check_rollback_target,
    enforce,
    next_published_version,
    next_status,
)
from ..schemas import RollbackIn, TransitionIn, media_refs_from_payload
from ..security import StaffPrincipal
from .pages import get_page, load_blocks, media_counts, sync_media_usage
from .serializers import revision_out


def _enforce(page: SitePage, staff: StaffPrincipal, action: str, expected: int) -> None:
  """跨组织、权限、乐观锁与状态机判定全部交给 app/policy.py，真库与离线共用一套规则。"""
  try:
    check_org(page.org_id, staff.org_id)
    enforce(action, page.status, page.lock_version, expected, staff.permissions)
  except PolicyError as exc:
    raise api_error(exc.status_code, exc.code, exc.message, **exc.extra) from exc


def content_snapshot(page: SitePage, blocks: list[SitePageBlock]) -> dict:
  return {
    "title": page.title,
    "summary": page.summary,
    "blocks": [
      {"block_type": row.block_type, "position": row.position, "payload": row.payload} for row in blocks
    ],
  }


def _write_revision(
    session: Session,
    page: SitePage,
    blocks: list[SitePageBlock],
    version: int,
    staff: StaffPrincipal,
    now: datetime,
) -> dict:
    """把某个已发布版本的内容写进 site_page_revision，供 revisions 与 rollback 使用。"""
    snapshot = content_snapshot(page, blocks)
    session.add(
        SitePageRevision(
            org_id=page.org_id,
            site_id=page.site_id,
            page_id=page.id,
            version=version,
            title=snapshot["title"],
            summary=snapshot["summary"],
            blocks=snapshot["blocks"],
            source="publish",
            status="published",
            note=f"版本 {version} 审核通过并发布",
            published_at=now,
            created_at=now,
            created_by=staff.id,
            updated_at=now,
        )
    )
    session.flush()
    return snapshot


def submit(session: Session, staff: StaffPrincipal, page_id: uuid.UUID, body: TransitionIn, now: datetime) -> SitePage:
    page = get_page(session, staff, page_id, for_update=True)
    _enforce(page, staff, "submit", body.version)
    page.status = next_status("submit")
    page.lock_version += 1
    page.updated_at = now
    session.flush()
    return page


def approve(session: Session, staff: StaffPrincipal, page_id: uuid.UUID, body: TransitionIn, now: datetime) -> SitePage:
  page = get_page(session, staff, page_id, for_update=True)
  _enforce(page, staff, "approve", body.version)
  blocks = load_blocks(session, page.id)
  new_version = next_published_version(page.published_version)
  _write_revision(session, page, blocks, new_version, staff, now)
  page.live_version = new_version
  page.published_version = new_version
  page.published_at = now
  page.status = "published"
  page.lock_version += 1
  page.updated_at = now
  page.last_rejection_reason = None
  session.flush()
  return page


def reject(session: Session, staff: StaffPrincipal, page_id: uuid.UUID, body: TransitionIn, now: datetime) -> SitePage:
    reason = (body.reason or "").strip()
    page = get_page(session, staff, page_id, for_update=True)
    _enforce(page, staff, "reject", body.version)
    if not reason:
        raise api_error(422, "REJECT_REASON_REQUIRED", "驳回必须填写理由", field="reason")
    page.status = next_status("reject")
    page.last_rejection_reason = reason
    page.last_rejected_at = now
    page.lock_version += 1
    page.updated_at = now
    session.flush()
    return page


def archive(session: Session, staff: StaffPrincipal, page_id: uuid.UUID, body: TransitionIn, now: datetime) -> SitePage:
    page = get_page(session, staff, page_id, for_update=True)
    _enforce(page, staff, "archive", body.version)
    page.status = next_status("archive")
    page.live_version = None
    page.lock_version += 1
    page.updated_at = now
    session.flush()
    return page


def _resolve_snapshot(session: Session, page: SitePage, target_version: int) -> dict:
    """只按 site_page_revision 取快照：该表只存已发布版本，未发布的草稿从不进入。

    version 是「已发布版本号」，只在成功发布时 +1，连续不跳号；并发控制另有 page.lock_version。
    因此 request 里的 target_version 必须命中一条已发布记录，否则一律 404，绝不回退到草稿。
    """
    rows = published_versions(session, page)
    try:
        check_rollback_target(target_version, [item.version for item in rows])
    except PolicyError as exc:
        raise api_error(exc.status_code, exc.code, exc.message, **exc.extra) from exc
    row = next(item for item in rows if item.version == target_version)
    return {"title": row.title, "summary": row.summary, "blocks": row.blocks}


def published_versions(session: Session, page: SitePage) -> list[SitePageRevision]:
    """已发布版本列表（site_page_revision 按 version 倒序），供 /revisions 与 404 回显使用。"""
    return list(
        session.execute(
            select(SitePageRevision)
            .where(SitePageRevision.page_id == page.id)
            .order_by(SitePageRevision.version.desc())
        ).scalars()
    )


def rollback(
    session: Session,
    staff: StaffPrincipal,
    page_id: uuid.UUID,
    target_version: int,
    body: RollbackIn,
    now: datetime,
) -> SitePage:
    page = get_page(session, staff, page_id, for_update=True)
    _enforce(page, staff, "rollback", body.version)
    snapshot = _resolve_snapshot(session, page, target_version)
    current = load_blocks(session, page.id)
    before = media_counts(current)
    for row in current:
        row.deleted_at = now
        row.updated_at = now
    session.flush()
    after: dict[str, int] = {}
    for item in snapshot.get("blocks", []):
        refs = media_refs_from_payload(item["block_type"], item["payload"])
        for ref in refs:
            after[ref] = after.get(ref, 0) + 1
        session.add(
            SitePageBlock(
                org_id=page.org_id,
                site_id=page.site_id,
                page_id=page.id,
                block_type=item["block_type"],
                position=item["position"],
                payload=item["payload"],
                media_refs=refs,
                created_at=now,
                created_by=staff.id,
                updated_at=now,
            )
        )
    sync_media_usage(session, before, after, now)
    page.title = snapshot.get("title") or page.title
    page.summary = snapshot.get("summary")
    page.status = next_status("rollback")
    page.lock_version += 1
    page.updated_at = now
    page.last_rejection_reason = None
    session.flush()
    return page


def list_revisions(session: Session, staff: StaffPrincipal, page_id: uuid.UUID):
    page = get_page(session, staff, page_id)
    rows = published_versions(session, page)
    # /revisions 只列已发布版本：site_page_revision 每发布一次追加一行，草稿不落这张表；
    # 线上是否等于某行由 page.live_version 判断，不影响 source（仍为 publish）。
    return [revision_out(row, is_live=False) for row in rows]


def published_content(session: Session, page: SitePage) -> dict:
    """预览只读已发布快照：按 published_version + status=published 取 revision，

    草稿工作区的 site_page_block 完全不参与查询，因此未发布改动不会出现在预览。
    """
    if page.published_version <= 0:
        raise api_error(404, "PAGE_NOT_PUBLISHED", "该页面尚未发布")
    row = session.execute(
        select(SitePageRevision).where(
            SitePageRevision.page_id == page.id,
            SitePageRevision.version == page.published_version,
            SitePageRevision.status == "published",
        )
    ).scalar_one_or_none()
    if row is None:
        raise api_error(404, "PAGE_NOT_PUBLISHED", "该页面尚未发布")
    return {"title": row.title, "summary": row.summary, "blocks": row.blocks}


def live_content(session: Session, page: SitePage) -> dict:
    """线上内容 = site_page_revision 里 live_version 指向的那一行。

    site_page 只存指针（live_version），不存第二份副本：唯一事实来源是 revision 行，
    因此改工作区区块、回滚生成草稿都不会影响线上内容。
    """
    if page.live_version is None:
        raise api_error(404, "PAGE_NOT_PUBLISHED", "该页面尚未发布")
    row = session.execute(
        select(SitePageRevision).where(
            SitePageRevision.page_id == page.id,
            SitePageRevision.version == page.live_version,
        )
    ).scalar_one_or_none()
    if row is None:
        raise api_error(404, "PAGE_NOT_PUBLISHED", "该页面尚未发布")
    return {
        "title": row.title,
        "summary": row.summary,
        "blocks": row.blocks,
        "version": row.version,
    }