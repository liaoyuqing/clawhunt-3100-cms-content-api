"""读取接口：线上页面公开；预览页只凭签名令牌读取单页，按令牌内的 org_id 隔离。"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import api_error
from ..models import SitePage
from ..preview import PreviewTokenError, verify_preview_token
from ..schemas import LivePageOut, PreviewPageOut, SnapshotBlockOut
from ..services import pages as page_service
from ..services import workflow
from ..services.preview_limit import PREVIEW_RATE_LIMIT, consume_preview_access
from .deps import get_clock, get_session

router = APIRouter(tags=["public"])


@router.get("/api/site-pages/{site_id}/{slug}", response_model=LivePageOut)
def read_live_page(
    site_id: uuid.UUID,
    slug: str,
    session: Session = Depends(get_session),
) -> LivePageOut:
    page = session.execute(
        select(SitePage).where(
            SitePage.site_id == site_id,
            SitePage.slug == slug,
            SitePage.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if page is None:
        raise api_error(404, "PAGE_NOT_FOUND", "页面不存在")
    content = workflow.live_content(session, page)
    return LivePageOut(
        site_id=page.site_id,
        slug=page.slug,
        title=content["title"],
        summary=content["summary"],
        version=content["version"],
        published_at=page.published_at,
        blocks=[SnapshotBlockOut(**item) for item in content["blocks"]],
    )


@router.get("/api/site-preview/{page_id}", response_model=PreviewPageOut)
def read_preview_page(
    page_id: uuid.UUID,
    request: Request,
    token: str = Header(min_length=1, alias="X-Preview-Token"),
    session: Session = Depends(get_session),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> PreviewPageOut:
    """纯令牌鉴权；令牌走 X-Preview-Token 头，不进 URL；TTL 内可重复读取，只读已发布快照，草稿不出现。"""
    settings = request.app.state.settings
    try:
        claims = verify_preview_token(
            settings.active_preview_secret, token, now=clock(), page_id=page_id,
            secrets=settings.preview_secret_map,
        )
    except PreviewTokenError as exc:
        raise api_error(exc.status_code, exc.code, exc.message) from exc
    page = session.execute(
        select(SitePage).where(
            SitePage.id == page_id,
            SitePage.org_id == claims.org_id,
            SitePage.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if page is None:
        raise api_error(404, "PAGE_NOT_FOUND", "页面不存在")
    if page.published_version <= 0:
        raise api_error(404, "PAGE_NOT_PUBLISHED", "页面尚未发布，没有可预览的线上版本")
    if consume_preview_access(session, page.id, clock()) > PREVIEW_RATE_LIMIT:
        raise api_error(429, "PREVIEW_RATE_LIMITED", "该页面本分钟预览次数超限")
    snapshot = workflow.published_content(session, page)
    return PreviewPageOut(
        page_id=page.id,
        site_id=page.site_id,
        slug=page.slug,
        title=snapshot["title"],
        summary=snapshot["summary"],
        status="published",
        blocks=[SnapshotBlockOut(**item) for item in snapshot["blocks"]],
    )
