"""版本列表与回滚。"""

from __future__ import annotations

from tests import support as S


def _publish_twice(client):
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
    return first, second


def test_revisions_include_published_versions(client):
    first, second = _publish_twice(client)
    revisions = client.get(
        f"/api/site-admin/pages/{second['id']}/revisions", headers=S.auth()
    ).json()
    assert revisions[0]["version"] == second["live_version"]
    assert revisions[0]["source"] == "publish"
    assert revisions[0]["blocks"][0]["payload"]["heading"] == "第二版"
    assert [item["version"] for item in revisions] == [second["live_version"], first["live_version"]]


def test_revisions_of_unknown_page_is_404(client):
    missing = "bbbbbbbb-0000-4000-8000-000000000000"
    response = client.get(f"/api/site-admin/pages/{missing}/revisions", headers=S.auth())
    assert response.status_code == 404


def test_rollback_creates_draft_without_touching_live(client):
    """AC2：回滚生成新草稿，线上内容保持不变。"""
    page = S.create_page(client)
    page = S.put_blocks(client, page, [S.hero_block("第一版")]).json()
    page = S.submit_page(client, page)
    first = S.approve_page(client, page)["page"]
    response = client.post(
        f"/api/site-admin/pages/{page['id']}/rollback/{first['live_version']}",
        json={"version": first["version"]},
        headers=S.auth(),
    )
    assert response.status_code == 200
    draft = response.json()
    assert draft["status"] == "draft"
    assert draft["version"] == first["version"] + 1
    assert draft["live_version"] == first["live_version"]
    assert draft["blocks"][0]["payload"]["heading"] == "第一版"
    live = client.get(f"/api/site-pages/{S.SITE_ID}/membership")
    assert live.status_code == 200
    assert live.json()["title"] == first["title"]
    assert live.json()["version"] == first["live_version"]


def test_rollback_after_publish_restores_older_copy(client):
    first, second = _publish_twice(client)
    response = client.post(
        f"/api/site-admin/pages/{second['id']}/rollback/{first['live_version']}",
        json={"version": second["version"]},
        headers=S.auth(),
    )
    assert response.status_code == 200
    draft = response.json()
    assert draft["status"] == "draft"
    assert draft["blocks"][0]["payload"]["heading"] == "第一版"
    live = client.get(f"/api/site-pages/{S.SITE_ID}/membership").json()
    assert live["version"] == second["live_version"]
    assert live["blocks"][0]["payload"]["heading"] == "第二版"


def test_rollback_republishes_switches_live(client):
    """AC2 续：回滚草稿走完审核后，线上才切到新版本。"""
    first, second = _publish_twice(client)
    rolled = client.post(
        f"/api/site-admin/pages/{second['id']}/rollback/{first['live_version']}",
        json={"version": second["version"]},
        headers=S.auth(),
    ).json()
    published = S.publish_page(client, rolled)["page"]
    assert published["status"] == "published"
    live = client.get(f"/api/site-pages/{S.SITE_ID}/membership").json()
    assert live["version"] == published["live_version"]
    assert live["blocks"][0]["payload"]["heading"] == "第一版"


def test_rollback_unknown_version_is_404(client):
    page = S.create_page(client)
    response = client.post(
        f"/api/site-admin/pages/{page['id']}/rollback/42",
        json={"version": page["version"]},
        headers=S.auth(),
    )
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "REVISION_NOT_FOUND"


def test_rollback_with_stale_version_is_409(client):
    page = S.create_page(client)
    response = client.post(
        f"/api/site-admin/pages/{page['id']}/rollback/1",
        json={"version": page["version"] + 3},
        headers=S.auth(),
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "VERSION_CONFLICT"

def test_rollback_restores_media_reference(client):
    media = S.create_media(client)
    page = S.create_page(client)
    page = S.put_blocks(client, page, [S.hero_block(media_id=media["id"])]).json()
    page = S.submit_page(client, page)
    published = S.approve_page(client, page)["page"]
    rolled = client.post(
        f"/api/site-admin/pages/{page['id']}/rollback/{published['live_version']}",
        json={"version": published["version"]},
        headers=S.auth(),
    )
    assert rolled.status_code == 200
    draft = rolled.json()
    assert draft["blocks"][0]["payload"]["background_media_id"] == media["id"]
    listed = client.get(f"/api/site-admin/media?site_id={S.SITE_ID}", headers=S.auth()).json()
    assert listed[0]["usage_count"] >= 1
