"""发布后的按路径重新生成调用。"""

from __future__ import annotations

import hashlib
import hmac
import re

import httpx

from tests import support as S


def _signature(raw: bytes, call: dict) -> str:
    return S.sign_revalidate(S.REVALIDATE_SECRET, raw, call["headers"]["x-revalidate-timestamp"], call["headers"]["x-revalidate-nonce"])


def test_publish_notifies_webhook_with_page_path(client, revalidate):
    """AC5：发布成功后 webhook 收到对应页面路径。"""
    page = S.create_page(client)
    page = S.submit_page(client, page)
    approved = S.approve_page(client, page)
    assert len(revalidate.calls) == 1
    call = revalidate.calls[0]
    assert call["path"] == "/api/revalidate"
    assert set(call["json"]) == {"event", "path", "version", "ts"}
    assert call["json"]["event"] == "revalidate_page"
    assert call["json"]["path"] == "/pages/membership"
    assert call["json"]["version"] == approved["page"]["live_version"]
    assert page["id"] not in call["raw"].decode("utf-8")
    assert call["headers"]["x-revalidate-signature"] == _signature(call["raw"], call)
    assert approved["revalidate"]["status"] == "delivered"
    assert approved["revalidate"]["response_status"] == 200


def test_each_page_publishes_its_own_path(client, revalidate):
    first = S.create_page(client, slug="membership")
    first = S.submit_page(client, first)
    S.approve_page(client, first)
    second = S.create_page(client, slug="pricing", title="会员价格")
    second = S.submit_page(client, second)
    S.approve_page(client, second)
    assert revalidate.paths == [["/pages/membership"], ["/pages/pricing"]]


def test_republish_notifies_again(client, revalidate):
    page = S.create_page(client)
    page = S.submit_page(client, page)
    published = S.approve_page(client, page)["page"]
    rolled = client.post(
        f"/api/site-admin/pages/{page['id']}/rollback/{published['live_version']}",
        json={"version": published["version"]},
        headers=S.auth(),
    ).json()
    S.publish_page(client, rolled)
    assert len(revalidate.calls) == 2


def test_submit_and_reject_do_not_call_webhook(client, revalidate):
    page = S.create_page(client)
    page = S.submit_page(client, page)
    assert S.transition(client, page, "reject", token=S.ADMIN, reason="补充资质").status_code == 200
    assert revalidate.calls == []


def test_webhook_failure_is_recorded_and_retryable(client, revalidate):
    page = S.create_page(client)
    page = S.submit_page(client, page)
    revalidate.status_code = 503
    approved = S.approve_page(client, page)
    assert approved["page"]["status"] == "published"
    assert approved["revalidate"]["status"] == "failed"
    assert approved["revalidate"]["response_status"] == 503
    revalidate.status_code = 200
    retry = client.post(
        f"/api/site-admin/pages/{page['id']}/revalidate",
        json={},
        headers=S.auth(),
    )
    assert retry.status_code == 200
    assert retry.json()["status"] == "delivered"
    assert len(revalidate.calls) == 2


def test_webhook_connection_error_is_recorded(client, revalidate):
    page = S.create_page(client)
    page = S.submit_page(client, page)
    revalidate.raise_error = httpx.ConnectError("connection refused by frontend")
    approved = S.approve_page(client, page)
    assert approved["revalidate"]["status"] == "failed"
    assert "connection refused" in approved["revalidate"]["error"]


