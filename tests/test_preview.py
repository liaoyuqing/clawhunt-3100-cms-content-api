"""预览令牌：签发、校验、过期、越权。"""

from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.preview import (
    TOKEN_PREFIX,
    PreviewTokenError,
    _b64url_decode,
    _b64url_encode,
    _sign,
    sign_preview_token,
    verify_preview_token,
)
from tests import support as S


def _issue(client, page, token=S.ADMIN):
    return client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={},
        headers=S.auth(token),
    )


def _published(client, *, slug="membership", title="会员空间介绍", blocks=None):
    page = S.create_page(client, slug=slug, title=title)
    if blocks is not None:
        page = S.put_blocks(client, page, blocks).json()
    return S.publish_page(client, page)["page"]



def _preview(client, page_id, token):
    return client.get(f"/api/site-preview/{page_id}", headers={"X-Preview-Token": token})

def test_preview_token_returns_published_snapshot_not_draft(client):
    """安全：预览只读已发布快照；回滚后在工作区改草稿，预览仍是线上版本。"""
    page = _published(client, blocks=[S.hero_block("已发布首屏")])
    rolled = client.post(
        f"/api/site-admin/pages/{page['id']}/rollback/{page['live_version']}",
        json={"version": page["version"]}, headers=S.auth(),
    )
    assert rolled.status_code == 200, rolled.text
    draft = S.put_blocks(client, rolled.json(), [S.hero_block("未发布草稿改动")]).json()
    assert draft["status"] == "draft"
    issued = _issue(client, draft)
    assert issued.status_code == 200
    body = issued.json()
    assert body["expires_at"] > body["issued_at"]
    preview = _preview(client, page['id'], body['token'])
    assert preview.status_code == 200
    published = preview.json()
    assert published["status"] == "published"
    assert published["blocks"][0]["payload"]["heading"] == "已发布首屏"
    assert "未发布草稿改动" not in preview.text


def test_preview_token_over_thirty_minutes_is_rejected(client):
    """超过 30 分钟：1801 秒起拒绝，1800 秒整允许。"""
    page = S.create_page(client)
    for requested in (1801, 3600, 86400):
        rejected = client.post(
            f"/api/site-admin/pages/{page['id']}/preview-token",
            json={"ttl_seconds": requested},
            headers=S.auth(S.ADMIN),
        )
        assert rejected.status_code == 400, rejected.text
        detail = rejected.json()["detail"]
        assert detail["code"] == "PREVIEW_TTL_TOO_LONG"
        assert detail["max_seconds"] == 1800
        assert detail["requested_ttl_seconds"] == requested
        assert "token" not in rejected.text


@pytest.mark.parametrize("ttl", [1, 900, 1799, 1800])
def test_preview_token_ttl_at_or_below_1800_is_accepted(client, ttl):
    """边界内 [1, 1800] 的整秒值都签发成功：30 分钟整（1800 秒）允许，超过才拒。"""
    page = S.create_page(client)
    issued = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": ttl},
        headers=S.auth(S.ADMIN),
    )
    assert issued.status_code == 200
    body = issued.json()
    assert body["ttl_seconds"] == ttl
    assert body["expires_at"] > body["issued_at"]


def test_preview_token_default_ttl_is_1799_seconds(client):
    """不传 ttl_seconds 时默认 1799 秒：严格小于 30 分钟的最大整秒值。"""
    page = S.create_page(client)
    issued = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={},
        headers=S.auth(S.ADMIN),
    )
    assert issued.status_code == 200
    body = issued.json()
    assert body["ttl_seconds"] == 1799
    issued_at = datetime.fromisoformat(body["issued_at"])
    expires_at = datetime.fromisoformat(body["expires_at"])
    assert (expires_at - issued_at).total_seconds() == 1799


