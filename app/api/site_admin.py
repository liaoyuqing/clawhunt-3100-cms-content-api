"""后台接口：/api/site-admin（员工登录 + 内容管理权限）。"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from ..errors import api_error
from ..preview import MAX_TTL_SECONDS, MIN_TTL_SECONDS, sign_preview_token
from ..schemas import (
    ApproveOut,
    BlocksPut,
    MediaCreate,
    MediaOut,
    PageCreate,
    PageOut,
    PageSummaryOut,
    PageUpdate,
    PreviewTokenIn,
    PreviewTokenOut,
    RevalidateReport,
    RevisionOut,
    RollbackIn,
    TransitionIn,
)
from ..security import StaffPrincipal, require
from ..services import pages as page_service
from ..services import serializers, workflow
from ..services.deliveries import deliver
from .deps import get_clock, get_session

router = APIRouter(prefix="/api/site-admin", tags=["site-admin"])


def _preview_ttl(raw: object) -> int:
    """预览令牌有效期只接受 1..1800 的整数秒，其它一律 422。"""
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "PREVIEW_TTL_INVALID",
            f"预览令牌有效期必须是 {MIN_TTL_SECONDS} 到 {MAX_TTL_SECONDS} 之间的整数秒",
            requested_ttl_seconds=raw,
            min_ttl_seconds=MIN_TTL_SECONDS,
            max_ttl_seconds=MAX_TTL_SECONDS,
        )
    if raw < MIN_TTL_SECONDS:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "PREVIEW_TTL_INVALID",
            f"预览令牌有效期不得少于 {MIN_TTL_SECONDS} 秒",
            requested_ttl_seconds=raw,
            min_ttl_seconds=MIN_TTL_SECONDS,
            max_ttl_seconds=MAX_TTL_SECONDS,
        )
    if raw > MAX_TTL_SECONDS:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "PREVIEW_TTL_TOO_LONG",
            f"预览令牌有效期不得超过 {MAX_TTL_SECONDS} 秒（30 分钟整），超过 30 分钟一律拒绝",
            requested_ttl_seconds=raw,
            min_ttl_seconds=MIN_TTL_SECONDS,
            max_ttl_seconds=MAX_TTL_SECONDS,
        )
    return raw


@router.get("/pages", response_model=list[PageSummaryOut])
def list_pages(
    status_filter: str | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None, max_length=80),
    site_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.read")),
) -> list[PageSummaryOut]:
    rows = page_service.list_pages(
        session, staff, status=status_filter, q=q, site_id=site_id, limit=limit, offset=offset
    )
    return [serializers.page_summary(row) for row in rows]


@router.post("/pages", response_model=PageOut, status_code=status.HTTP_201_CREATED)
def create_page(
    body: PageCreate,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.edit")),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> PageOut:
    page = page_service.create_page(session, staff, body, clock())
    session.commit()
    return serializers.page_detail(page, [])


@router.get("/pages/{page_id}", response_model=PageOut)
def get_page(
    page_id: uuid.UUID,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.read")),
) -> PageOut:
    page = page_service.get_page(session, staff, page_id)
    return serializers.page_detail(page, page_service.load_blocks(session, page.id))


@router.put("/pages/{page_id}", response_model=PageOut)
def update_page(
    page_id: uuid.UUID,
    body: PageUpdate,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.edit")),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> PageOut:
    page = page_service.update_page(session, staff, page_id, body, clock())
    session.commit()
    return serializers.page_detail(page, page_service.load_blocks(session, page.id))


@router.put("/pages/{page_id}/blocks", response_model=PageOut)
def replace_blocks(
    page_id: uuid.UUID,
    body: BlocksPut,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.edit")),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> PageOut:
    page = page_service.replace_blocks(session, staff, page_id, body, clock())
    session.commit()
    return serializers.page_detail(page, page_service.load_blocks(session, page.id))


@router.get("/pages/{page_id}/revisions", response_model=list[RevisionOut])
def list_revisions(
    page_id: uuid.UUID,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.read")),
) -> list[RevisionOut]:
    return workflow.list_revisions(session, staff, page_id)


@router.post("/pages/{page_id}/submit", response_model=PageOut)
def submit_page(
    page_id: uuid.UUID,
    body: TransitionIn,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.submit")),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> PageOut:
    page = workflow.submit(session, staff, page_id, body, clock())
    session.commit()
    return serializers.page_detail(page, page_service.load_blocks(session, page.id))


@router.post("/pages/{page_id}/approve", response_model=ApproveOut)
def approve_page(
    page_id: uuid.UUID,
    body: TransitionIn,
    request: Request,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.publish")),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> ApproveOut:
    now = clock()
    page = workflow.approve(session, staff, page_id, body, now)
    session.commit()
    report = deliver(session, request.app.state.revalidate_client, staff, page, now=now)
    session.commit()
    return ApproveOut(
        page=serializers.page_detail(page, page_service.load_blocks(session, page.id)),
        revalidate=report,
    )


@router.post("/pages/{page_id}/reject", response_model=PageOut)
def reject_page(
    page_id: uuid.UUID,
    body: TransitionIn,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.review")),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> PageOut:
    page = workflow.reject(session, staff, page_id, body, clock())
    session.commit()
    return serializers.page_detail(page, page_service.load_blocks(session, page.id))


@router.post("/pages/{page_id}/archive", response_model=PageOut)
def archive_page(
    page_id: uuid.UUID,
    body: TransitionIn,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.archive")),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> PageOut:
    page = workflow.archive(session, staff, page_id, body, clock())
    session.commit()
    return serializers.page_detail(page, page_service.load_blocks(session, page.id))


@router.post("/pages/{page_id}/rollback/{version}", response_model=PageOut)
def rollback_page(
    page_id: uuid.UUID,
    version: int,
    body: RollbackIn,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.edit")),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> PageOut:
    page = workflow.rollback(session, staff, page_id, version, body, clock())
    session.commit()
    return serializers.page_detail(page, page_service.load_blocks(session, page.id))


@router.post("/pages/{page_id}/preview-token", response_model=PreviewTokenOut)
def issue_preview_token(
    page_id: uuid.UUID,
    request: Request,
    body: PreviewTokenIn | None = None,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.preview")),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> PreviewTokenOut:
    page = page_service.get_page(session, staff, page_id)
    settings = request.app.state.settings
    raw_ttl = body.ttl_seconds if body is not None else settings.preview_ttl_seconds
    ttl_seconds = _preview_ttl(raw_ttl)
    now = clock()
    token, expires_at = sign_preview_token(
        settings.site_preview_secret,
        page_id=page.id,
        org_id=page.org_id,
        site_id=page.site_id,
        version=page.version,
        issued_at=now,
        ttl_seconds=ttl_seconds,
    )
    return PreviewTokenOut(
        page_id=page.id,
        token=token,
        issued_at=now,
        expires_at=expires_at,
        ttl_seconds=ttl_seconds,
        preview_path=f"/api/site-preview/{page.id}",
    )


@router.post("/pages/{page_id}/revalidate", response_model=RevalidateReport)
def retry_revalidate(
    page_id: uuid.UUID,
    request: Request,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.publish")),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> RevalidateReport:
    page = page_service.get_page(session, staff, page_id)
    report = deliver(session, request.app.state.revalidate_client, staff, page, now=clock())
    session.commit()
    return report


@router.post("/media", response_model=MediaOut, status_code=status.HTTP_201_CREATED)
def create_media(
    body: MediaCreate,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("media.write")),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> MediaOut:
    media = page_service.create_media(session, staff, body, clock())
    session.commit()
    return serializers.media_out(media)


@router.get("/media", response_model=list[MediaOut])
def list_media(
    site_id: uuid.UUID | None = Query(default=None),
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require("content.read")),
) -> list[MediaOut]:
    return [serializers.media_out(row) for row in page_service.list_media(session, staff, site_id)]
