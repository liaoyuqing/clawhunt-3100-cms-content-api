"""发布后调用官网前端的按路径重新生成接口，并落库投递结果。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..errors import api_error
from ..models import SitePage, SiteRevalidateDelivery
from ..revalidate import RevalidateClient, page_public_path
from ..schemas import RevalidateReport
from ..security import StaffPrincipal


def _attempts(session: Session, page_id) -> int:
    return int(
        session.execute(
            select(func.count()).select_from(SiteRevalidateDelivery).where(SiteRevalidateDelivery.page_id == page_id)
        ).scalar_one()
    )


def deliver(
    session: Session,
    client: RevalidateClient,
    staff: StaffPrincipal,
    page: SitePage,
    *,
    now: datetime,
) -> RevalidateReport:
    if page.live_version is None:
        raise api_error(409, "INVALID_STATE", "页面尚未发布，没有可重新生成的线上路径")
    paths = [page_public_path(page.slug)]
    outcome = client.send(paths, page.id, page.live_version)
    session.add(
        SiteRevalidateDelivery(
            org_id=page.org_id,
            site_id=page.site_id,
            page_id=page.id,
            version=page.live_version,
            paths=paths,
            status="delivered" if outcome.ok else "failed",
            response_status=outcome.status_code,
            error=outcome.error,
            attempt=_attempts(session, page.id) + 1,
            created_at=now,
            created_by=staff.id,
            updated_at=now,
        )
    )
    session.flush()
    return RevalidateReport(
        status="delivered" if outcome.ok else "failed",
        response_status=outcome.status_code,
        paths=paths,
        error=outcome.error,
    )
