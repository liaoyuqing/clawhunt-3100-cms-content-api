"""页面状态机、版本归档与回滚。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import api_error
from ..models import SitePage, SitePageBlock, SitePageRevision
from ..schemas import RollbackIn, TransitionIn, media_refs_from_payload
from ..security import StaffPrincipal
from .pages import (
    get_page,
    guard_version,
    load_blocks,
    media_counts,
    sync_media_usage,
)
from .serializers import revision_out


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
    guard_version(page, body.version)
    if page.status != "draft":
        raise api_error(
            409,
            "INVALID_STATE",
            f"submit 只允许 draft 状态，当前为 {page.status}",
            current_status=page.status,
        )
    page.status = "in_review"
    page.version += 1
    page.updated_at = now
    session.flush()
    return page


def approve(session: Session, staff: StaffPrincipal, page_id: uuid.UUID, body: TransitionIn, now: datetime) -> SitePage:
    page = get_page(session, staff, page_id, for_update=True)
    guard_version(page, body.version)
    if page.status != "in_review":
        raise api_error(
            409,
            "INVALID_STATE",
            f"approve 只允许 in_review 状态，当前为 {page.status}",
            current_status=page.status,
        )
    blocks = load_blocks(session, page.id)
    new_version = page.version + 1
    snapshot = _write_revision(session, page, blocks, new_version, staff, now)
    page.live_version = new_version
    page.live_snapshot = snapshot
    page.published_at = now
    page.status = "published"
    page.version = new_version
    page.updated_at = now
    page.last_rejection_reason = None
    session.flush()
    return page


def reject(session: Session, staff: StaffPrincipal, page_id: uuid.UUID, body: TransitionIn, now: datetime) -> SitePage:
    reason = (body.reason or "").strip()
    page = get_page(session, staff, page_id, for_update=True)
    guard_version(page, body.version)
    if page.status != "in_review":
        raise api_error(
            409,
            "INVALID_STATE",
            f"reject 只允许 in_review 状态，当前为 {page.status}",
            current_status=page.status,
        )
    if not reason:
        raise api_error(422, "REJECT_REASON_REQUIRED", "驳回必须填写理由", field="reason")
    page.status = "draft"
    page.last_rejection_reason = reason
    page.last_rejected_at = now
    page.version += 1
    page.updated_at = now
    session.flush()
    return page


def archive(session: Session, staff: StaffPrincipal, page_id: uuid.UUID, body: TransitionIn, now: datetime) -> SitePage:
    page = get_page(session, staff, page_id, for_update=True)
    guard_version(page, body.version)
    if page.status == "in_review":
        raise api_error(
            409,
            "INVALID_STATE",
            "审核中的页面不能直接归档，请先驳回或通过审核",
            current_status=page.status,
        )
    if page.status == "archived":
        raise api_error(409, "INVALID_STATE", "页面已归档", current_status=page.status)
    page.status = "archived"
    page.live_version = None
    page.live_snapshot = None
    page.version += 1
    page.updated_at = now
    session.flush()
    return page


def _resolve_snapshot(session: Session, page: SitePage, target_version: int) -> tuple[str, dict]:
    row = session.execute(
        select(SitePageRevision).where(
            SitePageRevision.page_id == page.id,
            SitePageRevision.version == target_version,
        )
    ).scalar_one_or_none()
    if row is not None:
        return "revision", {"title": row.title, "summary": row.summary, "blocks": row.blocks}
    if page.live_version == target_version and page.live_snapshot:
        return "live", page.live_snapshot
    raise api_error(404, "REVISION_NOT_FOUND", f"页面不存在版本 {target_version} 的快照", version=target_version)


def rollback(
    session: Session,
    staff: StaffPrincipal,
    page_id: uuid.UUID,
    target_version: int,
    body: RollbackIn,
    now: datetime,
) -> SitePage:
    page = get_page(session, staff, page_id, for_update=True)
    guard_version(page, body.version)
    if page.status == "archived":
        raise api_error(409, "INVALID_STATE", "已归档的页面不能回滚", current_status=page.status)
    source, snapshot = _resolve_snapshot(session, page, target_version)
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
    page.status = "draft"
    page.version += 1
    page.updated_at = now
    page.last_rejection_reason = None
    session.flush()
    return page


def list_revisions(session: Session, staff: StaffPrincipal, page_id: uuid.UUID):
    page = get_page(session, staff, page_id)
    rows = list(
        session.execute(
            select(SitePageRevision)
            .where(SitePageRevision.page_id == page.id)
            .order_by(SitePageRevision.version.desc())
        ).scalars()
    )
    result = [revision_out(row, is_live=False) for row in rows]
    if page.live_version is not None and not any(row.version == page.live_version for row in rows):
        result.append(
            revision_out(
                _LiveView(page, page.live_snapshot or {}),
                is_live=True,
            )
        )
    return sorted(result, key=lambda item: item.version, reverse=True)


class _LiveView:
    """把 site_page 上的线上快照包装成 revision 行，便于统一序列化。"""

    def __init__(self, page: SitePage, snapshot: dict) -> None:
        self.version = page.live_version or 0
        self.source = "publish"
        self.note = "当前线上版本"
        self.title = snapshot.get("title") or page.title
        self.summary = snapshot.get("summary")
        self.blocks = snapshot.get("blocks", [])
        self.published_at = page.published_at
        self.created_at = page.published_at or page.created_at


def live_content(page: SitePage) -> dict:
    if page.live_version is None or not page.live_snapshot:
        raise api_error(404, "PAGE_NOT_PUBLISHED", "该页面尚未发布")
    snapshot = page.live_snapshot
    return {
        "title": snapshot.get("title"),
        "summary": snapshot.get("summary"),
        "blocks": snapshot.get("blocks", []),
        "version": page.live_version,
    }
