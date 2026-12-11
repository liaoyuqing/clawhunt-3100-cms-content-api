import uuid
from datetime import timedelta
from app.preview import PreviewTokenError, sign_preview_token, verify_preview_token
from app.revalidate import DeliveryOutcome
from tests import support as S
def test_state_409(client):
    page = S.create_page(client)
    r = client.post(f"/api/site-admin/pages/{page['id']}/approve", json={"version": page["version"]}, headers=S.auth())
    assert r.status_code == 409 and r.json()["detail"]["conflict_type"] == "state"
def test_version_409(client):
    page = S.submit_page(client, S.create_page(client))
    r = client.post(f"/api/site-admin/pages/{page['id']}/approve", json={"version": page["version"]-1}, headers=S.auth())
    assert r.status_code == 409 and r.json()["detail"]["conflict_type"] == "version"
def test_revalidate_once(client, monkeypatch):
    calls = []
    def fake(paths, page_id, version):
        calls.append((paths, page_id, version))
        return DeliveryOutcome(True, 200, None)
    monkeypatch.setattr(client.app.state.revalidate_client, "send", fake)
    page = S.publish_page(client, S.create_page(client))["page"]
    assert len(calls) == 1
    paths, pid, ver = calls[0]
    assert paths == ["/pages/membership"] and pid == uuid.UUID(page["id"]) and ver == page["live_version"]
def test_preview_scope(client, clock):
    page = S.publish_page(client, S.create_page(client), blocks=[S.hero_block("线上")])["page"]
    tok = client.post(f"/api/site-admin/pages/{page['id']}/preview-token", json={}, headers=S.auth()).json()["token"]
    h = {"X-Preview-Token": tok}
    first = client.get(f"/api/site-preview/{page['id']}", headers=h)
    assert first.status_code == 200 and first.json()["blocks"][0]["payload"]["heading"] == "线上"
    replay = client.get(f"/api/site-preview/{page['id']}", headers=h)
    assert replay.status_code == 401 and replay.json()["detail"]["code"] == "PREVIEW_TOKEN_REPLAYED"
    draft = S.create_page(client, slug="pricing")
    dtok = client.post(f"/api/site-admin/pages/{draft['id']}/preview-token", json={}, headers=S.auth()).json()["token"]
    d1 = client.get(f"/api/site-preview/{draft['id']}", headers={"X-Preview-Token": dtok})
    assert d1.status_code == 404 and d1.json()["detail"]["code"] == "PAGE_NOT_PUBLISHED"
    other = sign_preview_token(S.PREVIEW_SECRET, page_id=uuid.UUID(page["id"]), org_id=S.OTHER_ORG_ID, version=page["published_version"], issued_at=clock())[0]
    assert client.get(f"/api/site-preview/{page['id']}", headers={"X-Preview-Token": other}).status_code == 404
def test_ttl_boundary(clock):
    for ttl in (1799, 1800):
        tok, _ = sign_preview_token(S.PREVIEW_SECRET, page_id=S.SITE_ID, org_id=S.ORG_ID, version=1, issued_at=clock(), ttl_seconds=ttl)
        assert verify_preview_token(S.PREVIEW_SECRET, tok, now=clock()).page_id == S.SITE_ID
    try:
        sign_preview_token(S.PREVIEW_SECRET, page_id=S.SITE_ID, org_id=S.ORG_ID, version=1, issued_at=clock(), ttl_seconds=1801)
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TTL_TOO_LONG"
    else:
        raise AssertionError("1801 未拒绝")
    tok, _ = sign_preview_token(S.PREVIEW_SECRET, page_id=S.SITE_ID, org_id=S.ORG_ID, version=1, issued_at=clock(), ttl_seconds=1800)
    try:
        verify_preview_token(S.PREVIEW_SECRET, tok, now=clock() + timedelta(seconds=1800))
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TOKEN_EXPIRED"
    else:
        raise AssertionError("过期未拒绝")
