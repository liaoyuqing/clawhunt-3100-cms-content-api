"""纯离线状态机 fixture：不连 PG、不碰网络。"""
from __future__ import annotations
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
import pytest
from app.policy import PolicyError, check_transition
from app.security import StaffPrincipal
from app.services.state_machine import approve_page, rollback_page, submit_page
ORG_ID=uuid.UUID("00000000-0000-0000-0000-0000000000aa"); PAGE_ID=uuid.UUID("00000000-0000-0000-0000-000000000001")
NOW=datetime(2026,6,1,9,0,0,tzinfo=timezone.utc); STAFF=StaffPrincipal(uuid.UUID(int=2),ORG_ID,("site.admin",))
class FakeRepo:
    def __init__(self):
        self.page=SimpleNamespace(id=PAGE_ID,org_id=ORG_ID,title="会员空间",summary=None,status="draft",lock_version=1,published_version=0,live_version=None,updated_at=NOW,last_rejection_reason=None)
        self.versions={}
    def get_page(self,page_id): return self.page
    def put_version(self,v,s): self.versions[v]=s
    def set_status(self,s): self.page.status=s
    def resolve_snapshot(self,t):
        if t not in self.versions: raise PolicyError(404,"REVISION_NOT_FOUND","未发布")
        return self.versions[t]
def test_state_machine_reproduces_409_and_rollback_without_db():
    repo=FakeRepo(); page=repo.get_page(PAGE_ID)
    check_transition("submit","draft")
    submit_page(page,STAFF,page.lock_version,NOW); repo.set_status(page.status)
    assert page.status=="in_review" and page.lock_version==2
    with pytest.raises(PolicyError) as e: submit_page(page,STAFF,page.lock_version,NOW)
    assert (e.value.status_code,e.value.code,e.value.extra["conflict_type"])==(409,"INVALID_STATE","state")
    def write(target,v,now): repo.put_version(v,{"version":v,"title":target.title,"blocks":[]})
    approve_page(page,STAFF,page.lock_version,NOW,write); repo.set_status(page.status)
    assert page.status=="published" and page.published_version==page.live_version==1
    snap=rollback_page(page,STAFF,page.lock_version,1,NOW,repo.resolve_snapshot); repo.set_status(page.status)
    assert snap["version"]==1 and repo.versions[1]["title"]=="会员空间"
    assert page.status=="draft" and page.published_version==page.live_version==1
