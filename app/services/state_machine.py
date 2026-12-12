"""纯状态机核心：不连库、不依赖 FastAPI；ORM 层与离线 fixture 共用同一套 submit/approve/rollback 逻辑。"""
from __future__ import annotations
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any
from ..policy import check_org, enforce, next_published_version, next_status
from ..security import StaffPrincipal

def submit_page(page: Any, staff: StaffPrincipal, expected_version: int, now: datetime) -> Any:
    check_org(page.org_id, staff.org_id)
    enforce("submit", page.status, page.lock_version, expected_version, staff.permissions)
    page.status = next_status("submit")
    page.lock_version += 1
    page.updated_at = now
    return page

def approve_page(page: Any, staff: StaffPrincipal, expected_version: int, now: datetime,
                 write_revision: Callable[[Any, int, datetime], None]) -> Any:
    check_org(page.org_id, staff.org_id)
    enforce("approve", page.status, page.lock_version, expected_version, staff.permissions)
    new_version = next_published_version(page.published_version)
    write_revision(page, new_version, now)
    page.live_version = new_version
    page.published_version = new_version
    page.published_at = now
    page.status = "published"
    page.lock_version += 1
    page.updated_at = now
    page.last_rejection_reason = None
    return page

def rollback_page(page: Any, staff: StaffPrincipal, expected_version: int, target_version: int,
                  now: datetime, resolve_snapshot: Callable[[int], dict]) -> dict:
    check_org(page.org_id, staff.org_id)
    enforce("rollback", page.status, page.lock_version, expected_version, staff.permissions)
    snapshot = resolve_snapshot(target_version)
    page.title = snapshot.get("title") or page.title
    page.summary = snapshot.get("summary")
    page.status = next_status("rollback")
    page.lock_version += 1
    page.updated_at = now
    page.last_rejection_reason = None
    return snapshot