def test_preview_token_ttl_1799_exp_minus_iat_is_exactly_1799(client):
    """显式请求 1799 秒：响应 exp - iat 恰好 1799 秒，令牌编码窗口同为 1799 秒。"""
    page = S.create_page(client)
    issued = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": 1799},
        headers=S.auth(S.ADMIN),
    )
    assert issued.status_code == 200
    body = issued.json()
    issued_at = datetime.fromisoformat(body["issued_at"])
    expires_at = datetime.fromisoformat(body["expires_at"])
    assert (expires_at - issued_at).total_seconds() == 1799
    payload = json.loads(_b64url_decode(body["token"].split(".")[1]))
    assert payload["exp"] - payload["iat"] == 1799


def test_preview_token_ttl_1800_is_accepted_at_boundary(client):
    """AC3：恰好 30 分钟（1800 秒）允许签发；只有超过 1800 才拒。"""
    page = S.create_page(client)
    issued = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": 1800},
        headers=S.auth(S.ADMIN),
    )
    assert issued.status_code == 200
    assert issued.json()["ttl_seconds"] == 1800


@pytest.mark.parametrize("ttl", [0, -5, 0.5, 0.999])
def test_preview_ttl_below_one_rejected(client, ttl):
    page = S.create_page(client)
    rejected = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": ttl},
        headers=S.auth(S.ADMIN),
    )
    assert rejected.status_code == 422
    detail = rejected.json()["detail"]
    assert detail["code"] == "PREVIEW_TTL_INVALID"
    assert detail["requested_ttl_seconds"] == ttl
    assert detail["min_ttl_seconds"] == 1
    assert detail["max_ttl_seconds"] == 1800


def test_preview_ttl_1799_and_1800_accepted_1801_rejected(client):
    """边界对照：1799/1800 秒签发成功，1801 秒必须 400 TOO_LONG。"""
    page = S.create_page(client)
    accepted = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": 1799},
        headers=S.auth(S.ADMIN),
    )
    assert accepted.status_code == 200
    body = accepted.json()
    assert body["ttl_seconds"] == 1799
    assert (datetime.fromisoformat(body["expires_at"]) - datetime.fromisoformat(body["issued_at"])).total_seconds() == 1799

    ok1800 = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": 1800},
        headers=S.auth(S.ADMIN),
    )
    assert ok1800.status_code == 200 and ok1800.json()["ttl_seconds"] == 1800
    rejected = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": 1801},
        headers=S.auth(S.ADMIN),
    )
    assert rejected.status_code == 400
    detail = rejected.json()["detail"]
    assert detail["code"] == "PREVIEW_TTL_TOO_LONG"
    assert detail["requested_ttl_seconds"] == 1801
    assert detail["max_seconds"] == 1800


@pytest.mark.parametrize("ttl,expected", [(1, 1), (1799.5, 1799.5), (1799.99, 1799.99)])
def test_preview_ttl_accepts_fractional_seconds(client, ttl, expected):
    """(0, 1800) 内的小数秒一律签发，响应 exp - iat 等于请求的 ttl。"""
    page = S.create_page(client)
    issued = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": ttl},
        headers=S.auth(S.ADMIN),
    )
    assert issued.status_code == 200
    body = issued.json()
    assert body["ttl_seconds"] == expected
    delta = (datetime.fromisoformat(body["expires_at"]) - datetime.fromisoformat(body["issued_at"])).total_seconds()
    assert delta == expected


@pytest.mark.parametrize("ttl", ["1800", "abc", None, True])
def test_preview_token_ttl_non_integer_is_rejected(client, ttl):
    page = S.create_page(client)
    rejected = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": ttl},
        headers=S.auth(S.ADMIN),
    )
    assert rejected.status_code == 422
    detail = rejected.json()["detail"]
    assert detail["code"] == "PREVIEW_TTL_INVALID"
    assert detail["requested_ttl_seconds"] == ttl
    assert detail["min_ttl_seconds"] == 1
    assert detail["max_ttl_seconds"] == 1800


