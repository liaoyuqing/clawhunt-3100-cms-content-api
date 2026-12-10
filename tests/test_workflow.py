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
    assert published["live_version"] == published["version"]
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
    """AC4 与 AC1 叠加时：先报版本冲突，避免旧客户端误判状态。"""
    page = S.create_page(client)
    response = S.transition(client, page, "approve", token=S.PUBLISHER, version=page["version"] + 5)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "VERSION_CONFLICT"
