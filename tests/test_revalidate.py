"""发布后的按路径重新生成调用。"""

from __future__ import annotations

import hashlib
import hmac

import httpx

from tests import support as S


def _signature(raw: bytes) -> str:
    digest = hmac.new(S.REVALIDATE_SECRET.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return "sha256=" + digest


def test_publish_notifies_webhook_with_page_path(client, revalidate):
    """AC5：发布成功后 webhook 收到对应页面路径。"""
    page = S.create_page(client)
    page = S.submit_page(client, page)
    approved = S.approve_page(client, page)
    assert len(revalidate.calls) == 1
    call = revalidate.calls[0]
    assert call["path"] == "/api/revalidate"
    assert call["json"]["paths"] == ["/pages/membership"]
    assert call["json"]["page_id"] == page["id"]
    assert call["json"]["version"] == approved["page"]["live_version"]
    assert call["headers"]["x-revalidate-signature"] == _signature(call["raw"])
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