def test_draft_preview_returns_404_without_content(client):
    """安全：草稿即使有合法令牌也 404，响应体不出现草稿标题或区块。"""
    page = S.create_page(client)
    page = S.put_blocks(client, page, [S.hero_block("草稿首屏")]).json()
    token = _issue(client, page).json()["token"]
    preview = _preview(client, page['id'], token)
    assert preview.status_code == 404
    assert preview.json()["detail"]["code"] == "PAGE_NOT_PUBLISHED"
    assert "草稿首屏" not in preview.text


def test_in_review_page_is_not_previewable(client):
    """安全：in_review 仍属未发布内容，预览必须 404，不能把送审稿给外部。"""
    page = S.create_page(client)
    page = S.submit_page(client, page)
    issued = _issue(client, page).json()
    preview = _preview(client, page['id'], issued['token'])
    assert preview.status_code == 404
    assert preview.json()["detail"]["code"] == "PAGE_NOT_PUBLISHED"


def test_preview_token_expires_after_thirty_minutes(client, clock):
    """AC3：默认令牌 1799 秒，推进 31 分钟必然过期。"""
    page = S.create_page(client)
    issued = _issue(client, page).json()
    clock.advance(minutes=31)
    preview = _preview(client, page['id'], issued['token'])
    assert preview.status_code == 401
    assert preview.json()["detail"]["code"] == "PREVIEW_TOKEN_EXPIRED"


def test_preview_token_valid_before_expiry(client, clock):
    page = _published(client)
    issued = _issue(client, page).json()
    # 推进 290 秒：仍在 1799 秒窗口内，iat 落后只是剩余寿命变短，不影响放行。
    clock.advance(minutes=4, seconds=50)
    preview = _preview(client, page['id'], issued['token'])
    assert preview.status_code == 200


def test_preview_token_rejects_tampering(client):
    page = S.create_page(client)
    token = _issue(client, page).json()["token"]
    head, payload, signature = token.rsplit(".", 2)
    flipped = signature[:-2] + ("aa" if signature[-2:] != "aa" else "bb")
    preview = _preview(client, page['id'], f"{head}.{payload}.{flipped}")
    assert preview.status_code == 401
    assert preview.json()["detail"]["code"] == "PREVIEW_TOKEN_INVALID"


def test_preview_token_is_scoped_to_one_page(client):
    first = S.create_page(client, slug="membership", title="会员空间介绍")
    second = S.create_page(client, slug="pricing", title="内部价格表")
    token = _issue(client, first).json()["token"]
    preview = _preview(client, second['id'], token)
    assert preview.status_code == 401
    assert preview.json()["detail"]["code"] == "PREVIEW_TOKEN_SCOPE_MISMATCH"
    assert "内部价格表" not in preview.text and "pricing" not in preview.text


def test_preview_token_reads_its_own_page(client):
    page = _published(client)
    token = _issue(client, page).json()["token"]
    preview = _preview(client, page['id'], token)
    assert preview.status_code == 200
    assert preview.json()["page_id"] == page["id"]


def test_preview_payload_binds_org_and_response_still_has_site(client):
    """令牌签名绑定 org_id 与 kid；不写 site_id，响应 site_id 由页面记录取。"""
    page = _published(client)
    token = _issue(client, page).json()["token"]
    payload = json.loads(_b64url_decode(token.split(".")[1]))
    assert set(payload) == {"v", "pid", "org", "iat", "exp", "kid"}
    assert payload["kid"] == "v1"
    assert payload["org"] == str(S.ORG_ID) and "sid" not in payload
    preview = _preview(client, page['id'], token)
    assert preview.status_code == 200
    assert preview.json()["site_id"] == str(S.SITE_ID)


