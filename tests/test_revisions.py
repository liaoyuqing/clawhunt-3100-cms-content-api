"""版本列表与回滚。"""

from __future__ import annotations

from sqlalchemy import inspect

from app.models import SitePage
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

def test_rollback_rejects_unknown_version_404(client):
    """rollback/{version} 只认已发布快照；草稿阶段推进过的 version 号不是发布版本，必须 404。"""
    page = S.create_page(client)
    draft_only_version = page["version"]
    response = client.post(
        f"/api/site-admin/pages/{page['id']}/rollback/{draft_only_version}",
        json={"version": page["version"]},
        headers=S.auth(),
    )
    assert response.status_code == 404
    detail = response.json()["detail"]
    assert detail["code"] == "REVISION_NOT_FOUND"
    assert detail["version"] == draft_only_version
    assert detail["published_versions"] == []
    published = S.publish_page(client, page)["page"]
    response = client.post(
        f"/api/site-admin/pages/{page['id']}/rollback/{published['version'] + 7}",
        json={"version": published["version"]},
        headers=S.auth(),
    )
    assert response.status_code == 404
    detail = response.json()["detail"]
    assert detail["code"] == "REVISION_NOT_FOUND"
    assert detail["published_versions"] == [published["live_version"]]


def test_rollback_creates_draft_and_keeps_live_content(client):
    """回滚只改工作区：page.status=draft、page.version+1，线上 GET 仍是旧已发布内容。"""
    page = S.create_page(client)
    page = S.put_blocks(client, page, [S.hero_block("第一版")]).json()
    page = S.submit_page(client, page)
    first = S.approve_page(client, page)["page"]
    live_before = client.get(f"/api/site-pages/{S.SITE_ID}/membership").json()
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
    live_after = client.get(f"/api/site-pages/{S.SITE_ID}/membership").json()
    assert live_after == live_before
    assert live_after["version"] == first["live_version"]
    assert live_after["blocks"][0]["payload"]["heading"] == "第一版"
    revisions = client.get(f"/api/site-admin/pages/{page['id']}/revisions", headers=S.auth()).json()
    assert [item["version"] for item in revisions] == [first["live_version"]]


def test_rollback_then_publish_bumps_version_and_appends_revision(client):
    """回滚 → 提交 → 审核通过后：revision 数 +1、page.version 单调连续递增、线上切到新版本。"""
    first, second = _publish_twice(client)
    page_id = second["id"]
    before = client.get(f"/api/site-admin/pages/{page_id}/revisions", headers=S.auth()).json()
    rolled = client.post(
        f"/api/site-admin/pages/{page_id}/rollback/{first['live_version']}",
        json={"version": second["version"]},
        headers=S.auth(),
    ).json()
    assert rolled["status"] == "draft"
    assert rolled["version"] == second["version"] + 1
    published = S.publish_page(client, rolled)["page"]
    assert published["version"] == rolled["version"] + 2  # lock_version 只做并发控制
    assert published["live_version"] == published["published_version"] == second["published_version"] + 1
    after = client.get(f"/api/site-admin/pages/{page_id}/revisions", headers=S.auth()).json()
    assert len(after) == len(before) + 1
    versions = sorted(item["version"] for item in after)
    assert versions == [first["live_version"], second["live_version"], published["live_version"]]
    assert [item["is_live"] for item in after] == [False, False, False]
    assert client.get(f"/api/site-admin/pages/{page_id}", headers=S.auth()).json()["live_version"] == published["live_version"]
    live = client.get(f"/api/site-pages/{S.SITE_ID}/membership").json()
    assert live["version"] == published["live_version"]
    assert live["blocks"][0]["payload"]["heading"] == "第一版"

