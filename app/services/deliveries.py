"""发布后调用官网前端的按路径重新生成接口，并落库投递结果。"""

from __future__ import annotations

import hashlib
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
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


def idempotency_key(path: str, version: int, timestamp: int) -> str:
    """与正文参考实现一致：sha256("path|version|ts") 的小写十六进制，作为 Idempotency-Key。"""
    return hashlib.sha256(f"{path}|{int(version)}|{int(timestamp)}".encode("utf-8")).hexdigest()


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
    # ts 取该版本的发布时间：重试复用同一 key，跨重试稳定，不随 retry 时刻漂移。
    published = page.published_at or now
    timestamp = int(published.timestamp())
    key = idempotency_key(paths[0], page.live_version, timestamp)
    claim = (
        pg_insert(SiteRevalidateDelivery)
        .values(
            org_id=page.org_id,
            site_id=page.site_id,
            page_id=page.id,
            version=page.live_version,
            paths=paths,
            status="pending",
            attempt=_attempts(session, page.id) + 1,
            idempotency_key=key,
            created_at=now,
            created_by=staff.id,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=[SiteRevalidateDelivery.idempotency_key])
        .returning(SiteRevalidateDelivery.id)
    )
    claimed = session.execute(claim).first()
    if claimed is None:
        return RevalidateReport(status="duplicate", response_status=200, paths=paths, error=None)
    outcome = client.send(paths, page.live_version, timestamp=str(timestamp), idempotency_key=key)
    session.execute(
        update(SiteRevalidateDelivery)
        .where(SiteRevalidateDelivery.id == claimed.id)
        .values(
            status="delivered" if outcome.ok else "failed",
            response_status=outcome.status_code,
            error=outcome.error,
            idempotency_key=key if outcome.ok else None,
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
