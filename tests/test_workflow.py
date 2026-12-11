"""审核状态机：提交、通过、驳回、归档。"""

from __future__ import annotations

from tests import support as S


def test_submit_moves_page_to_in_review(client):
    page = S.create_page(client)
    response = S.transition(client, page, "submit", token=S.EDITOR)
    assert response.status_code == 200
    submitted = response.json()
    assert submitted["status"] == "in_review"
    assert submitted["version"] == 2


def test_approve_on_draft_returns_409(client):
    """AC1：草稿直接审核通过必须 409，且不产生线上版本。"""
    page = S.create_page(client)
    response = S.transition(client, page, "approve", token=S.PUBLISHER)
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "INVALID_STATE"
    assert detail["current_status"] == "draft"
    current = client.get(f"/api/site-admin/pages/{page['id']}", headers=S.auth()).json()
    assert current["live_version"] is None
    assert current["version"] == page["version"]


def test_approve_publishes_reviewed_draft(client):
    page = S.create_page(client)
    page = S.put_blocks(client, page, [S.hero_block()]).json()
    page = S.submit_page(client, page)
    approved = S.approve_page(client, page)
    published = approved["page"]
    assert published["status"] == "published"
    assert published["live_version"] == published["published_version"] == 1
    assert published["published_at"] is not None
    assert approved["revalidate"]["status"] == "delivered"
    live = client.get(f"/api/site-pages/{S.SITE_ID}/membership")
    assert live.status_code == 200
    assert live.json()["title"] == published["title"]


def test_approve_archives_previous_live_version(client):
    page = S.create_page(client)
    page = S.put_blocks(client, page, [S.hero_block("第一版")]).json()
    page = S.submit_page(client, page)
    first = S.approve_page(client, page)["page"]
    rolled = client.post(
        f"/api/site-admin/pages/{page['id']}/rollback/{first['live_version']}",
        json={"version": first["version"]},
        headers=S.auth(),
    )
    assert rolled.status_code == 200
    second = S.publish_page(client, rolled.json(), blocks=[S.hero_block("第二版")])["page"]
    revisions = client.get(f"/api/site-admin/pages/{page['id']}/revisions", headers=S.auth()).json()
    versions = [item["version"] for item in revisions]
    assert first["live_version"] in versions
    assert second["live_version"] in versions
    assert versions == sorted(versions, reverse=True)


def test_submit_twice_returns_409(client):
    page = S.create_page(client)
    page = S.submit_page(client, page)
    response = S.transition(client, page, "submit", token=S.EDITOR)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "INVALID_STATE"


def test_reject_requires_reason(client):
    page = S.create_page(client)
    page = S.submit_page(client, page)
    response = S.transition(client, page, "reject", token=S.ADMIN)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "REJECT_REASON_REQUIRED"


def test_reject_returns_page_to_draft_with_reason(client):
    page = S.create_page(client)
    page = S.submit_page(client, page)
    response = S.transition(client, page, "reject", token=S.ADMIN, reason="首屏文案需要补充资质说明")
    assert response.status_code == 200
    rejected = response.json()
    assert rejected["status"] == "draft"
    assert rejected["last_rejection_reason"] == "首屏文案需要补充资质说明"


def test_reject_requires_review_state(client):
    page = S.create_page(client)
    response = S.transition(client, page, "reject", token=S.ADMIN, reason="未提交就驳回")
    assert response.status_code == 409


def test_archive_removes_page_from_live(client):
    page = S.create_page(client)
    page = S.submit_page(client, page)
    page = S.approve_page(client, page)["page"]
    response = S.transition(client, page, "archive", token=S.ADMIN)
    assert response.status_code == 200
    archived = response.json()
    assert archived["status"] == "archived"
    assert archived["live_version"] is None
    assert client.get(f"/api/site-pages/{S.SITE_ID}/membership").status_code == 404


def test_edit_published_page_requires_rollback(client):
    page = S.create_page(client)
    page = S.submit_page(client, page)
    page = S.approve_page(client, page)["page"]
    response = client.put(
        f"/api/site-admin/pages/{page['id']}",
        json={"version": page["version"], "title": "绕过草稿直接改线上"},
        headers=S.auth(),
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "INVALID_STATE"


def test_version_conflict_is_reported_before_state_conflict(client):
    """同一请求同时撞上两类 409（draft 直接 approve + 陈旧 version）时只报版本冲突。"""
    page = S.create_page(client)
    stale = S.transition(client, page, "approve", token=S.PUBLISHER, version=page["version"] + 5)
    fresh = S.transition(client, page, "approve", token=S.PUBLISHER, version=page["version"])
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "VERSION_CONFLICT"
    assert stale.json()["detail"]["conflict_type"] == "version"
    assert fresh.status_code == 409
    assert fresh.json()["detail"]["code"] == "INVALID_STATE"
    assert fresh.json()["detail"]["conflict_type"] == "state"
    assert stale.json()["detail"]["conflict_type"] != fresh.json()["detail"]["conflict_type"]


def test_conflict_type_separates_version_and_state_conflicts(client):
    """两类 409 的响应体只有 conflict_type/code 不同：version 带 current/expected_version，state 带 current_status。"""
    page = S.create_page(client)
    stale = S.transition(client, page, "approve", token=S.PUBLISHER, version=page["version"] + 7).json()["detail"]
    state = S.transition(client, page, "approve", token=S.PUBLISHER, version=page["version"]).json()["detail"]
    assert stale["conflict_type"] == "version" and stale["code"] == "VERSION_CONFLICT"
    assert (stale["current_version"], stale["expected_version"]) == (page["version"], page["version"] + 7)
    assert "current_status" not in stale
    assert state["conflict_type"] == "state" and state["code"] == "INVALID_STATE"
    assert state["current_status"] == "draft" and "current_version" not in state


def test_stale_version_wins_over_published_state(client):
    """版本判定在状态判定之前：已发布页带陈旧 version 改标题，报的是 version 而不是 state。"""
    page = S.create_page(client)
    page = S.approve_page(client, S.submit_page(client, page))["page"]
    stale = client.put(
        f"/api/site-admin/pages/{page['id']}",
        json={"version": page["version"] + 3, "title": "陈旧版本"},
        headers=S.auth(),
    ).json()["detail"]
    state = client.put(
        f"/api/site-admin/pages/{page['id']}",
        json={"version": page["version"], "title": "当前版本"},
        headers=S.auth(),
    ).json()["detail"]
    assert stale["code"] == "VERSION_CONFLICT" and stale["conflict_type"] == "version"
    assert state["code"] == "INVALID_STATE" and state["conflict_type"] == "state"


def test_rollback_conflict_carries_conflict_type(client):
    """回滚也是先版本后状态：陈旧 version → version 冲突；版本正确时回滚本身合法（200 生成新草稿）。"""
    page = S.create_page(client)
    page = S.approve_page(client, S.submit_page(client, page))["page"]
    url = f"/api/site-admin/pages/{page['id']}/rollback/{page['live_version']}"
    stale = client.post(url, json={"version": page["version"] + 9}, headers=S.auth()).json()["detail"]
    current = client.post(url, json={"version": page["version"]}, headers=S.auth())
    assert stale["conflict_type"] == "version" and stale["code"] == "VERSION_CONFLICT"
    assert stale["current_version"] == page["version"]
    assert current.status_code == 200 and current.json()["status"] == "draft"