def test_retry_on_unpublished_page_returns_409(client):
    page = S.create_page(client)
    response = client.post(
        f"/api/site-admin/pages/{page['id']}/revalidate",
        json={},
        headers=S.auth(),
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "INVALID_STATE"

# ---------- 出站安全边界（第 15 轮） ----------

import uuid as _uuid

import pytest
import pydantic

from app.config import Settings, check_revalidate_url
from app.revalidate import DeliveryOutcome, RevalidateClient
from app.config import RevalidateUrlError


def _settings(**overrides):
    base = {
        "database_url": "postgresql+psycopg://staff@db.example.invalid/cms",
        "site_preview_secret": "preview-secret-for-tests-0001",
        "site_revalidate_secret": "revalidate-secret-for-tests-01",
        "site_revalidate_url": S.REVALIDATE_URL,
    }
    base.update(overrides)
    return Settings(**base)


@pytest.mark.parametrize(
    ("url", "error_code"),
    [
        ("http://site-revalidate.test/api/revalidate", "REVALIDATE_URL_NOT_HTTPS"),
        ("https://user:pass@site-revalidate.test/api/revalidate", "REVALIDATE_URL_USERINFO"),
        ("https://127.0.0.1/api/revalidate", "REVALIDATE_URL_IP_LITERAL"),
        ("https://10.0.0.5/api/revalidate", "REVALIDATE_URL_IP_LITERAL"),
        ("https://169.254.169.254/latest/meta-data", "REVALIDATE_URL_IP_LITERAL"),
        ("https://192.168.1.10/api/revalidate", "REVALIDATE_URL_IP_LITERAL"),
        ("https://[::1]/api/revalidate", "REVALIDATE_URL_IP_LITERAL"),
        ("https://site-revalidate.test/api/revalidate?a=1", "REVALIDATE_URL_QUERY"),
        ("https://site-revalidate.test/api/revalidate#frag", "REVALIDATE_URL_QUERY"),
        ("https://localhost:8443/api/revalidate", "REVALIDATE_URL_FORBIDDEN_HOST"),
    ],
)
def test_settings_reject_unsafe_revalidate_url(url, error_code):
    """启动期：不合规的 SITE_REVALIDATE_URL 直接让 Settings 构造失败，且不留默认值。"""
    with pytest.raises(pydantic.ValidationError) as excinfo:
        _settings(site_revalidate_url=url)
    assert f"[{error_code}]" in str(excinfo.value)
    with pytest.raises(RevalidateUrlError) as direct:
        check_revalidate_url(url)
    assert direct.value.error_code == error_code


def test_settings_accept_public_https_revalidate_url():
    assert _settings().site_revalidate_url == S.REVALIDATE_URL


@pytest.mark.parametrize(
    "url",
    ["http://site-revalidate.test/api/revalidate", "https://169.254.169.254/latest/meta-data", "https://user:pass@site-revalidate.test/x"],
)
def test_runtime_target_swap_is_blocked_before_any_request(url):
    """发送期：URL 被运行期改成被禁值 → ok=False，且 MockTransport 一次都没被调用。"""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"revalidated": True})

    client = RevalidateClient(S.REVALIDATE_URL, S.REVALIDATE_SECRET, transport=httpx.MockTransport(handler))
    client._url = url
    outcome = client.send(["/pages/membership"], 7)
    assert outcome.ok is False and "revalidate target rejected" in outcome.error
    assert seen == []


def test_redirect_response_is_rejected_not_followed():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.test/steal"})

    client = RevalidateClient(S.REVALIDATE_URL, S.REVALIDATE_SECRET, transport=httpx.MockTransport(handler))
    outcome = client.send(["/pages/membership"], 7)
    assert outcome.ok is False and outcome.status_code == 302
    assert "redirect" in outcome.error


