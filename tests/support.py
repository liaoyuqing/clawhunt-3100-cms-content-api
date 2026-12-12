"""测试共用常量、可控时钟与动作封装。"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone

import httpx

from scripts.schema_guard import drop_guarded_schema  # noqa: F401  (re-export 给 conftest 使用)

ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
OTHER_ORG_ID = uuid.UUID("33333333-3333-4333-8333-333333333333")
OTHER_SITE_ID = uuid.UUID("44444444-4444-4444-8444-444444444444")

ADMIN = "staff-admin-token"
EDITOR = "staff-editor-token"
PUBLISHER = "staff-publisher-token"
VIEWER = "staff-viewer-token"
OTHER_ORG_ADMIN = "staff-other-org-token"

PREVIEW_SECRET = "preview-secret-for-tests-0001"
REVALIDATE_SECRET = "revalidate-secret-for-tests-01"
REVALIDATE_URL = "https://site-revalidate.test/api/revalidate"

STAFF_ENTRIES = [
    {"token": ADMIN, "id": "aaaaaaaa-0000-4000-8000-000000000001", "org_id": str(ORG_ID), "roles": ["site.admin"]},
    {"token": EDITOR, "id": "aaaaaaaa-0000-4000-8000-000000000002", "org_id": str(ORG_ID), "roles": ["site.editor"]},
    {"token": PUBLISHER, "id": "aaaaaaaa-0000-4000-8000-000000000003", "org_id": str(ORG_ID), "roles": ["site.publisher"]},
    {"token": VIEWER, "id": "aaaaaaaa-0000-4000-8000-000000000004", "org_id": str(ORG_ID), "roles": ["site.viewer"]},
    {
        "token": OTHER_ORG_ADMIN,
        "id": "aaaaaaaa-0000-4000-8000-000000000005",
        "org_id": str(OTHER_ORG_ID),
        "roles": ["site.admin"],
    },
]


def sign_revalidate(secret: str, body: bytes, timestamp: str, nonce: str) -> str:
    """与 app/revalidate.py 一致：签名原文 = 时间戳 + "." + nonce + "." + 请求体。"""
    digest = hmac.new(secret.encode("utf-8"), f"{timestamp}.{nonce}.".encode("ascii") + body, hashlib.sha256).hexdigest()
    return "sha256=" + digest


def auth(token: str = ADMIN) -> dict[str, str]:
    return {"X-Staff-Token": token}


class MutableClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> datetime:
        self.now = self.now + timedelta(**delta)
        return self.now


class RevalidateRecorder:
    """把出站 webhook 收进内存，记录路径、请求体与签名头。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.status_code = 200
        self.raise_error: Exception | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        raw = request.content
        self.calls.append(
            {
                "url": str(request.url),
                "path": request.url.path,
                "headers": dict(request.headers),
                "raw": raw,
                "json": json.loads(raw) if raw else None,
            }
        )
        if self.raise_error is not None:
            raise self.raise_error
        return httpx.Response(self.status_code, json={"revalidated": True})

    @property
    def transport(self) -> httpx.BaseTransport:
        return httpx.MockTransport(self.handler)

    @property
    def paths(self) -> list[list[str]]:
        return [[call["json"]["path"]] for call in self.calls]


def create_media(
    client,
    *,
    key: str = "media-hero",
    kind: str = "image",
    title: str = "首屏主图",
    site_id: uuid.UUID = SITE_ID,
    token: str = ADMIN,
):
    response = client.post(
        "/api/site-admin/media",
        json={"site_id": str(site_id), "media_key": key, "kind": kind, "title": title},
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


def create_page(
    client,
    *,
    slug: str = "membership",
    title: str = "会员空间介绍",
    summary: str | None = "产业资源连接平台",
    site_id: uuid.UUID = SITE_ID,
    token: str = ADMIN,
):
    response = client.post(
        "/api/site-admin/pages",
        json={"site_id": str(site_id), "slug": slug, "title": title, "summary": summary},
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


def hero_block(heading: str = "欢迎来到会员空间", media_id: str | None = None) -> dict:
    payload: dict = {"heading": heading, "subheading": "连接资源与商机"}
    if media_id is not None:
        payload["background_media_id"] = media_id
    return {"block_type": "hero", "payload": payload}


def gallery_block(media_ids: list[str], layout: str = "grid") -> dict:
    return {"block_type": "image_gallery", "payload": {"media_ids": media_ids, "layout": layout}}


def rich_text_block(html: str = "<p>会员权益说明</p>") -> dict:
    return {"block_type": "rich_text", "payload": {"html": html}}


def put_blocks(client, page, blocks: list[dict], *, version: int | None = None, token: str = ADMIN):
    return client.put(
        f"/api/site-admin/pages/{page['id']}/blocks",
        json={"version": page["version"] if version is None else version, "blocks": blocks},
        headers=auth(token),
    )


def transition(client, page, action: str, *, token: str = PUBLISHER, reason: str | None = None, version: int | None = None):
    body: dict = {"version": page["version"] if version is None else version}
    if reason is not None:
        body["reason"] = reason
    return client.post(
        f"/api/site-admin/pages/{page['id']}/{action}",
        json=body,
        headers=auth(token),
    )


def submit_page(client, page, *, token: str = EDITOR):
    response = transition(client, page, "submit", token=token)
    assert response.status_code == 200, response.text
    return response.json()


def approve_page(client, page, *, token: str = PUBLISHER):
    response = transition(client, page, "approve", token=token)
    assert response.status_code == 200, response.text
    return response.json()


def publish_page(client, page, *, blocks: list[dict] | None = None):
    if blocks is not None:
        response = put_blocks(client, page, blocks)
        assert response.status_code == 200, response.text
        page = response.json()
    page = submit_page(client, page)
    return approve_page(client, page)
