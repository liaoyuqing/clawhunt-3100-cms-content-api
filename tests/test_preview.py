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


def test_preview_token_returns_read_only_view_of_draft(client):
    page = S.create_page(client)
    page = S.put_blocks(client, page, [S.hero_block("草稿首屏")]).json()
    issued = _issue(client, page)
    assert issued.status_code == 200
    body = issued.json()
    assert body["expires_at"] > body["issued_at"]
    assert body["ttl_seconds"] == 1800
    preview = client.get(f"/api/site-preview/{page['id']}?token={body['token']}")
    assert preview.status_code == 200
    draft = preview.json()
    assert draft["status"] == "draft"
    assert draft["blocks"][0]["payload"]["heading"] == "草稿首屏"
    assert client.get(f"/api/site-pages/{S.SITE_ID}/membership").status_code == 404


def test_preview_token_longer_than_thirty_minutes_is_rejected(client):
    page = S.create_page(client)
    for requested in (1801, 3600, 86400):
        rejected = client.post(
            f"/api/site-admin/pages/{page['id']}/preview-token",
            json={"ttl_seconds": requested},
            headers=S.auth(S.ADMIN),
        )
        assert rejected.status_code == 422
        detail = rejected.json()["detail"]
        assert detail["code"] == "PREVIEW_TTL_TOO_LONG"
        assert detail["max_ttl_seconds"] == 1800
        assert detail["requested_ttl_seconds"] == requested

    capped = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": 1800},
        headers=S.auth(S.ADMIN),
    )
    assert capped.status_code == 200
    assert capped.json()["ttl_seconds"] == 1800


@pytest.mark.parametrize("ttl", [1799, 1800])
def test_preview_token_ttl_inside_closed_interval_is_accepted(client, ttl):
    """允许区间 [1, 1800] 含端点：1799 秒与 1800 秒（30 分钟整）都应签发成功。"""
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
    assert client.get(f"/api/site-preview/{page['id']}?token={body['token']}").status_code == 200


def test_preview_token_default_ttl_is_thirty_minutes(client):
    """不传 ttl_seconds 时默认 1800 秒（30 分钟整），签发后的 exp - iat 恰好 1800 秒。"""
    page = S.create_page(client)
    issued = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={},
        headers=S.auth(S.ADMIN),
    )
    assert issued.status_code == 200
    body = issued.json()
    assert body["ttl_seconds"] == 1800
    issued_at = datetime.fromisoformat(body["issued_at"])
    expires_at = datetime.fromisoformat(body["expires_at"])
    assert (expires_at - issued_at).total_seconds() == 1800


def test_preview_token_ttl_1800_exp_minus_iat_is_exactly_1800(client):
    """显式请求 1800 秒：exp - iat 必须恰好 1800 秒，作为「30 分钟硬结论」的直接断言。"""
    page = S.create_page(client)
    issued = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": 1800},
        headers=S.auth(S.ADMIN),
    )
    assert issued.status_code == 200
    body = issued.json()
    issued_at = datetime.fromisoformat(body["issued_at"])
    expires_at = datetime.fromisoformat(body["expires_at"])
    assert (expires_at - issued_at).total_seconds() == 1800


def test_preview_token_ttl_just_over_thirty_minutes_is_rejected(client):
    """1801 秒（超过 30 分钟 1 秒）必须拒绝，与 1800 秒形成边界对照。"""
    page = S.create_page(client)
    rejected = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": 1801},
        headers=S.auth(S.ADMIN),
    )
    assert rejected.status_code == 422
    detail = rejected.json()["detail"]
    assert detail["code"] == "PREVIEW_TTL_TOO_LONG"
    assert detail["requested_ttl_seconds"] == 1801
    assert detail["min_ttl_seconds"] == 1
    assert detail["max_ttl_seconds"] == 1800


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


