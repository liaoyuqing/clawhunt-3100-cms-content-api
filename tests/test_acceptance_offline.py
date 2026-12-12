"""离线验收：不连数据库、不发真实网络请求；用 dependency_overrides 注入内存 FakeSession 打真实路由。"""
from __future__ import annotations
import base64
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
import httpx
from fastapi.testclient import TestClient
from app.api import deps
from app.config import Settings
from app.main import create_app
from app.models import SitePage, SitePageBlock
from app.preview import verify_preview_token
from app.security import StaffPrincipal, StubStaffDirectory
from sqlalchemy.sql.dml import Insert, Update

ORG_ID = uuid.UUID(int=11); SITE_ID = uuid.UUID(int=12); PAGE_ID = uuid.UUID(int=13)
STAFF_TOKEN = "offline-admin-token"; PREVIEW_KEY = "offline-preview-secret-0001"
NOW = datetime(2026, 6, 1, 9, 0, 0, tzinfo=timezone.utc)

class _Result:
    def __init__(self, scalar=None, rows=()):
        self._scalar, self._rows = scalar, list(rows)
    def scalar_one_or_none(self): return self._scalar
    def scalar_one(self): return self._scalar
    def scalars(self): return self._rows
    def first(self): return self._rows[0] if self._rows else None

class FakeSession:
    """最小内存仓储：get_page/put_version/set_status 由测试直接调用，SQL 语句按实体分派。"""
    def __init__(self, page, blocks=()):
        self.page, self.blocks, self.versions = page, list(blocks), {}
        self.added, self.commits = [], 0
    def execute(self, stmt):
        if isinstance(stmt, Insert):  # 幂等键占位插入：返回新行 id
            return _Result(rows=[SimpleNamespace(id=uuid.UUID(int=99))])
        if isinstance(stmt, Update):  # 投递结果回写：内存仓储无需持久化
            return _Result()
        entity = stmt.column_descriptions[0].get("entity")
        if entity is SitePage:
            return _Result(scalar=self.page)
        if entity is SitePageBlock:
            return _Result(rows=self.blocks)
        return _Result(scalar=len(self.added))
    def get_page(self, page_id):
        return self.page
    def put_version(self, version, snapshot):
        self.versions[version] = snapshot
    def set_status(self, status):
        self.page.status = status
    def add(self, row):
        self.added.append(row)
    def flush(self): pass
    def commit(self): self.commits += 1
    def close(self): pass

def _page(status, lock_version, published_version=1, live_version=1):
    return SimpleNamespace(
        id=PAGE_ID, org_id=ORG_ID, site_id=SITE_ID, slug="membership", title="会员空间",
        summary=None, status=status, lock_version=lock_version, published_version=published_version,
        live_version=live_version, published_at=NOW, updated_at=NOW,
        last_rejection_reason=None, last_rejected_at=None, deleted_at=None,
    )

def _client(page):
    settings = Settings(
        database_url="postgresql+psycopg://127.0.0.1:1/offline",
        site_preview_secret=PREVIEW_KEY,
        site_revalidate_url="https://example.com/api/revalidate",
        site_revalidate_secret="offline-revalidate-secret-0001",
    )
    staff = StubStaffDirectory({STAFF_TOKEN: StaffPrincipal(uuid.UUID(int=14), ORG_ID, ("site.admin",))})
    app = create_app(settings, staff_directory=staff, clock=lambda: NOW)
    session = FakeSession(page)
    app.dependency_overrides[deps.get_session] = lambda: session
    return TestClient(app), session

def _post(client, path, body):
    return client.post(path, json=body, headers={"X-Staff-Token": STAFF_TOKEN})

def test_ac1_draft_approve_is_409_state():
    client, _ = _client(_page("draft", 1, published_version=0, live_version=None))
    r = _post(client, f"/api/site-admin/pages/{PAGE_ID}/approve", {"version": 1})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "INVALID_STATE"
    assert r.json()["detail"]["conflict_type"] == "state"

def test_ac4_stale_version_is_409_version():
    client, _ = _client(_page("in_review", 2))
    r = _post(client, f"/api/site-admin/pages/{PAGE_ID}/approve", {"version": 1})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "VERSION_CONFLICT"
    assert r.json()["detail"]["conflict_type"] == "version"

def test_state_wins_over_stale_version_on_draft():
    """draft + 陈旧 version 同时成立：先判状态，返回 INVALID_STATE 而非 VERSION_CONFLICT。"""
    client, _ = _client(_page("draft", 5, published_version=0, live_version=None))
    r = _post(client, f"/api/site-admin/pages/{PAGE_ID}/approve", {"version": 1})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "INVALID_STATE"
    assert r.json()["detail"]["conflict_type"] == "state"

def test_ac3_ttl_1800_allowed_1801_rejected():
    client, _ = _client(_page("published", 3))
    too_long = _post(client, f"/api/site-admin/pages/{PAGE_ID}/preview-token", {"ttl_seconds": 1801})
    assert too_long.status_code == 400 and too_long.json()["detail"]["code"] == "PREVIEW_TTL_TOO_LONG"
    ok = _post(client, f"/api/site-admin/pages/{PAGE_ID}/preview-token", {"ttl_seconds": 1800})
    assert ok.status_code == 200
    token = ok.json()["token"]
    payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=" * (-len(token.split(".")[1]) % 4)))
    assert payload["exp"] - payload["iat"] == 1800
    assert verify_preview_token(PREVIEW_KEY, token, now=NOW).page_id == PAGE_ID

def test_ac5_revalidate_gets_path_without_page_id(monkeypatch):
    client, _ = _client(_page("in_review", 2))
    seen = {}
    original_post = httpx.Client.post
    def fake_post(self, url, *args, **kwargs):
        if str(url) != client.app.state.revalidate_client.url:
            return original_post(self, url, *args, **kwargs)  # TestClient 自身也是 httpx.Client
        seen.update(url=str(url), raw=kwargs["content"], headers=dict(kwargs.get("headers") or {}))
        return httpx.Response(200, json={"revalidated": True})
    monkeypatch.setattr(httpx.Client, "post", fake_post)
    r = _post(client, f"/api/site-admin/pages/{PAGE_ID}/approve", {"version": 2})
    assert r.status_code == 200
    body = json.loads(seen["raw"])
    assert set(body) == {"event", "path", "version", "ts"}
    assert body["event"] == "revalidate_page" and body["path"] == "/pages/membership"
    assert body["version"] == r.json()["page"]["live_version"]
    assert str(PAGE_ID) not in seen["raw"].decode("utf-8")
    ts, nonce = seen["headers"]["X-Revalidate-Timestamp"], seen["headers"]["X-Revalidate-Nonce"]
    key = seen["headers"]["Idempotency-Key"]
    assert key == hashlib.sha256(f"{body['path']}|{body['version']}|{body['ts']}".encode()).hexdigest()
    expected = "sha256=" + hmac.new(
        "offline-revalidate-secret-0001".encode(), f"{ts}.{nonce}.".encode() + seen["raw"], hashlib.sha256
    ).hexdigest()
    assert seen["headers"]["X-Revalidate-Signature"] == expected
