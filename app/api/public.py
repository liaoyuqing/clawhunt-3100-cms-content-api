"""读取接口：线上页面公开；预览页要求员工凭据 + 预览令牌，按员工 org_id 隔离。"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import api_error
from ..models import SitePage
from ..preview import PreviewTokenError, verify_preview_token
from ..schemas import LivePageOut, PreviewPageOut, SnapshotBlockOut
from ..security import StaffPrincipal, require
from ..services import pages as page_service
from ..services import workflow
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
    token: str = Query(min_length=1),
    staff: StaffPrincipal = Depends(require("content.preview")),
    session: Session = Depends(get_session),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> PreviewPageOut:
    settings = request.app.state.settings
    try:
        claims = verify_preview_token(settings.site_preview_secret, token, now=clock(), page_id=page_id)
    except PreviewTokenError as exc:
        raise api_error(exc.status_code, exc.code, exc.message) from exc
    page = session.execute(
        select(SitePage).where(
            SitePage.id == page_id,
            SitePage.org_id == staff.org_id,
            SitePage.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if page is None:
        raise api_error(404, "PAGE_NOT_FOUND", "页面不存在")
    blocks = page_service.load_blocks(session, page.id)
    return PreviewPageOut(
        page_id=page.id,
        site_id=page.site_id,
        slug=page.slug,
        title=page.title,
        summary=page.summary,
        status=page.status,
        blocks=[SnapshotBlockOut(block_type=row.block_type, position=row.position, payload=row.payload) for row in blocks],
    )