def test_payload_without_page_id_is_rejected(client, clock):
    """第 6 道：payload 缺 pid 不能被当成「任意页面可读」，一律 401。"""
    page = S.create_page(client)
    now = clock()
    payload = {"v": 1, "org": str(S.ORG_ID),
               "iat": int(now.timestamp()), "exp": int(now.timestamp()) + 600}
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = _sign(S.PREVIEW_SECRET, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    preview = _preview(client, page['id'], f"{TOKEN_PREFIX}.{body}.{_b64url_encode(signature)}")
    assert preview.status_code == 401
    assert preview.json()["detail"]["code"] == "PREVIEW_TOKEN_INVALID"


def test_tampered_page_id_in_payload_is_rejected(client):
    first = S.create_page(client, slug="membership")
    second = S.create_page(client, slug="pricing")
    token = _issue(client, first).json()["token"]
    head, body, signature = token.split(".")
    payload = json.loads(_b64url_decode(body))
    payload["pid"] = str(second["id"])
    forged = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    preview = _preview(client, second['id'], f"{head}.{forged}.{signature}")
    assert preview.status_code == 401
    assert preview.json()["detail"]["code"] == "PREVIEW_TOKEN_INVALID"


def test_token_survives_republish_and_reads_latest(client):
    """安全：令牌不绑 version；发布新版本后旧令牌仍读到最新已发布内容，直到 exp。"""
    page = _published(client, blocks=[S.hero_block("旧版首屏")])
    token = _issue(client, page).json()["token"]

    rolled = client.post(
        f"/api/site-admin/pages/{page['id']}/rollback/{page['live_version']}",
        json={"version": page["version"]},
        headers=S.auth(S.ADMIN),
    ).json()
    rolled = S.put_blocks(client, rolled, [S.hero_block("新版首屏")]).json()
    again = S.approve_page(client, S.submit_page(client, rolled))["page"]
    assert again["published_version"] > page["published_version"]

    preview = _preview(client, page['id'], token)
    assert preview.status_code == 200
    assert preview.json()["blocks"][0]["payload"]["heading"] == "新版首屏"


def test_preview_token_signed_with_another_secret_is_invalid(client, clock, settings):
    page = S.create_page(client)
    token, _ = sign_preview_token(
        "another-secret-value-0002",
        page_id=page["id"],
        org_id=S.ORG_ID,
        issued_at=clock(),
        ttl_seconds=1799,
    )
    preview = _preview(client, page['id'], token)
    assert preview.status_code == 401
    assert preview.json()["detail"]["code"] == "PREVIEW_TOKEN_INVALID"


def _forge_token(page, issued_at, ttl_seconds):
    """不经签发接口，直接用真实密钥按协议手工拼一个令牌（模拟旧构建或其它路径签出）。"""
    payload = {
        "v": 1,
        "pid": str(page["id"]),
        "org": str(S.ORG_ID),
        "iat": int(issued_at.timestamp()),
        "exp": int((issued_at + timedelta(seconds=ttl_seconds)).timestamp()),
        "kid": "v1",

    }
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = _sign(S.PREVIEW_SECRET, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    return f"{TOKEN_PREFIX}.{body}.{_b64url_encode(signature)}"


@pytest.mark.parametrize("ttl_seconds", [1801, 3600, 86400])
def test_token_signed_outside_api_over_thirty_minutes_is_rejected_at_verification(
    client, clock, ttl_seconds
):
    """AC3 第二层：校验端对 exp-iat > 1800 的令牌一律 401；恰好 1800 放行。"""
    page = S.create_page(client)
    page = S.put_blocks(client, page, [S.hero_block("草稿首屏")]).json()
    token = _forge_token(page, clock(), ttl_seconds)
    preview = _preview(client, page['id'], token)
    assert preview.status_code == 401
    assert preview.json()["detail"]["code"] == "PREVIEW_TTL_TOO_LONG"


def test_token_signed_outside_api_at_1799_seconds_is_accepted(client, clock):
    """边界不误伤：exp-iat = 1799 的令牌仍可预览。"""
    page = _published(client)
    token = _forge_token(page, clock(), 1799)
    preview = _preview(client, page['id'], token)
    assert preview.status_code == 200
    assert preview.json()["page_id"] == page["id"]


def test_fractional_issued_at_with_1799_seconds_passes_its_own_gate(client, clock):
    """回归锁：签发时刻带小数秒、ttl=1799 时，编码窗口仍是 1799（严格小于 1800），
    令牌必须被自己的校验端放行。"""
    page = _published(client)
    truth = clock()
    fractional = truth.replace(microsecond=500_000)
    token, _ = sign_preview_token(
        S.PREVIEW_SECRET,
        page_id=uuid.UUID(page["id"]),
        org_id=S.ORG_ID,
        issued_at=fractional,
        ttl_seconds=1799,
    )
    payload = json.loads(_b64url_decode(token.split(".")[1]))
    assert payload["exp"] - payload["iat"] == 1799
    claims = verify_preview_token(S.PREVIEW_SECRET, token, now=truth)
    assert (claims.exp - datetime.fromtimestamp(payload["iat"], tz=timezone.utc)).total_seconds() == 1799
    preview = _preview(client, page['id'], token)
    assert preview.status_code == 200
    assert preview.json()["page_id"] == page["id"]


def test_token_with_old_iat_but_unexpired_is_accepted(client, clock):
    """有效期只由 exp 决定：iat 落后 900 秒不构成拒绝，剩余寿命 899 秒仍可预览。"""
    page = _published(client)
    now = clock()
    token = _forge_token(page, now - timedelta(seconds=900), 1799)
    claims = verify_preview_token(S.PREVIEW_SECRET, token, now=now)
    assert claims.exp - now == timedelta(seconds=899)
    preview = _preview(client, page['id'], token)
    assert preview.status_code == 200
    assert preview.json()["page_id"] == page["id"]


def test_token_with_future_iat_is_rejected(client, clock):
    """第 3 道判定：iat 超前容差只有 5 秒；now+6 拒绝，now+5 放行。"""
    page = S.create_page(client)
    now = clock()
    token = _forge_token(page, now + timedelta(seconds=6), 1799)
    preview = _preview(client, page['id'], token)
    assert preview.status_code == 401
    assert preview.json()["detail"]["code"] == "PREVIEW_TOKEN_NOT_YET_VALID"
    inside = _forge_token(page, now + timedelta(seconds=5), 1799)
    claims = verify_preview_token(S.PREVIEW_SECRET, inside, now=now)
    assert claims.exp - now == timedelta(seconds=1804)


def test_token_exactly_at_expiry_is_rejected(client, clock):
    """第 4 道判定边界：now == exp 即过期（区间是左闭右开）。"""
    page = S.create_page(client)
    now = clock()
    token = _forge_token(page, now, 1799)
    with pytest.raises(PreviewTokenError) as excinfo:
        verify_preview_token(S.PREVIEW_SECRET, token, now=now + timedelta(seconds=1799))
    assert excinfo.value.code == "PREVIEW_TOKEN_EXPIRED"


def test_token_within_skew_is_accepted(client, clock):
    """落后时钟不误伤：iat 比 now 早 120 秒也放行，有效期未到即可用。"""
    page = _published(client)
    now = clock()
    token = _forge_token(page, now - timedelta(seconds=120), 1799)
    preview = _preview(client, page['id'], token)
    assert preview.status_code == 200
    assert preview.json()["page_id"] == page["id"]


@pytest.mark.parametrize("ttl_seconds", [1800.5, 1800.9, 1801, 3600])
def test_preview_ttl_over_thirty_minutes_is_rejected_at_signing(ttl_seconds):
    """签发端闸门：ttl > 1800（含小数秒）一律 400 PREVIEW_TTL_TOO_LONG；1800 放行。"""
    kwargs = dict(
        page_id=uuid.uuid4(),
        org_id=S.ORG_ID,
        issued_at=datetime(2026, 1, 1, 0, 0, 0, 500000, tzinfo=timezone.utc),
    )
    with pytest.raises(PreviewTokenError) as excinfo:
        sign_preview_token(S.PREVIEW_SECRET, ttl_seconds=ttl_seconds, **kwargs)
    assert excinfo.value.code == "PREVIEW_TTL_TOO_LONG"


@pytest.mark.parametrize("ttl_seconds", [1799, 1799.5, 1799.99, 1800])
def test_encoded_window_never_exceeds_1800(ttl_seconds):
    """iat 向上取整、exp = iat + floor(ttl)：编码窗口 = floor(ttl) <= 1800，不会超窗；
    1800 秒整允许，fractional ttl 也不会被自家校验端判成超窗。"""
    issued_at = datetime(2026, 1, 1, 0, 0, 0, 900000, tzinfo=timezone.utc)
    token, _ = sign_preview_token(
        S.PREVIEW_SECRET,
        page_id=uuid.uuid4(),
        org_id=S.ORG_ID,
        issued_at=issued_at,
        ttl_seconds=ttl_seconds,
    )
    payload = json.loads(_b64url_decode(token.split(".")[1]))
    assert payload["iat"] == math.ceil(issued_at.timestamp())
    assert payload["exp"] - payload["iat"] == math.floor(ttl_seconds)
    assert payload["exp"] - payload["iat"] <= 1800
    claims = verify_preview_token(S.PREVIEW_SECRET, token, now=issued_at)
    assert claims.exp == datetime.fromtimestamp(payload["exp"], tz=timezone.utc)


def test_exp_window_equal_to_1800_is_accepted_and_1801_rejected():
    """真实密钥签出的 exp-iat = 1800 放行；1801 才 401 PREVIEW_TTL_TOO_LONG。"""
    issued_at = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    page_id = uuid.uuid4()

    def forge(exp: int) -> str:
        payload = {"v": 1, "pid": str(page_id), "org": str(S.ORG_ID),
                   "iat": int(issued_at.timestamp()), "exp": exp}
        body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        signature = _sign(S.PREVIEW_SECRET, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
        return f"{TOKEN_PREFIX}.{body}.{_b64url_encode(signature)}"

    issued_epoch = int(issued_at.timestamp())
    claims = verify_preview_token(S.PREVIEW_SECRET, forge(issued_epoch + 1800), now=issued_at)
    assert (claims.exp - issued_at).total_seconds() == 1800
    with pytest.raises(PreviewTokenError) as too_long:
        verify_preview_token(S.PREVIEW_SECRET, forge(issued_epoch + 1801), now=issued_at)
    assert too_long.value.code == "PREVIEW_TTL_TOO_LONG"
    assert too_long.value.status_code == 401


def test_preview_token_requires_permission(client):
    page = S.create_page(client)
    assert _issue(client, page, token=S.VIEWER).status_code == 403


def test_preview_endpoint_requires_token(client):
    page = S.create_page(client)
    response = client.get(f"/api/site-preview/{page['id']}")
    assert response.status_code == 422


def test_preview_page_is_tenant_scoped_by_token(client, clock):
    """安全：同 page、不同 org 的合法令牌仅 404（org 取自签名载荷）。"""
    page = S.create_page(client)
    token, _ = sign_preview_token(S.PREVIEW_SECRET, page_id=uuid.UUID(page["id"]),
        org_id=S.OTHER_ORG_ID, issued_at=clock(), ttl_seconds=1799)
    preview = _preview(client, page['id'], token)
    assert preview.status_code == 404 and preview.json()["detail"]["code"] == "PAGE_NOT_FOUND"


def test_preview_token_issued_for_other_org_page_is_404(client):
    page = S.create_page(client)
    assert _issue(client, page, token=S.OTHER_ORG_ADMIN).status_code == 404


def test_preview_response_does_not_expose_version(client):
    """预览响应体不得出现内部乐观锁 version；内容来自已发布快照。"""
    page = _published(client, blocks=[S.hero_block("已发布首屏")])
    token = _issue(client, page).json()["token"]
    preview = _preview(client, page['id'], token)
    assert preview.status_code == 200
    body = preview.json()
    assert "version" not in body
    assert set(body) == {"page_id", "site_id", "slug", "title", "summary", "status", "blocks", "is_preview"}
    assert body["status"] == "published"
    assert body["blocks"][0]["payload"]["heading"] == "已发布首屏"
    schema = client.get("/openapi.json").json()["components"]["schemas"]["PreviewPageOut"]
    assert "version" not in schema["properties"]
    detail = client.get(f"/api/site-admin/pages/{page['id']}", headers=S.auth()).json()
    assert detail["version"] == page["version"]
def test_preview_token_is_reusable_within_ttl(client, clock):
    """安全：同一令牌在 TTL 内可多次只读同一已发布页面，不因使用次数失效。"""
    page = _published(client)
    token = _issue(client, page).json()["token"]
    first = _preview(client, page['id'], token)
    assert first.status_code == 200
    clock.advance(seconds=60)
    second = _preview(client, page['id'], token)
    assert second.status_code == 200
    assert second.json() == first.json()


def test_unknown_kid_is_401_not_500(client, clock):
    """未知/退役 kid 必须 401 PREVIEW_SECRET_UNKNOWN，不能因取值抛异常变成 500。"""
    page = _published(client)
    token, _ = sign_preview_token(
        S.PREVIEW_SECRET, page_id=uuid.UUID(page["id"]), org_id=uuid.UUID(page["org_id"]),
        issued_at=clock(), kid="ghost",
    )
    response = _preview(client, page["id"], token)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "PREVIEW_SECRET_UNKNOWN"


def test_preview_key_rotation_uses_active_kid(client):
    """安全：PREVIEW_SECRETS 按 kid 选密钥；切换 active 后旧 kid 令牌 401。"""
    settings = client.app.state.settings
    settings.preview_secrets = {"v2": "new-secret-new-secret-new-secret"}
    settings.preview_active_kid = "v2"
    page = _published(client)
    token = _issue(client, page).json()["token"]
    payload = json.loads(_b64url_decode(token.split(".")[1]))
    assert payload["kid"] == "v2"
    assert _preview(client, page['id'], token).status_code == 200
    old, _ = sign_preview_token(
        "old-secret-old-secret-old-secret",
        page_id=uuid.UUID(page["id"]), org_id=uuid.UUID(page["org_id"]),
        issued_at=datetime.now(timezone.utc),
    )
    rejected = _preview(client, page['id'], old)
    assert rejected.status_code == 401
    assert rejected.json()["detail"]["code"] == "PREVIEW_SECRET_UNKNOWN"


def test_exp_over_1800_is_rejected(clock):
    """AC3：exp-iat=1805 的令牌校验端 401 TTL_TOO_LONG；签发 1801→400，1800→200。"""
    page = {"id": uuid.uuid4(), "org_id": S.ORG_ID}
    token = _forge_token(page, clock(), 1805)
    with pytest.raises(PreviewTokenError) as too_long:
        verify_preview_token(S.PREVIEW_SECRET, token, now=clock(), page_id=page["id"])
    assert (too_long.value.status_code, too_long.value.code) == (401, "PREVIEW_TTL_TOO_LONG")

    with pytest.raises(PreviewTokenError) as signing:
        sign_preview_token(S.PREVIEW_SECRET, page_id=page["id"], org_id=S.ORG_ID, issued_at=clock(), ttl_seconds=1801)
    assert (signing.value.status_code, signing.value.code) == (400, "PREVIEW_TTL_TOO_LONG")

    ok, _ = sign_preview_token(S.PREVIEW_SECRET, page_id=page["id"], org_id=S.ORG_ID, issued_at=clock(), ttl_seconds=1800)
    assert verify_preview_token(S.PREVIEW_SECRET, ok, now=clock()).page_id == page["id"]


def test_preview_rate_limit_is_60_per_page_minute(client):
    """DB 限流以页面为键；同一分钟第 61 次 GET 返回 429。"""
    page = _published(client)
    token = _issue(client, page).json()["token"]
    for _ in range(60):
        assert _preview(client, page["id"], token).status_code == 200
    limited = _preview(client, page["id"], token)
    assert limited.status_code == 429
    assert limited.json()["detail"]["code"] == "PREVIEW_RATE_LIMITED"