def test_live_content_comes_from_revision_row_not_a_page_column(client):
    """线上内容只来自 site_page_revision：site_page 不再存快照副本，改工作区块不影响线上。"""
    page = S.create_page(client)
    page = S.put_blocks(client, page, [S.hero_block("发布版")]).json()
    page = S.submit_page(client, page)
    published = S.approve_page(client, page)["page"]
    live_before = client.get(f"/api/site-pages/{S.SITE_ID}/membership").json()
    assert live_before["version"] == published["live_version"]
    assert live_before["blocks"][0]["payload"]["heading"] == "发布版"
    # 发布后改工作区块：线上仍读 revision 行，逐字段不变
    rolled = client.post(
        f"/api/site-admin/pages/{page['id']}/rollback/{published['live_version']}",
        json={"version": published["version"]},
        headers=S.auth(),
    ).json()
    assert rolled["status"] == "draft"
    S.put_blocks(client, rolled, [S.hero_block("草稿改版")])
    live_after = client.get(f"/api/site-pages/{S.SITE_ID}/membership").json()
    assert live_after == live_before
    # site_page 表里没有 live_snapshot 列（单一事实来源）
    column_names = {column.key for column in inspect(SitePage).columns}
    assert "live_version" in column_names
    assert "live_snapshot" not in column_names


def test_published_version_stays_contiguous_across_rollback_republish(client):
    """AC2/AC4：发布 v1..v4 → 回滚 v2（线上仍 v4）→ 再发布得 v5；发布号连续、lock_version 单调而非跳号。"""
    page = S.create_page(client)
    page = S.publish_page(client, page, blocks=[S.hero_block("第1版")])["page"]
    locks = [page["version"]]
    for n in range(2, 5):
        # 已发布页不能直接改；先回滚到当前线上快照生成草稿（不消耗发布号），再改区块并发布。
        rolled = client.post(
            f"/api/site-admin/pages/{page['id']}/rollback/{page['live_version']}",
            json={"version": page["version"]},
            headers=S.auth(),
        )
        assert rolled.status_code == 200, rolled.text
        page = S.publish_page(client, rolled.json(), blocks=[S.hero_block(f"第{n}版")])["page"]
        assert page["published_version"] == page["live_version"] == n
        locks.append(page["version"])
    assert all(b > a for a, b in zip(locks, locks[1:]))
    rolled = client.post(
        f"/api/site-admin/pages/{page['id']}/rollback/2",
        json={"version": page["version"]},
        headers=S.auth(),
    ).json()
    assert rolled["status"] == "draft"
    assert rolled["published_version"] == 4
    assert rolled["live_version"] == 4  # 回滚不改线上指针，也不消耗已发布号
    assert rolled["version"] > locks[-1]
    published = S.publish_page(client, rolled)["page"]
    assert published["published_version"] == published["live_version"] == 5  # 5，不是 11
    assert published["version"] > rolled["version"]
    versions = sorted(
        item["version"]
        for item in client.get(f"/api/site-admin/pages/{page['id']}/revisions", headers=S.auth()).json()
    )
    assert versions == [1, 2, 3, 4, 5]
    live = client.get(f"/api/site-pages/{S.SITE_ID}/membership").json()
    assert live["version"] == 5
    assert live["blocks"][0]["payload"]["heading"] == "第2版"


def test_rollback_generates_new_draft_and_live_pointer_unchanged(client):
    """回滚生成新草稿：live_version 指针不动、线上内容不变、status=draft 且版本号 +1。"""
    first, second = _publish_twice(client)
    page_id = second["id"]
    live_before = client.get(f"/api/site-pages/{S.SITE_ID}/membership").json()
    rolled = client.post(
        f"/api/site-admin/pages/{page_id}/rollback/{first['live_version']}",
        json={"version": second["version"]},
        headers=S.auth(),
    ).json()
    assert rolled["status"] == "draft"
    assert rolled["version"] == second["version"] + 1
    assert rolled["live_version"] == second["live_version"]
    detail = client.get(f"/api/site-admin/pages/{page_id}", headers=S.auth()).json()
    assert detail["live_version"] == second["live_version"]
    live_after = client.get(f"/api/site-pages/{S.SITE_ID}/membership").json()
    assert live_after == live_before
