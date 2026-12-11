from app.revalidate import DeliveryOutcome
from tests import support as S
def test_state_409(client):
    page = S.create_page(client)
    r = client.post(f"/api/site-admin/pages/{page['id']}/approve", json={"version": page["version"]}, headers=S.auth())
    assert r.status_code == 409 and r.json()["detail"]["code"] == "INVALID_STATE"
def test_version_409(client):
    page = S.put_blocks(client, S.create_page(client), [S.hero_block("A")]).json()
    r = client.post(f"/api/site-admin/pages/{page['id']}/approve", json={"version": page["version"]-1}, headers=S.auth())
    assert r.status_code == 409 and r.json()["detail"]["conflict_type"] == "version"
def test_revalidate_once(client, monkeypatch):
    calls = []
    def fake(paths, page_id, version):
        calls.append(paths)
        return DeliveryOutcome(True, 200, None)
    monkeypatch.setattr(client.app.state.revalidate_client, "send", fake)
    page = S.publish_page(client, S.create_page(client))["page"]
    assert page["status"] == "published" and len(calls) == 1
def test_preview_draft_then_replay(client):
    page = S.put_blocks(client, S.create_page(client), [S.hero_block("草稿首屏")]).json()
    token = client.post(f"/api/site-admin/pages/{page['id']}/preview-token", json={}, headers=S.auth()).json()["token"]
    first = client.get(f"/api/site-preview/{page['id']}?token={token}")
    assert first.status_code == 404 and first.json()["detail"]["code"] == "PAGE_NOT_PUBLISHED"
    assert "草稿首屏" not in first.text
    replay = client.get(f"/api/site-preview/{page['id']}?token={token}")
    assert replay.status_code == 401 and replay.json()["detail"]["code"] == "PREVIEW_TOKEN_REPLAYED"
