"""离线自检的 pytest 版本：不请求 database 夹具，无需 TEST_DATABASE_URL 即可收集并执行。"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.preview import (
    TOKEN_PREFIX,
    PreviewTokenError,
    _b64url_encode,
    _sign as _sign_hmac,
    parse_ttl_seconds,
    sign_preview_token,
    verify_preview_token,
)
from app.preview import _b64url_decode
from app.policy import PolicyError, enforce, permissions_for
from app.revalidate import RevalidateClient, page_public_path

# 自检用的固定口令串，仅离线演示、不接任何服务
ZELF_CHECK_PHRASE = "offline-selfcheck-secret-0001"
PAGE_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
ORG_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
ISSUED_AT = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
ISSUED_FRACTIONAL = datetime(2026, 1, 1, 0, 0, 0, 900000, tzinfo=timezone.utc)


def _sign(ttl: float = 1799, issued_at: datetime = ISSUED_AT):
    return sign_preview_token(
        ZELF_CHECK_PHRASE,
        page_id=PAGE_ID,
        org_id=ORG_ID,
        issued_at=issued_at,
        ttl_seconds=ttl,
    )


def _decode_body(token: str) -> dict:
    return json.loads(_b64url_decode(token.split(".")[1]))


def _forge(payload: dict) -> str:
    """不经签发接口，直接用真实密钥按协议拼令牌（模拟旧构建/其它签发路径）。"""
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = _sign_hmac(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    return f"{TOKEN_PREFIX}.{body}.{_b64url_encode(signature)}"


def test_offline_sign_verify_roundtrip():
    token, expires_at = _sign(1799)
    claims = verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT)
    assert claims.page_id == PAGE_ID
    assert claims.exp == datetime.fromtimestamp(math.ceil(expires_at.timestamp()), tz=timezone.utc)


def test_offline_payload_binds_tenant_identifier():
    """多租户隔离：org 是签名载荷的一部分（端点据此过滤）；不写 site_id。"""
    token, _ = _sign(1799)
    payload = _decode_body(token)
    assert set(payload) == {"v", "pid", "org", "iat", "exp", "kid"}
    assert payload["org"] == str(ORG_ID) and "sid" not in payload


def test_offline_expired_token_is_rejected():
    token, _ = _sign(1799)
    with pytest.raises(PreviewTokenError) as excinfo:
        verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT + timedelta(seconds=1800))
    assert excinfo.value.code == "PREVIEW_TOKEN_EXPIRED"
    assert excinfo.value.status_code == 401


def test_offline_tampered_signature_is_rejected():
    token, _ = _sign(1799)
    head, body, sig = token.split(".")
    flipped = ("A" if sig[0] != "A" else "B") + sig[1:]
    with pytest.raises(PreviewTokenError) as excinfo:
        verify_preview_token(ZELF_CHECK_PHRASE, f"{head}.{body}.{flipped}", now=ISSUED_AT)
    assert excinfo.value.code == "PREVIEW_TOKEN_INVALID"


def test_offline_forged_over_thirty_minutes_is_rejected():
    """边界：exp-iat = 1800 放行，1801 起必须 401 TOO_LONG。"""
    epoch = int(ISSUED_AT.timestamp())
    for window in (1801, 1802):
        token = _forge({"v": 1, "pid": str(PAGE_ID), "org": str(ORG_ID),  "iat": epoch, "exp": epoch + window})
        with pytest.raises(PreviewTokenError) as excinfo:
            verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT)
        assert excinfo.value.code == "PREVIEW_TTL_TOO_LONG"
    ok = _forge({"v": 1, "pid": str(PAGE_ID), "org": str(ORG_ID),  "iat": epoch, "exp": epoch + 1799})
    assert verify_preview_token(ZELF_CHECK_PHRASE, ok, now=ISSUED_AT).page_id == PAGE_ID


def test_offline_encoded_window_stays_strictly_below_1800():
    token, _ = _sign(1799, ISSUED_FRACTIONAL)
    payload = _decode_body(token)
    assert payload["iat"] == math.ceil(ISSUED_FRACTIONAL.timestamp())
    assert payload["exp"] - payload["iat"] == 1799
    claims = verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_FRACTIONAL)
    assert claims.exp == datetime.fromtimestamp(math.ceil(ISSUED_FRACTIONAL.timestamp()) + 1799, tz=timezone.utc)


def test_offline_fractional_ttl_window_never_reaches_1800():
    """1199.99 与 1799.99 这类小数 ttl：编码窗口 = floor(ttl)，绝不因取整变成 1800 而被自家校验端拒绝。"""
    for ttl in (1799.5, 1799.99):
        token, _ = _sign(ttl, ISSUED_FRACTIONAL)
        payload = _decode_body(token)
        assert payload["exp"] - payload["iat"] == math.floor(ttl)
        assert payload["exp"] - payload["iat"] < 1800
        assert verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_FRACTIONAL).page_id == PAGE_ID


def test_offline_ttl_at_or_over_limit_is_rejected_by_signer():
    for ttl in (1800.9, 1801):
        with pytest.raises(PreviewTokenError) as excinfo:
            _sign(ttl, ISSUED_FRACTIONAL)
        assert excinfo.value.code == "PREVIEW_TTL_TOO_LONG"


@pytest.mark.parametrize("value", [1, 900, 1799, 1800])
def test_offline_ttl_edges_ok(value):
    assert parse_ttl_seconds(value) == value


@pytest.mark.parametrize("value, code", [(1800.1, "PREVIEW_TTL_TOO_LONG"), (1800.9, "PREVIEW_TTL_TOO_LONG"), (0.5, "PREVIEW_TTL_INVALID"), ("abc", "PREVIEW_TTL_INVALID")])
def test_offline_ttl_edges_rejected(value, code):
    with pytest.raises(PreviewTokenError) as excinfo:
        parse_ttl_seconds(value)
    assert excinfo.value.code == code


def test_offline_revalidate_body_and_signature_header():
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        seen["timestamp"] = request.headers.get("X-Revalidate-Timestamp")
        seen["nonce"] = request.headers.get("X-Revalidate-Nonce")
        seen["signature"] = request.headers.get("X-Revalidate-Signature")
        return httpx.Response(200)

    client = RevalidateClient(
        "https://hooks.example.invalid/rebuild",
        ZELF_CHECK_PHRASE,
        transport=httpx.MockTransport(handler),
        clock=lambda: 1765000000.0,
    )
    body = client.build_body([page_public_path("pricing")], 7, "1765000000")
    assert json.loads(body) == {"event": "revalidate_page", "path": "/pages/pricing", "version": 7, "ts": 1765000000}
    outcome = client.send(["/pages/pricing"], 7)
    assert outcome.ok is True and outcome.status_code == 200
    expected = "sha256=" + hmac.new(
        ZELF_CHECK_PHRASE.encode(), f"1765000000.{seen['nonce']}.".encode("ascii") + body, hashlib.sha256
    ).hexdigest()
    assert seen["body"] == body and seen["timestamp"] == "1765000000" and seen["signature"] == expected
    assert len(str(seen["nonce"])) == 32
    assert client.signature(body, timestamp="1", nonce="a" * 32) != client.signature(body, timestamp="1", nonce="b" * 32)


def test_offline_revalidate_target_swap_is_rejected_without_request():
    seen: list[httpx.Request] = []
    client = RevalidateClient(
        "https://hooks.example.invalid/rebuild",
        ZELF_CHECK_PHRASE,
        transport=httpx.MockTransport(lambda request: seen.append(request) or httpx.Response(200)),
    )
    client._url = "https://10.0.0.5/rebuild"
    outcome = client.send(["/pages/pricing"], 7)
    assert outcome.ok is False and "revalidate target rejected" in outcome.error
    assert seen == []


def test_offline_revalidate_redirect_is_not_followed():
    client = RevalidateClient(
        "https://hooks.example.invalid/rebuild",
        ZELF_CHECK_PHRASE,
        transport=httpx.MockTransport(lambda request: httpx.Response(302, headers={"Location": "https://evil.invalid/x"})),
    )
    outcome = client.send(["/pages/pricing"], 7)
    assert outcome.ok is False and "redirect" in outcome.error


def test_offline_revalidate_server_error_is_not_ok():
    client = RevalidateClient(
        "https://hooks.example.invalid/rebuild",
        ZELF_CHECK_PHRASE,
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
    )
    outcome = client.send(["/pages/pricing"], 7)
    assert outcome.ok is False and outcome.status_code == 500


def test_offline_revalidate_connection_error_is_not_ok():
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    client = RevalidateClient("https://hooks.example.invalid/rebuild", ZELF_CHECK_PHRASE, transport=httpx.MockTransport(boom))
    outcome = client.send(["/pages/pricing"], 7)
    assert outcome.ok is False and outcome.status_code is None


def test_offline_selfcheck_script_reports_all_checks_passing():
    """直接跑 scripts/offline_selfcheck.py（子进程、无 TEST_DATABASE_URL），必须打印 PASS n checks 且退出码 0。"""
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if key != "TEST_DATABASE_URL"}
    env["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [sys.executable, str(root / "scripts" / "offline_selfcheck.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=root,
        env=env,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    lines = completed.stdout.strip().splitlines()
    assert "[FAIL]" not in completed.stdout
    assert lines[-2] == "[offline-selfcheck] PASS 22 checks"
    assert lines[-1] == "OFFLINE_SELFCHECK_EXIT=0"


def test_offline_conflict_type_separates_version_and_state():
    """离线锁死：先状态后版本——draft + 陈旧版本报 state，in_review + 陈旧版本报 version。"""
    admin = permissions_for(["site.admin"])
    with pytest.raises(PolicyError) as stale:
        enforce("approve", "draft", current_version=7, expected_version=6, permissions=admin)
    assert stale.value.code == "INVALID_STATE"
    assert stale.value.as_detail()["conflict_type"] == "state"
    with pytest.raises(PolicyError) as version:
        enforce("approve", "in_review", current_version=7, expected_version=6, permissions=admin)
    assert version.value.code == "VERSION_CONFLICT"
    assert version.value.as_detail()["conflict_type"] == "version"
    with pytest.raises(PolicyError) as state:
        enforce("approve", "draft", current_version=7, expected_version=7, permissions=admin)
    assert state.value.code == "INVALID_STATE"
    assert state.value.as_detail()["conflict_type"] == "state"


def test_offline_old_iat_is_still_valid():
    """只由 exp 决定有效期（离线）：iat 早于校验方 600 秒、尚未过期即放行，剩余 300 秒。"""
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    payload = {
        "v": 1,
        "pid": str(PAGE_ID),
        "org": str(ORG_ID),
        
        "iat": int(now.timestamp()) - 600,
        "exp": int(now.timestamp()) + 300,
    }
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = _sign_hmac(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    claims = verify_preview_token(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}.{_b64url_encode(signature)}", now=now)
    assert claims.exp - now == timedelta(seconds=300)


def test_offline_token_scope_is_bound_to_page():
    """第 6 道判定（离线）：同一令牌换页面校验即 401 SCOPE_MISMATCH，不依赖数据库。"""
    token, _ = _sign(1799)
    other = uuid.UUID("44444444-4444-4444-8444-444444444444")
    with pytest.raises(PreviewTokenError) as excinfo:
        verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT, page_id=other)
    assert excinfo.value.code == "PREVIEW_TOKEN_SCOPE_MISMATCH"
    assert excinfo.value.status_code == 401
    assert verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT, page_id=PAGE_ID).page_id == PAGE_ID


def test_offline_future_iat_is_rejected():
    """第 4 道判定（离线）：超前容差 5 秒；now+6 即 401 NOT_YET_VALID，now+5 放行。"""
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    base = {"v": 1, "pid": str(PAGE_ID), "org": str(ORG_ID), "ver": 1}
    token = _forge({**base, "iat": int(now.timestamp()) + 6, "exp": int(now.timestamp()) + 6 + 1799})
    with pytest.raises(PreviewTokenError) as excinfo:
        verify_preview_token(ZELF_CHECK_PHRASE, token, now=now)
    assert excinfo.value.code == "PREVIEW_TOKEN_NOT_YET_VALID"
    assert excinfo.value.status_code == 401
    inside = _forge({**base, "iat": int(now.timestamp()) + 5, "exp": int(now.timestamp()) + 5 + 1799})
    assert verify_preview_token(ZELF_CHECK_PHRASE, inside, now=now).exp - now == timedelta(seconds=1804)