def test_signature_binds_timestamp_and_nonce():
    seen = {}
    page_id = _uuid.UUID(int=2)

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = dict(request.headers)
        seen["raw"] = request.content
        return httpx.Response(200, json={"revalidated": True})

    client = RevalidateClient(S.REVALIDATE_URL, S.REVALIDATE_SECRET, transport=httpx.MockTransport(handler), clock=lambda: 1765000000.25)
    assert client.send(["/pages/pricing"], 9).ok is True
    headers = seen["headers"]
    expected = "sha256=" + hmac.new(
        S.REVALIDATE_SECRET.encode(),
        f"1765000000.{headers['x-revalidate-nonce']}.".encode("ascii") + seen["raw"],
        hashlib.sha256,
    ).hexdigest()
    assert headers["x-revalidate-timestamp"] == "1765000000"
    assert len(headers["x-revalidate-nonce"]) == 32 and int(headers["x-revalidate-nonce"], 16) >= 0
    assert headers["x-revalidate-signature"] == expected
    body = client.build_body(["/pages/pricing"], 9, "1765000000")
    assert client.signature(body, timestamp="1765000000", nonce="a" * 32) != client.signature(
        body, timestamp="1765000000", nonce="b" * 32
    )


def test_nonce_differs_between_two_sends():
    nonces = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonces.append(request.headers["x-revalidate-nonce"])
        return httpx.Response(200, json={"revalidated": True})

    client = RevalidateClient(S.REVALIDATE_URL, S.REVALIDATE_SECRET, transport=httpx.MockTransport(handler))
    client.send(["/pages/membership"], 1)
    client.send(["/pages/membership"], 1)
    assert len(set(nonces)) == 2

def test_signature_header_is_token68_compatible():
    """X-Revalidate-Signature 是 RFC 7230 token68：`sha256=` + 64 个小写十六进制字符，总长 71。"""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["value"] = request.headers["x-revalidate-signature"]
        seen["raw"] = request.read()
        return httpx.Response(200, json={"revalidated": True})

    page_id = _uuid.UUID(int=7)
    client = RevalidateClient(S.REVALIDATE_URL, S.REVALIDATE_SECRET, transport=httpx.MockTransport(handler), clock=lambda: 1765000000.5)
    assert client.send(["/pages/faq"], 3).ok is True
    value = seen["value"]
    assert re.fullmatch(r"sha256=[0-9a-f]{64}", value)
    assert len(value) == 71
    assert value.startswith("sha256=")
    digest = value[len("sha256="):]
    assert set(digest) <= set("0123456789abcdef")
    assert not ({"+", "/", " ", "="} & set(digest))
    # token68 值可直接放进请求头并被对端逐字读回（httpx 未做任何转义）
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"echo": r.headers["x-revalidate-signature"]}))) as echo:
        assert echo.post(S.REVALIDATE_URL, headers={"X-Revalidate-Signature": value}).json()["echo"] == value

# ---------- webhook 接收端：nonce 单次消费（TTL 300s）----------


def _replay_store():
    from app.replay import NonceStore

    return NonceStore(ttl_seconds=300, clock=lambda: 1000.0)


def test_nonce_is_consumed_once_and_second_delivery_is_rejected():
    from app.replay import accept_revalidate

    store = _replay_store()
    logs: list[str] = []
    first = accept_revalidate(timestamp="1000", nonce="n1", signature_ok=True, store=store, now=1000.0, log=logs.append)
    assert first.accepted is True and first.status_code == 200
    second = accept_revalidate(timestamp="1000", nonce="n1", signature_ok=True, store=store, now=1000.0, log=logs.append)
    assert second.accepted is False
    assert second.status_code == 409
    assert second.code == "REVALIDATE_NONCE_REPLAYED"
    assert logs == ["revalidate replay rejected nonce=n1 ts=1000"]


def test_nonce_is_reusable_after_ttl_expires():
    from app.replay import accept_revalidate

    store = _replay_store()
    assert accept_revalidate(timestamp="1000", nonce="n2", signature_ok=True, store=store, now=1000.0).accepted
    replay = accept_revalidate(timestamp="1299", nonce="n2", signature_ok=True, store=store, now=1299.0)
    assert replay.code == "REVALIDATE_NONCE_REPLAYED", "TTL 边界内仍算重放"
    after = accept_revalidate(timestamp="1300", nonce="n2", signature_ok=True, store=store, now=1300.0)
    assert after.accepted is True, "过期后同一 nonce 可再次使用"


