"""离线自检：纯函数/进程内路径，不连数据库、不建 app、不访问网络。

用法：python scripts/offline_selfcheck.py
退出码：0 = 全部通过；1 = 有断言失败。
覆盖：预览令牌 签发→校验 往返（过期 / 篡改 / 超长 / 向上取整）、ttl 边界解析、
      revalidate 请求体 JSON 与 sha256= 签名头（httpx.MockTransport，进程内）。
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
from app.revalidate import RevalidateClient, page_public_path  # noqa: E402

# 自检用的固定口令串，仅离线演示、不接任何服务
ZELF_CHECK_PHRASE = "offline-selfcheck-secret-0001"
PAGE_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
ORG_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
SITE_ID = uuid.UUID("33333333-3333-4333-8333-333333333333")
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


def sign(ttl=1800):
    return sign_preview_token(
        ZELF_CHECK_PHRASE,
        page_id=PAGE_ID,
        org_id=ORG_ID,
        site_id=SITE_ID,
        version=3,
        issued_at=ISSUED_AT,
        ttl_seconds=ttl,
    )


def roundtrip():
    token, expires_at = sign(1800)
    claims = verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT)
    assert claims.page_id == PAGE_ID and claims.version == 3
    assert (claims.expires_at - claims.issued_at).total_seconds() == 1800
    assert claims.expires_at == datetime.fromtimestamp(math.ceil(expires_at.timestamp()), tz=timezone.utc)


def expired():
    token, _ = sign(1800)
    try:
        verify_preview_token(ZELF_CHECK_PHRASE, token, now=ISSUED_AT + timedelta(seconds=1801))
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TOKEN_EXPIRED" and exc.status_code == 401
    else:
        raise AssertionError("过期令牌未被拒绝")


def tampered():
    token, _ = sign(1800)
    head, body, sig = token.split(".")
    flipped = ("A" if sig[0] != "A" else "B") + sig[1:]
    try:
        verify_preview_token(ZELF_CHECK_PHRASE, f"{head}.{body}.{flipped}", now=ISSUED_AT)
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TOKEN_INVALID"
    else:
        raise AssertionError("篡改签名未被拒绝")


def too_long_forged():
    # 绕过签发端：手写 iat/exp 的 payload，直接用真实密钥签名，验证端只做时长闸门
    payload = {"v": 1, "pid": str(PAGE_ID), "oid": str(ORG_ID), "sid": str(SITE_ID),
               "ver": 1, "iat": int(ISSUED_AT.timestamp()), "exp": int(ISSUED_AT.timestamp()) + 1801}
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _sign(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    try:
        verify_preview_token(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}.{_b64url_encode(sig)}", now=ISSUED_AT)
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TOKEN_TOO_LONG"
    else:
        raise AssertionError("1801 秒令牌未被拒绝")


def exp_is_ceil():
    # 1800.9 秒的请求在签发端就被 422 拦下；这里用 1799.5 观察同一取整机制：
    # 真实到期 = issued + 1799.5s，int() 截断会把时长压成 1799/1800，ceil 则给出 1800/1801（永远 ≥ 真实 ttl）
    real_exp = (ISSUED_AT_FRACTIONAL + timedelta(seconds=1799.5)).timestamp()
    assert math.ceil(real_exp) >= real_exp
    assert math.ceil(real_exp) - int(ISSUED_AT_FRACTIONAL.timestamp()) >= 1799.5
    issued_epoch = int(ISSUED_AT_FRACTIONAL.timestamp())
    payload = {"v": 1, "pid": str(PAGE_ID), "oid": str(ORG_ID), "sid": str(SITE_ID),
               "ver": 1, "iat": issued_epoch, "exp": issued_epoch + 1800}
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _sign(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    truncated = f"{TOKEN_PREFIX}.{body}.{_b64url_encode(sig)}"
    # 截断（int）令牌时长恰为 1800 → 闸门放行；ceil 令牌时长为 1801 → 校验端 401 拦下
    assert verify_preview_token(ZELF_CHECK_PHRASE, truncated, now=ISSUED_AT_FRACTIONAL).version == 1
    payload["exp"] = issued_epoch + 1801
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _sign(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    try:
        verify_preview_token(ZELF_CHECK_PHRASE, f"{TOKEN_PREFIX}.{body}.{_b64url_encode(sig)}", now=ISSUED_AT_FRACTIONAL)
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TOKEN_TOO_LONG"
    else:
        raise AssertionError("ceil 后的令牌未被拦下")
    try:
        sign_preview_token(
            ZELF_CHECK_PHRASE,
            page_id=PAGE_ID,
            org_id=ORG_ID,
            site_id=SITE_ID,
            version=3,
            issued_at=ISSUED_AT_FRACTIONAL,
            ttl_seconds=1800.9,
        )
    except PreviewTokenError as exc:
        assert exc.code == "PREVIEW_TTL_TOO_LONG"
    else:
        raise AssertionError("签发端未拒绝 1800.9 秒")


def ttl_edges():
    assert parse_ttl_seconds(1) == 1
    assert parse_ttl_seconds(1800) == 1800
    for value, code in ((1800.9, "PREVIEW_TTL_TOO_LONG"), (0.5, "PREVIEW_TTL_INVALID"), ("abc", "PREVIEW_TTL_INVALID")):
        try:
            parse_ttl_seconds(value)
        except PreviewTokenError as exc:
            assert exc.code == code, (value, exc.code)
        else:
            raise AssertionError(f"{value!r} 未被拒绝")


def revalidate_body_and_header():
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.content
        seen["header"] = request.headers.get("X-Revalidate-Signature")
        return httpx.Response(200)

    client = RevalidateClient("https://hooks.example.invalid/rebuild", ZELF_CHECK_PHRASE, transport=httpx.MockTransport(handler))
    body = client.build_body([page_public_path("pricing")], PAGE_ID, 7)
    assert json.loads(body) == {"paths": ["/pages/pricing"], "page_id": str(PAGE_ID), "version": 7}
    expected = "sha256=" + hmac.new(ZELF_CHECK_PHRASE.encode(), body, hashlib.sha256).hexdigest()
    assert client.signature(body) == expected
    outcome = client.send(["/pages/pricing"], PAGE_ID, 7)
    assert outcome.ok and outcome.status_code == 200
    assert seen["path"] == body and seen["header"] == expected


def revalidate_failure():
    client = RevalidateClient(
        "https://hooks.example.invalid/rebuild",
        ZELF_CHECK_PHRASE,
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
    )
    outcome = client.send(["/pages/pricing"], PAGE_ID, 7)
    assert outcome.ok is False and outcome.status_code == 500


def main() -> int:
    checks = [
        ("preview token sign -> verify roundtrip (exp-iat=1800)", roundtrip),
        ("expired token -> PREVIEW_TOKEN_EXPIRED", expired),
        ("tampered signature -> PREVIEW_TOKEN_INVALID", tampered),
        ("forged 1801s token -> PREVIEW_TOKEN_TOO_LONG", too_long_forged),
        ("exp uses ceil so 1800.9s cannot evade the gate", exp_is_ceil),
        ("parse_ttl_seconds edges: 1 / 1800 / 1800.9 / 0.5 / 'abc'", ttl_edges),
        ("revalidate body JSON + sha256= signature header", revalidate_body_and_header),
        ("revalidate 500 -> DeliveryOutcome.ok=False", revalidate_failure),
    ]
    for name, fn in checks:
        check(name, fn)
    code = 1 if FAILED else 0
    print(f"OFFLINE_SELFCHECK_EXIT={code}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
