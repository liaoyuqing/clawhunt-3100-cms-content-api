"""区块校验与媒体引用计数。"""

from __future__ import annotations

import uuid

from tests import support as S


def test_blocks_are_saved_in_order(client):
    page = S.create_page(client)
    blocks = [S.hero_block(), S.rich_text_block(), S.hero_block("第二段")]
    response = S.put_blocks(client, page, blocks)
    assert response.status_code == 200
    saved = response.json()["blocks"]
    assert [item["position"] for item in saved] == [0, 1, 2]
    assert [item["block_type"] for item in saved] == ["hero", "rich_text", "hero"]


def test_blocks_save_bumps_version(client):
    page = S.create_page(client)
    response = S.put_blocks(client, page, [S.hero_block()])
    assert response.status_code == 200
    assert response.json()["version"] == 2


def test_hero_requires_heading(client):
    page = S.create_page(client)
    response = S.put_blocks(client, page, [{"block_type": "hero", "payload": {"subheading": "缺少标题"}}])
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "VALIDATION_ERROR"
    assert any("heading" in " ".join(item["loc"]) for item in detail["errors"])


def test_unknown_block_type_is_rejected(client):
    page = S.create_page(client)
    response = S.put_blocks(client, page, [{"block_type": "carousel", "payload": {}}])
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "VALIDATION_ERROR"


def test_block_payload_rejects_unknown_fields(client):
    page = S.create_page(client)
    response = S.put_blocks(
        client,
        page,
        [{"block_type": "hero", "payload": {"heading": "标题", "injected": "x"}}],
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "VALIDATION_ERROR"


def test_rich_text_rejects_script_tag(client):
    page = S.create_page(client)
    response = S.put_blocks(
        client,
        page,
        [S.rich_text_block("<p>正文</p><script>alert(1)</script>")],
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "VALIDATION_ERROR"


def test_gallery_caps_media_count(client):
    page = S.create_page(client)
    media_ids = [str(uuid.uuid4()) for _ in range(13)]
    response = S.put_blocks(client, page, [S.gallery_block(media_ids)])
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "VALIDATION_ERROR"


def test_cta_rejects_insecure_url(client):
    page = S.create_page(client)
    response = S.put_blocks(
        client,
        page,
        [{"block_type": "cta", "payload": {"label": "立即咨询", "url": "http://insecure.example/apply"}}],
    )
    assert response.status_code == 422


def test_media_usage_count_tracks_references(client):
    media = S.create_media(client)
    page = S.create_page(client)
    response = S.put_blocks(
        client,
        page,
        [S.hero_block(media_id=media["id"]), S.gallery_block([media["id"]])],
    )
    assert response.status_code == 200
    listed = client.get(f"/api/site-admin/media?site_id={S.SITE_ID}", headers=S.auth()).json()
    assert listed[0]["usage_count"] == 2
    page = response.json()
    cleared = S.put_blocks(client, page, [S.rich_text_block()])
    assert cleared.status_code == 200
    listed = client.get(f"/api/site-admin/media?site_id={S.SITE_ID}", headers=S.auth()).json()
    assert listed[0]["usage_count"] == 0


def test_media_from_other_site_is_rejected(client):
    media = S.create_media(client, site_id=S.OTHER_SITE_ID)
    page = S.create_page(client)
    response = S.put_blocks(client, page, [S.hero_block(media_id=media["id"])])
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "MEDIA_NOT_FOUND"


def test_unknown_media_id_is_rejected(client):
    page = S.create_page(client)
    response = S.put_blocks(client, page, [S.hero_block(media_id=str(uuid.uuid4()))])
    assert response.status_code == 422