def test_stale_or_future_timestamp_is_rejected_before_nonce():
    from app.replay import accept_revalidate

    store = _replay_store()
    stale = accept_revalidate(timestamp="600", nonce="n3", signature_ok=True, store=store, now=1000.0)
    assert stale.status_code == 400 and stale.code == "REVALIDATE_TIMESTAMP_STALE"
    future = accept_revalidate(timestamp="1200", nonce="n4", signature_ok=True, store=store, now=1000.0)
    assert future.status_code == 400 and future.code == "REVALIDATE_TIMESTAMP_INVALID"
    assert len(store) == 0, "时间戳不合格时不消费 nonce"


def test_bad_signature_is_rejected_before_nonce():
    from app.replay import accept_revalidate

    store = _replay_store()
    bad = accept_revalidate(timestamp="1000", nonce="n5", signature_ok=False, store=store, now=1000.0)
    assert bad.status_code == 401 and bad.code == "REVALIDATE_SIGNATURE_INVALID"
    assert len(store) == 0


def test_future_timestamp_skew_is_at_most_five_seconds():
    """接收端超前容差收紧到 5 秒：ts = now+5 放行、now+6 拒绝，且被拒时不消费 nonce。"""
    from app.replay import accept_revalidate

    store = _replay_store()
    inside = accept_revalidate(timestamp="1005", nonce="n6", signature_ok=True, store=store, now=1000.0)
    assert inside.accepted is True
    over = accept_revalidate(timestamp="1006", nonce="n7", signature_ok=True, store=store, now=1000.0)
    assert over.status_code == 400 and over.code == "REVALIDATE_TIMESTAMP_INVALID"
    assert len(store) == 1, "只有通过时间戳与签名两道闸门的请求才会消费 nonce"


def test_webhook_carries_idempotency_key_of_path_version_ts(client, revalidate):
    """Idempotency-Key = sha256("path|version|ts")，与请求体的 path/version/ts 三项一一对应。"""
    page = S.submit_page(client, S.create_page(client))
    S.approve_page(client, page)
    call = revalidate.calls[0]
    body = call["json"]
    expected = hashlib.sha256(f"{body['path']}|{body['version']}|{body['ts']}".encode("utf-8")).hexdigest()
    assert call["headers"]["idempotency-key"] == expected


def test_duplicate_delivery_returns_200_and_skips_webhook(client, revalidate):
    """同一个 key 重放两次：第二次直接 200 duplicate，不再触发下游 webhook。"""
    page = S.submit_page(client, S.create_page(client))
    S.approve_page(client, page)
    assert len(revalidate.calls) == 1
    replay = client.post(f"/api/site-admin/pages/{page['id']}/revalidate", json={}, headers=S.auth())
    assert replay.status_code == 200
    assert replay.json()["status"] == "duplicate"
    assert replay.json()["response_status"] == 200
    assert len(revalidate.calls) == 1


def test_retry_after_failure_reuses_the_same_idempotency_key(client, revalidate):
    """失败后重试复用同一 key：两次出站头一致，成功后同一 key 再重放仍是 duplicate。"""
    page = S.submit_page(client, S.create_page(client))
    revalidate.status_code = 503
    S.approve_page(client, page)
    first_key = revalidate.calls[0]["headers"]["idempotency-key"]
    revalidate.status_code = 200
    retry = client.post(f"/api/site-admin/pages/{page['id']}/revalidate", json={}, headers=S.auth())
    assert retry.status_code == 200 and retry.json()["status"] == "delivered"
    assert len(revalidate.calls) == 2
    assert revalidate.calls[1]["headers"]["idempotency-key"] == first_key
    again = client.post(f"/api/site-admin/pages/{page['id']}/revalidate", json={}, headers=S.auth())
    assert again.json()["status"] == "duplicate"
    assert len(revalidate.calls) == 2
