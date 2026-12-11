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
    S.publish_page(client, S.create_page(client))
    assert len(calls) == 1
def test_preview_nonce_expiry(client, clock):
    page = S.put_blocks(client, S.create_page(client), [S.hero_block("草稿首屏")]).json()
    t = lambda: client.post(f"/api/site-admin/pages/{page['id']}/preview-token", json={}, headers=S.auth()).json()["token"]
    h = {"X-Preview-Token": t()}
    first = client.get(f"/api/site-preview/{page['id']}", headers=h)
    assert first.status_code == 404
    replay = client.get(f"/api/site-preview/{page['id']}", headers=h)
    assert replay.status_code == 401 and replay.json()["detail"]["code"] == "PREVIEW_TOKEN_REPLAYED"
    e = t()
    clock.advance(seconds=1800)
    x = client.get(f"/api/site-preview/{page['id']}", headers={"X-Preview-Token": e})
    assert x.status_code == 401 and x.json()["detail"]["code"] == "PREVIEW_TOKEN_EXPIRED"
