"""纯离线状态机 fixture：不连 PG、不碰网络，用内存 dict 仓储复现 submit/approve/rollback。"""
from __future__ import annotations
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
import pytest
from app.policy import PolicyError, check_transition
from app.security import StaffPrincipal
from app.services.state_machine import approve_page, rollback_page, submit_page

ORG_ID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
PAGE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
NOW = datetime(2026, 6, 1, 9, 0, 0, tzinfo=timezone.utc)
STAFF = StaffPrincipal(id=uuid.UUID("00000000-0000-0000-0000-0000000000bb"), org_id=ORG_ID, roles=("site.admin",))

class FakeRepo:
    """最小内存仓储：get_page/put_version/set_status + 按版本取已发布快照。"""
    def __init__(self) -> None:
        self.page = SimpleNamespace(
            id=PAGE_ID, org_id=ORG_ID, title="会员空间", summary=None, status="draft",
            lock_version=1, published_version=0, live_version=None, updated_at=NOW, last_rejection_reason=None,
        )
        self.versions: dict[int, dict] = {}
    def get_page(self, page_id: uuid.UUID) -> SimpleNamespace:
        assert page_id == PAGE_ID
        return self.page
    def put_version(self, version: int, snapshot: dict) -> None:
        self.versions[version] = snapshot
    def set_status(self, status: str) -> None:
        self.page.status = status
    def resolve_snapshot(self, target_version: int) -> dict:
        if target_version not in self.versions:
            raise PolicyError(404, "REVISION_NOT_FOUND", "目标版本不是已发布快照")
        return self.versions[target_version]

def test_state_machine_reproduces_409_and_rollback_without_db() -> None:
    repo = FakeRepo()
    page = repo.get_page(PAGE_ID)
    check_transition("submit", "draft")
    submit_page(page, STAFF, page.lock_version, NOW)
    repo.set_status(page.status)
    assert page.status == "in_review" and page.lock_version == 2

    with pytest.raises(PolicyError) as conflict:
        submit_page(page, STAFF, page.lock_version, NOW)
    assert (conflict.value.status_code, conflict.value.code, conflict.value.extra["conflict_type"]) == (409, "INVALID_STATE", "state")

    def write_revision(target: SimpleNamespace, version: int, now: datetime) -> None:
        repo.put_version(version, {"version": version, "title": target.title, "blocks": []})

    approve_page(page, STAFF, page.lock_version, NOW, write_revision)
    repo.set_status(page.status)
    assert page.status == "published" and page.published_version == page.live_version == 1
    assert repo.versions[1]["version"] == 1

    snapshot = rollback_page(page, STAFF, page.lock_version, 1, NOW, repo.resolve_snapshot)
    repo.set_status(page.status)
    assert snapshot["version"] == 1 and repo.versions[1]["title"] == "会员空间"
    assert page.status == "draft" and page.published_version == page.live_version == 1
