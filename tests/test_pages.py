"""页面 CRUD 与乐观锁。"""

from __future__ import annotations

from tests import support as S


def test_create_page_starts_as_draft_version_one(client):
    page = S.create_page(client)
    assert page["status"] == "draft"
    assert page["version"] == 1
    assert page["live_version"] is None
    assert page["blocks"] == []
    assert page["slug"] == "membership"


def test_create_page_rejects_invalid_slug(client):
    response = client.post(
        "/api/site-admin/pages",
        json={"site_id": str(S.SITE_ID), "slug": "Membership Space", "title": "非法 slug"},
        headers=S.auth(),
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "VALIDATION_ERROR"


def test_slug_is_unique_per_site(client):
    S.create_page(client, slug="membership")
    response = client.post(
        "/api/site-admin/pages",
        json={"site_id": str(S.SITE_ID), "slug": "membership", "title": "重复 slug"},
        headers=S.auth(),
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "SLUG_TAKEN"


def test_list_pages_filters_by_status(client):
    S.create_page(client, slug="membership")
    published = S.create_page(client, slug="pricing", title="会员价格")
    S.publish_page(client, published)
    response = client.get("/api/site-admin/pages?status=published", headers=S.auth())
    assert response.status_code == 200
    body = response.json()
    assert [item["slug"] for item in body] == ["pricing"]


def test_list_pages_searches_title(client):
    S.create_page(client, slug="membership", title="会员空间介绍")
    S.create_page(client, slug="pricing", title="会员价格")
    response = client.get("/api/site-admin/pages?q=价格", headers=S.auth())
    assert response.status_code == 200
    assert [item["slug"] for item in response.json()] == ["pricing"]


def test_get_page_cross_org_is_not_found(client):
    page = S.create_page(client)
    response = client.get(f"/api/site-admin/pages/{page['id']}", headers=S.auth(S.OTHER_ORG_ADMIN))
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "PAGE_NOT_FOUND"


def test_update_page_bumps_version(client):
    page = S.create_page(client)
    response = client.put(
        f"/api/site-admin/pages/{page['id']}",
        json={"version": page["version"], "title": "会员空间 2026", "summary": "新摘要"},
        headers=S.auth(),
    )
    assert response.status_code == 200
    updated = response.json()
    assert updated["version"] == 2
    assert updated["title"] == "会员空间 2026"


def test_stale_page_update_returns_409_with_current_version(client):
    """AC4：落后 version 的保存请求返回 409，并回传当前版本号。"""
    page = S.create_page(client)
    first = client.put(
        f"/api/site-admin/pages/{page['id']}",
        json={"version": 1, "title": "第一次保存"},
        headers=S.auth(),
    )
    assert first.status_code == 200
    stale = client.put(
        f"/api/site-admin/pages/{page['id']}",
        json={"version": 1, "title": "用旧版本覆盖"},
        headers=S.auth(),
    )
    assert stale.status_code == 409
    detail = stale.json()["detail"]
    assert detail["code"] == "VERSION_CONFLICT"
    assert detail["current_version"] == 2


def test_stale_blocks_save_returns_409(client):
    """AC4：区块保存同样受乐观锁保护。"""
    page = S.create_page(client)
    saved = S.put_blocks(client, page, [S.hero_block()])
    assert saved.status_code == 200
    stale = S.put_blocks(client, page, [S.hero_block("旧内容")], version=page["version"])
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "VERSION_CONFLICT"


def test_missing_version_is_rejected(client):
    page = S.create_page(client)
    response = client.put(
        f"/api/site-admin/pages/{page['id']}",
        json={"title": "没有版本号"},
        headers=S.auth(),
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "VALIDATION_ERROR"
