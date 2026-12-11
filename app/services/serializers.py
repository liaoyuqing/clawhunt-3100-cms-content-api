"""ORM 行到响应模型的转换。"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ..models import SiteMedia, SitePage, SitePageBlock, SitePageRevision
from ..schemas import BlockOut, MediaOut, PageOut, PageSummaryOut, RevisionOut, SnapshotBlockOut


def page_summary(page: SitePage) -> PageSummaryOut:
    return PageSummaryOut(
        id=page.id,
        org_id=page.org_id,
        site_id=page.site_id,
        slug=page.slug,
        title=page.title,
        summary=page.summary,
        status=page.status,
        version=page.lock_version,
        published_version=page.published_version,
        live_version=page.live_version,
        published_at=page.published_at,
        updated_at=page.updated_at,
        last_rejection_reason=page.last_rejection_reason,
        last_rejected_at=page.last_rejected_at,
    )


def block_out(row: SitePageBlock) -> BlockOut:
    return BlockOut(id=row.id, block_type=row.block_type, position=row.position, payload=row.payload)


def page_detail(page: SitePage, blocks: Iterable[SitePageBlock]) -> PageOut:
    return PageOut(
        **page_summary(page).model_dump(),
        blocks=[block_out(row) for row in blocks],
    )


def snapshot_block_out(item: dict[str, Any]) -> SnapshotBlockOut:
    return SnapshotBlockOut(block_type=item["block_type"], position=item["position"], payload=item["payload"])


def revision_out(row: SitePageRevision, *, is_live: bool) -> RevisionOut:
    return RevisionOut(
        version=row.version,
        source="live" if is_live else row.source,
        note=row.note,
        title=row.title,
        summary=row.summary,
        blocks=[snapshot_block_out(item) for item in row.blocks],
        published_at=row.published_at,
        created_at=row.created_at,
        is_live=is_live,
    )


def media_out(row: SiteMedia) -> MediaOut:
    return MediaOut(
        id=row.id,
        site_id=row.site_id,
        media_key=row.media_key,
        kind=row.kind,
        title=row.title,
        usage_count=row.usage_count,
    )
