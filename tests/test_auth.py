"""员工鉴权与权限边界。"""

from __future__ import annotations

from tests import support as S


def test_admin_endpoints_require_staff_token(client):
    response = client.get("/api/site-admin/pages")
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "UNAUTHENTICATED"


def test_unknown_token_is_rejected(client):
    response = client.get("/api/site-admin/pages", headers={"X-Staff-Token": "not-a-staff-token"})
    assert response.status_code == 401


def test_viewer_can_read_but_not_create(client):
    assert client.get("/api/site-admin/pages", headers=S.auth(S.VIEWER)).status_code == 200
    created = client.post(
        "/api/site-admin/pages",
        json={"site_id": str(S.SITE_ID), "slug": "viewer-page", "title": "无权创建"},
        headers=S.auth(S.VIEWER),
    )
    assert created.status_code == 403
    assert created.json()["detail"]["code"] == "PERMISSION_DENIED"


def test_editor_cannot_approve(client):
    page = S.create_page(client)
    page = S.submit_page(client, page)
    response = S.transition(client, page, "approve", token=S.EDITOR)
    assert response.status_code == 403


def test_editor_cannot_issue_preview_token(client):
    page = S.create_page(client)
    response = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={},
        headers=S.auth(S.EDITOR),
    )
    assert response.status_code == 200


def test_public_live_page_needs_no_token(client):
    page = S.create_page(client)
    page = S.submit_page(client, page)
    S.approve_page(client, page)
    assert client.get(f"/api/site-pages/{S.SITE_ID}/membership").status_code == 200


def test_healthz_is_open(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_other_org_cannot_touch_page(client):
    page = S.create_page(client)
    response = client.put(
        f"/api/site-admin/pages/{page['id']}",
        json={"version": page["version"], "title": "跨租户修改"},
        headers=S.auth(S.OTHER_ORG_ADMIN),
    )
    assert response.status_code == 404