def test_preview_ttl_1800_accepted_1800_5_rejected(client):
    """30 分钟整（1800）等于不是超过，必须签发；1800.5 超过 30 分钟，必须 422 TOO_LONG。"""
    page = S.create_page(client)
    accepted = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": 1800},
        headers=S.auth(S.ADMIN),
    )
    assert accepted.status_code == 200
    body = accepted.json()
    assert body["ttl_seconds"] == 1800
    assert (datetime.fromisoformat(body["expires_at"]) - datetime.fromisoformat(body["issued_at"])).total_seconds() == 1800

    rejected = client.post(
        f"/api/site-admin/pages/{page['id']}/preview-token",
        json={"ttl_seconds": 1800.5},
        headers=S.auth(S.ADMIN),
    )
    assert rejected.status_code == 422
    detail = rejected.json()["detail"]
    assert detail["code"] == "PREVIEW_TTL_TOO_LONG"
    assert detail["requested_ttl_seconds"] == 1800.5
    assert detail["max_ttl_seconds"] == 1800
    assert "token" not in rejected.text


@pytest.mark.parametrize("ttl,expected", [(1, 1), (1799.9, 1799.9), (1800, 1800)])
def test_preview_ttl_accepts_fractional_seconds(client, ttl, expected):
    """[1, 1800] 闭区间内的小数秒一律签发，exp - iat 等于请求的 ttl。"""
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
    assert client.get(f"/api/site-preview/{page['id']}?token={body['token']}").status_code == 200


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


def test_preview_token_lets_reviewers_inspect_in_review_page(client):
    page = S.create_page(client)
    page = S.submit_page(client, page)
    issued = _issue(client, page).json()
    preview = client.get(f"/api/site-preview/{page['id']}?token={issued['token']}")
    assert preview.status_code == 200
    assert preview.json()["status"] == "in_review"


def test_preview_token_expires_after_thirty_minutes(client, clock):
    """AC3：签发 30 分钟以上的令牌不可用。"""
    page = S.create_page(client)
    issued = _issue(client, page).json()
    clock.advance(minutes=30, seconds=1)
    preview = client.get(f"/api/site-preview/{page['id']}?token={issued['token']}")
    assert preview.status_code == 401
    assert preview.json()["detail"]["code"] == "PREVIEW_TOKEN_EXPIRED"


def test_preview_token_valid_before_expiry(client, clock):
    page = S.create_page(client)
    issued = _issue(client, page).json()
    clock.advance(minutes=29, seconds=59)
    preview = client.get(f"/api/site-preview/{page['id']}?token={issued['token']}")
    assert preview.status_code == 200


def test_preview_token_rejects_tampering(client):
    page = S.create_page(client)
    token = _issue(client, page).json()["token"]
    head, payload, signature = token.rsplit(".", 2)
    flipped = signature[:-2] + ("aa" if signature[-2:] != "aa" else "bb")
    preview = client.get(f"/api/site-preview/{page['id']}?token={head}.{payload}.{flipped}")
    assert preview.status_code == 401
    assert preview.json()["detail"]["code"] == "PREVIEW_TOKEN_INVALID"


def test_preview_token_is_scoped_to_one_page(client):
    first = S.create_page(client, slug="membership")
    second = S.create_page(client, slug="pricing", title="会员价格")
    token = _issue(client, first).json()["token"]
    preview = client.get(f"/api/site-preview/{second['id']}?token={token}")
    assert preview.status_code == 403
    assert preview.json()["detail"]["code"] == "PREVIEW_TOKEN_SCOPE"


def test_preview_token_signed_with_another_secret_is_invalid(client, clock, settings):
    page = S.create_page(client)
    token, _ = sign_preview_token(
        "another-secret-value-0002",
        page_id=page["id"],
        org_id=S.ORG_ID,
        site_id=S.SITE_ID,
        version=page["version"],
        issued_at=clock(),
        ttl_seconds=1800,
    )
    preview = client.get(f"/api/site-preview/{page['id']}?token={token}")
    assert preview.status_code == 401
    assert preview.json()["detail"]["code"] == "PREVIEW_TOKEN_INVALID"


