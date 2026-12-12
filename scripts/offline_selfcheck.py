"""离线自检：纯函数/进程内路径，不连数据库、不建 app、不访问网络。

用法：python scripts/offline_selfcheck.py
退出码：0 = 全部通过；1 = 有断言失败。
覆盖：预览令牌 签发→校验 往返（过期 / 篡改 / 严格小于 1800 秒的独占边界 / iat 与 exp 同步向上取整 /
      iat 超前 5 秒容差）、ttl 边界解析、
      revalidate 请求体 JSON 与 sha256= 签名头（httpx.MockTransport，进程内）、
      工作流纯策略（app/policy.py：状态机 / 乐观锁 / 回滚目标 / 跨组织 / 权限矩阵 / 令牌窗口 / 两类 409 的
      conflict_type 与判定顺序）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.preview import (  # noqa: E402
    TOKEN_PREFIX,
    PreviewTokenError,
    _b64url_encode,
    _sign,
    parse_ttl_seconds,
    sign_preview_token,
    verify_preview_token,
)
from app.policy import PolicyError, check_org, check_preview_window, check_rollback_target, check_transition  # noqa: E402
from app.policy import check_version, enforce, next_published_version, next_status, permissions_for  # noqa: E402
from app.revalidate import RevalidateClient, page_public_path  # noqa: E402

# 自检用的固定口令串，仅离线演示、不接任何服务
ZELF_CHECK_PHRASE = "offline-selfcheck-secret-0001"
PAGE_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
ORG_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
ISSUED_AT = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
# 签发时刻带 900ms 小数：用于验证 exp 取整后 exp−iat 只会 ≥ 真实 ttl，不会被低估
ISSUED_AT_FRACTIONAL = datetime(2026, 1, 1, 0, 0, 0, 900000, tzinfo=timezone.utc)
FAILED: list[str] = []


def check(name: str, fn) -> None:
    try:
        fn()
    except AssertionError as exc:
        FAILED.append(name)
        print(f"[FAIL] {name}: {exc}")
    else:
        print(f"[PASS] {name}")


def sign(ttl=1799):
    return sign_preview_token(
        ZELF_CHECK_PHRASE,
        page_id=PAGE_ID,
        org_id=ORG_ID,
        issued_at=ISSUED_AT,
        ttl_seconds=ttl,
    )


def roundtrip():
    token, expires_at = sign(1799)
    claims = verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT)
    assert claims.page_id == PAGE_ID
    assert claims.exp == datetime.fromtimestamp(math.ceil(expires_at.timestamp()), tz=timezone.utc)


def expired():
    token, _ = sign(1799)
    try:
        verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT + timedelta(seconds=1800))
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TOKEN_EXPIRED" and exc.status_code == 401
    else:
        raise AssertionError("过期令牌未被拒绝")


def tampered():
    token, _ = sign(1799)
    head, body, sig = token.split(".")
    flipped = ("A" if sig[0] != "A" else "B") + sig[1:]
    try:
        verify_preview_token(ZELF_CHECK_PHRASE, f"{head}.{body}.{flipped}", now=ISSUED_AT)
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TOKEN_INVALID"
    else:
        raise AssertionError("篡改签名未被拒绝")


def scope_mismatch():
    # 第 6 道：令牌只对签发时绑定的 page_id 有效；同页放行、跨页 401 SCOPE_MISMATCH
    token, _ = sign(1799)
    other = uuid.UUID("44444444-4444-4444-8444-444444444444")
    try:
        verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT, page_id=other)
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TOKEN_SCOPE_MISMATCH" and exc.status_code == 401
    else:
        raise AssertionError("跨页预览令牌未被拒绝")
    claims = verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT, page_id=PAGE_ID)
    assert claims.page_id == PAGE_ID


def too_long_forged():
    # 绕过签发端：手写 iat/exp 的 payload，直接用真实密钥签名，验证端只做时长闸门。
    # 1800 秒（30 分钟整）允许；1801 秒起才拒（> 30 分钟）。
    payload = {"v": 1, "pid": str(PAGE_ID), "org": str(ORG_ID),
               "iat": int(ISSUED_AT.timestamp()), "exp": int(ISSUED_AT.timestamp()) + 1800}
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _sign(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    assert verify_preview_token(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}.{_b64url_encode(sig)}", now=ISSUED_AT).page_id == PAGE_ID
    payload["exp"] = int(ISSUED_AT.timestamp()) + 1801
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _sign(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    try:
        verify_preview_token(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}.{_b64url_encode(sig)}", now=ISSUED_AT)
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TTL_TOO_LONG"
    else:
        raise AssertionError("1801 秒令牌未被拒绝")


def old_iat_still_valid():
    # 只由 exp 决定有效期：iat 落后 600 秒不拒，剩余寿命 = exp - now = 300 秒
    payload = {"v": 1, "pid": str(PAGE_ID), "org": str(ORG_ID), 
               "iat": int(ISSUED_AT.timestamp()) - 600, "exp": int(ISSUED_AT.timestamp()) + 300}
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _sign(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    claims = verify_preview_token(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}.{_b64url_encode(sig)}", now=ISSUED_AT)
    assert claims.exp - ISSUED_AT == timedelta(seconds=300)


def future_iat():
    # 第 4 道判定：iat 超前容差只有 5 秒；iat = now+6 立即拒，iat = now+5 在容差内放行。
    payload = {"v": 1, "pid": str(PAGE_ID), "org": str(ORG_ID), 
               "iat": int(ISSUED_AT.timestamp()) + 6, "exp": int(ISSUED_AT.timestamp()) + 6 + 1799}
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _sign(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    try:
        verify_preview_token(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}.{_b64url_encode(sig)}", now=ISSUED_AT)
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TOKEN_NOT_YET_VALID"
    else:
        raise AssertionError("iat 晚于当前 6 秒的令牌未被拒绝")
    payload["iat"] = int(ISSUED_AT.timestamp()) + 5
    payload["exp"] = int(ISSUED_AT.timestamp()) + 5 + 1799
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _sign(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    assert verify_preview_token(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}.{_b64url_encode(sig)}", now=ISSUED_AT).page_id == PAGE_ID


def skew_within_tolerance():
    # 容差不误伤：iat 早于 now 120 秒、exp = iat + 1799，四道判定全部通过
    token, _ = sign_preview_token(
        ZELF_CHECK_PHRASE,
        page_id=PAGE_ID,
        org_id=ORG_ID,
        issued_at=ISSUED_AT - timedelta(seconds=120),
        ttl_seconds=1799,
    )
    claims = verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT)
    assert claims.exp == datetime.fromtimestamp(math.ceil((ISSUED_AT - timedelta(seconds=120)).timestamp()) + 1799, tz=timezone.utc)


def exp_is_ceil():
    # iat 与 exp 都向上取整：签发时刻带 900ms 时，1799 秒的令牌编码出的窗口仍是 1799，
    # 必须被自己的校验端放行；而签发端对 1800 秒及以上的请求一律拒绝。
    token, expires_at = sign_preview_token(
        ZELF_CHECK_PHRASE,
        page_id=PAGE_ID,
        org_id=ORG_ID,
        issued_at=ISSUED_AT_FRACTIONAL,
        ttl_seconds=1799,
    )
    verifier_claims = verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT_FRACTIONAL)
    assert verifier_claims.exp == datetime.fromtimestamp(math.ceil(expires_at.timestamp()), tz=timezone.utc)
    issued_epoch = math.ceil(ISSUED_AT_FRACTIONAL.timestamp())
    payload = {"v": 1, "pid": str(PAGE_ID), "org": str(ORG_ID),
               "iat": issued_epoch, "exp": issued_epoch + 1799}
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _sign(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    truncated = f"{TOKEN_PREFIX}.{body}.{_b64url_encode(sig)}"
    # 1800 秒窗口放行；1801 秒窗口被 401 拦下（闸门语义 = 编码窗口 > 30 分钟才拒）
    assert verify_preview_token(ZELF_CHECK_PHRASE, truncated, now=ISSUED_AT_FRACTIONAL).page_id == PAGE_ID
    payload["exp"] = issued_epoch + 1801
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _sign(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    try:
        verify_preview_token(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}.{_b64url_encode(sig)}", now=ISSUED_AT_FRACTIONAL)
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TTL_TOO_LONG"
    else:
        raise AssertionError("ceil 后的 1801 秒令牌未被拦下")
    sign_preview_token(
        ZELF_CHECK_PHRASE, page_id=PAGE_ID, org_id=ORG_ID, 
        issued_at=ISSUED_AT_FRACTIONAL, ttl_seconds=1800,
    )
    try:
        sign_preview_token(
            ZELF_CHECK_PHRASE, page_id=PAGE_ID, org_id=ORG_ID, 
            issued_at=ISSUED_AT_FRACTIONAL, ttl_seconds=1801,
        )
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TTL_TOO_LONG"
    else:
        raise AssertionError("签发端未拒绝 1801 秒")


def ttl_edges():
    assert parse_ttl_seconds(1) == 1
    assert parse_ttl_seconds(1799) == 1799
    assert parse_ttl_seconds(1800) == 1800
    for value, code in ((1800.1, "PREVIEW_TTL_TOO_LONG"), (1800.9, "PREVIEW_TTL_TOO_LONG"), (0.5, "PREVIEW_TTL_INVALID"), ("abc", "PREVIEW_TTL_INVALID")):
        try:
            parse_ttl_seconds(value)
        except PreviewTokenError as exc:
            assert exc.code == code, (value, exc.code)
        else:
            raise AssertionError(f"{value!r} 未被拒绝")


def revalidate_body_and_header():
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        seen["timestamp"] = request.headers.get("X-Revalidate-Timestamp", "")
        seen["nonce"] = request.headers.get("X-Revalidate-Nonce", "")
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
    assert client.signature(body, timestamp="1765000000", nonce="a" * 32) != client.signature(
        body, timestamp="1765000000", nonce="b" * 32
    )
    outcome = client.send(["/pages/pricing"], 7)
    assert outcome.ok and outcome.status_code == 200
    assert seen["body"] == body and seen["timestamp"] == "1765000000"
    expected = "sha256=" + hmac.new(
        ZELF_CHECK_PHRASE.encode(), f"1765000000.{seen['nonce']}.".encode("ascii") + body, hashlib.sha256
    ).hexdigest()
    assert seen["signature"] == expected


def revalidate_target_rejected():
    """发送期二次校验：运行期把目标改成 http 或内网 IP → 直接拒发，transport 不收到请求。"""
    seen: list[httpx.Request] = []
    client = RevalidateClient(
        "https://hooks.example.invalid/rebuild",
        ZELF_CHECK_PHRASE,
        transport=httpx.MockTransport(lambda request: seen.append(request) or httpx.Response(200)),
    )
    for target in ("http://hooks.example.invalid/rebuild", "https://169.254.169.254/rebuild"):
        client._url = target
        outcome = client.send(["/pages/pricing"], 7)
        assert outcome.ok is False and "revalidate target rejected" in outcome.error, outcome
    assert seen == []


def revalidate_redirect_rejected():
    client = RevalidateClient(
        "https://hooks.example.invalid/rebuild",
        ZELF_CHECK_PHRASE,
        transport=httpx.MockTransport(lambda request: httpx.Response(307, headers={"Location": "https://evil.invalid/x"})),
    )
    outcome = client.send(["/pages/pricing"], 7)
    assert outcome.ok is False and outcome.status_code == 307 and "redirect" in outcome.error


def revalidate_failure():
    client = RevalidateClient(
        "https://hooks.example.invalid/rebuild",
        ZELF_CHECK_PHRASE,
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
    )
    outcome = client.send(["/pages/pricing"], 7)
    assert outcome.ok is False and outcome.status_code == 500


def workflow_transitions():
    state = "draft"
    for action, expected in (("submit", "in_review"), ("approve", "published"), ("rollback", "draft")):
        check_transition(action, state)
        state = next_status(action)
        assert state == expected, (action, state)


def workflow_illegal_transition():
    for action, state in (("approve", "draft"), ("submit", "published"), ("archive", "archived")):
        try:
            check_transition(action, state)
        except PolicyError as exc:
            assert (exc.status_code, exc.code) == (409, "INVALID_STATE"), (action, state, exc.code)
        else:
            raise AssertionError(f"{action} 在 {state} 上未被拒绝")


def workflow_optimistic_lock():
    check_version(7, 7)
    try:
        check_version(7, 6)
    except PolicyError as exc:
        assert (exc.status_code, exc.code) == (409, "VERSION_CONFLICT")
        assert exc.as_detail()["current_version"] == 7 and exc.as_detail()["expected_version"] == 6
    else:
        raise AssertionError("落后 version 未被拒绝")
    assert next_published_version(7) == 8


def workflow_rollback_target():
    check_rollback_target(4, [7, 4])
    try:
        check_rollback_target(5, [7, 4])
    except PolicyError as exc:
        assert (exc.status_code, exc.code) == (404, "REVISION_NOT_FOUND")
        assert exc.as_detail()["published_versions"] == [4, 7]
    else:
        raise AssertionError("未发布版本被允许回滚")


def workflow_cross_org():
    try:
        check_org(uuid.uuid4(), ORG_ID)
    except PolicyError as exc:
        assert (exc.status_code, exc.code) == (404, "PAGE_NOT_FOUND")
    else:
        raise AssertionError("跨组织未被当作 404")
    check_org(ORG_ID, ORG_ID)


def workflow_permissions():
    editor = permissions_for(["site.editor"])
    publisher = permissions_for(["site.publisher"])
    assert "content.submit" in editor and "content.publish" not in editor
    assert "content.publish" in publisher and "content.submit" not in publisher
    assert permissions_for(["site.viewer"]) == frozenset({"content.read"})


def workflow_preview_window():
    for ttl in (1, 900, 1799, 1800):
        assert check_preview_window(ttl) == float(ttl)
    for ttl, code in ((1800.5, "PREVIEW_TTL_TOO_LONG"), (1801, "PREVIEW_TTL_TOO_LONG"), (0.5, "PREVIEW_TTL_INVALID")):
        try:
            check_preview_window(ttl)
        except PolicyError as exc:
            assert exc.code == code, (ttl, exc.code)
        else:
            raise AssertionError(f"ttl={ttl} 未被拒绝")


def workflow_conflict_type():
    """两类 409 靠 conflict_type 区分，且先状态后版本：状态不允许时不暴露版本冲突。"""
    admin = permissions_for(["site.admin"])
    try:
        enforce("approve", "draft", current_version=7, expected_version=6, permissions=admin)
    except PolicyError as exc:
        assert (exc.code, exc.as_detail()["conflict_type"]) == ("INVALID_STATE", "state")
    else:
        raise AssertionError("陈旧版本 + 草稿状态未被拒绝")
    try:
        enforce("approve", "in_review", current_version=7, expected_version=6, permissions=admin)
    except PolicyError as exc:
        assert (exc.code, exc.as_detail()["conflict_type"]) == ("VERSION_CONFLICT", "version")
    else:
        raise AssertionError("陈旧版本未被拒绝")
    try:
        enforce("approve", "draft", current_version=7, expected_version=7, permissions=admin)
    except PolicyError as exc:
        assert (exc.code, exc.as_detail()["conflict_type"]) == ("INVALID_STATE", "state")
    else:
        raise AssertionError("draft 直接审核通过未被拒绝")


def main() -> int:
    checks = [
        ("preview token sign -> verify roundtrip (exp-iat=1799)", roundtrip),
        ("expired token -> PREVIEW_TOKEN_EXPIRED", expired),
        ("tampered signature -> PREVIEW_TOKEN_INVALID", tampered),
        ("token scope: page A token on page B -> PREVIEW_TOKEN_SCOPE_MISMATCH", scope_mismatch),
        ("forged 1800s token accepted, 1801s -> PREVIEW_TTL_TOO_LONG", too_long_forged),
        ("iat and exp both ceil: 1799s window at fractional second passes", exp_is_ceil),
        ("old iat (now-600s) still valid: expiry only from exp -> accepted", old_iat_still_valid),
        ("future iat: now+6s rejected, now+5s accepted (5s skew)", future_iat),
        ("older iat (-120s) accepted, remaining window 1679s", skew_within_tolerance),
        ("parse_ttl_seconds edges: 1 / 1799 / 1800 / 1800.9 / 0.5 / 'abc'", ttl_edges),
        ("revalidate body JSON + ts/nonce-bound sha256= signature", revalidate_body_and_header),
        ("revalidate runtime target swap -> rejected, no request", revalidate_target_rejected),
        ("revalidate 307 -> redirect rejected", revalidate_redirect_rejected),
        ("revalidate 500 -> DeliveryOutcome.ok=False", revalidate_failure),
        ("workflow policy: draft -> in_review -> published -> rollback", workflow_transitions),
        ("workflow policy: illegal transitions -> 409 INVALID_STATE", workflow_illegal_transition),
        ("workflow policy: stale version -> 409 VERSION_CONFLICT", workflow_optimistic_lock),
        ("workflow policy: 409 conflict_type state first, then version", workflow_conflict_type),
        ("workflow policy: rollback to unpublished -> 404 REVISION_NOT_FOUND", workflow_rollback_target),
        ("workflow policy: cross-org page -> 404 PAGE_NOT_FOUND", workflow_cross_org),
        ("workflow policy: editor cannot publish, publisher cannot submit", workflow_permissions),
        ("workflow policy: preview window 1..1800s accepted, 1800.5s+ rejected", workflow_preview_window),
    ]
    for name, fn in checks:
        check(name, fn)
    code = 1 if FAILED else 0
    print(f"[offline-selfcheck] {'PASS' if not FAILED else 'FAIL'} {len(checks) - len(FAILED)} checks")
    print(f"OFFLINE_SELFCHECK_EXIT={code}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