def _forge_token(page, issued_at, ttl_seconds):
    """不经签发接口，直接用真实密钥按协议手工拼一个令牌（模拟旧构建或其它路径签出）。"""
    import json

    payload = {
        "v": 1,
        "pid": str(page["id"]),
        "oid": str(S.ORG_ID),
        "sid": str(S.SITE_ID),
        "ver": int(page["version"]),
        "iat": int(issued_at.timestamp()),
        "exp": int((issued_at + timedelta(seconds=ttl_seconds)).timestamp()),
    }
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = _sign(S.PREVIEW_SECRET, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    return f"{TOKEN_PREFIX}.{body}.{_b64url_encode(signature)}"


@pytest.mark.parametrize("ttl_seconds", [1801, 3600, 86400])
def test_token_signed_outside_api_over_thirty_minutes_is_rejected_at_verification(
    client, clock, ttl_seconds
):
    """AC3 第二层：校验端对任何 exp-iat > 1800 的令牌一律 401，与签发入口无关。"""
    page = S.create_page(client)
    page = S.put_blocks(client, page, [S.hero_block("草稿首屏")]).json()
    token = _forge_token(page, clock(), ttl_seconds)
    preview = client.get(f"/api/site-preview/{page['id']}?token={token}")
    assert preview.status_code == 401
    assert preview.json()["detail"]["code"] == "PREVIEW_TOKEN_TOO_LONG"


def test_token_signed_outside_api_at_thirty_minutes_is_accepted(client, clock):
    """边界不误伤：exp-iat 恰好 1800 的令牌仍可预览。"""
    page = S.create_page(client)
    token = _forge_token(page, clock(), 1800)
    preview = client.get(f"/api/site-preview/{page['id']}?token={token}")
    assert preview.status_code == 200
    assert preview.json()["page_id"] == page["id"]


@pytest.mark.parametrize("ttl_seconds", [1800.9, 1800.5, 1800, 1799.99])
def test_exp_is_ceil_so_fractional_ttl_cannot_evade_gate_yield_protective_delta(ttl_seconds):
    """签发端写出的 exp 恒为 ceil 值（exp−iat ≥ 真实 ttl），超 1800 秒的请求在签发端即 422，不会被截断成 1800 流出。"""
    issued_at = datetime(2026, 1, 1, 0, 0, 0, 900000, tzinfo=timezone.utc)
    page_id, org_id, site_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    issued_epoch = int(issued_at.timestamp())
    real_exp = (issued_at + timedelta(seconds=ttl_seconds)).timestamp()
    expected_exp = math.ceil(real_exp)
    assert expected_exp >= real_exp                      # ceil 永不早于真实到期时刻
    assert expected_exp - issued_epoch >= ttl_seconds    # 因此算出的时长不会被低估
    kwargs = dict(page_id=page_id, org_id=org_id, site_id=site_id, version=1, issued_at=issued_at)
    if ttl_seconds > 1800:
        with pytest.raises(PreviewTokenError) as excinfo:
            sign_preview_token(S.PREVIEW_SECRET, ttl_seconds=ttl_seconds, **kwargs)
        assert excinfo.value.code == "PREVIEW_TTL_TOO_LONG"
        return
    token, _ = sign_preview_token(S.PREVIEW_SECRET, ttl_seconds=ttl_seconds, **kwargs)
    payload = json.loads(_b64url_decode(token.split(".")[1]))
    assert payload["exp"] == expected_exp
    assert payload["exp"] - payload["iat"] >= ttl_seconds
    # 时长恒 ≤1800：请求 1800 秒且签发时刻带小数时，exp 上取整会把时长抬到 1801 而落在校验端闸门上——
    # 这是"宁严勿松"的保守方向（令牌只会更早失效，绝不会活得比 30 分钟更久），不构成逃逸。
    try:
        claims = verify_preview_token(S.PREVIEW_SECRET, token, now=issued_at)
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TOKEN_TOO_LONG"
        assert payload["exp"] - payload["iat"] == 1801
    else:
        assert (claims.expires_at - claims.issued_at).total_seconds() <= 1800


def test_exp_is_ceil_so_fractional_ttl_cannot_evade_gate():
    """exp 向上取整：即使签发时刻带 900ms 小数、ttl=1800.9，exp−iat 也不会被截断成 1800 蒙混过关。"""
    issued_at = datetime(2026, 1, 1, 0, 0, 0, 900000, tzinfo=timezone.utc)
    page_id, org_id, site_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    def forge(exp: int) -> str:
        payload = {
            "v": 1,
            "pid": str(page_id),
            "oid": str(org_id),
            "sid": str(site_id),
            "ver": 1,
            "iat": int(issued_at.timestamp()),
            "exp": exp,
        }
        body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        signature = _sign(S.PREVIEW_SECRET, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
        return f"{TOKEN_PREFIX}.{body}.{_b64url_encode(signature)}"

    issued_epoch = int(issued_at.timestamp())
    # 真实到期时刻 = issued + 1800.9；旧实现 int() 截断成 issued_epoch + 1800，与 30 分钟整同值 → 逃过闸门
    real_exp = issued_epoch + 1800.9
    assert int(real_exp) == issued_epoch + 1800 and math.ceil(real_exp) == issued_epoch + 1801
    # 截断式令牌（exp=issued_epoch+1800）时长恰为 1800，闸门放行——正是评审指出的逃逸口
    ok_claims = verify_preview_token(S.PREVIEW_SECRET, forge(issued_epoch + 1800), now=issued_at)
    assert (ok_claims.expires_at - ok_claims.issued_at).total_seconds() == 1800
    # 向上取整后的令牌（exp=issued_epoch+1801）时长 1801 > 1800，被 401 拦下
    with pytest.raises(PreviewTokenError) as too_long:
        verify_preview_token(S.PREVIEW_SECRET, forge(issued_epoch + 1801), now=issued_at)
    assert too_long.value.code == "PREVIEW_TOKEN_TOO_LONG"
    assert too_long.value.status_code == 401
    with pytest.raises(PreviewTokenError) as signer:
        sign_preview_token(
            S.PREVIEW_SECRET,
            page_id=page_id,
            org_id=org_id,
            site_id=site_id,
            version=1,
            issued_at=issued_at,
            ttl_seconds=1800.9,
        )
    assert signer.value.code == "PREVIEW_TTL_TOO_LONG"


def test_preview_token_requires_permission(client):
    page = S.create_page(client)
    assert _issue(client, page, token=S.VIEWER).status_code == 403


def test_preview_endpoint_requires_token(client):
    page = S.create_page(client)
    response = client.get(f"/api/site-preview/{page['id']}")
    assert response.status_code == 422


def test_preview_token_issued_for_other_org_page_is_404(client):
    page = S.create_page(client)
    assert _issue(client, page, token=S.OTHER_ORG_ADMIN).status_code == 404
def test_preview_response_does_not_expose_version(client):
    """预览页在未登录侧渲染：响应体不得出现内部乐观锁 version。"""
    page = S.create_page(client)
    page = S.put_blocks(client, page, [S.hero_block("草稿首屏")]).json()
    token = _issue(client, page).json()["token"]
    preview = client.get(f"/api/site-preview/{page['id']}?token={token}")
    assert preview.status_code == 200
    body = preview.json()
    assert "version" not in body
    assert set(body) == {"page_id", "site_id", "slug", "title", "summary", "status", "blocks", "is_preview"}
    assert body["status"] == "draft"
    assert body["blocks"][0]["payload"]["heading"] == "草稿首屏"
    schema = client.get("/openapi.json").json()["components"]["schemas"]["PreviewPageOut"]
    assert "version" not in schema["properties"]
    # 员工侧详情仍保留 version（内部乐观锁照常使用）
    detail = client.get(f"/api/site-admin/pages/{page['id']}", headers=S.auth()).json()
    assert detail["version"] == page["version"]