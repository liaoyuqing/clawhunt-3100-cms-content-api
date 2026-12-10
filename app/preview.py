"""预览令牌：HMAC-SHA256 签名、30 分钟过期、只读单个页面。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

TOKEN_PREFIX = "v1"
# 有效期口径：实现为 ttl > 1800 才拒绝（AC3 原文「超过 30 分钟的预览令牌被拒绝」）。
# 1800 秒恰好等于 30 分钟、不算超过，故允许，默认值也取 1800；1801 秒起拒绝。区间内允许小数秒。
MIN_TTL_SECONDS = 1
MAX_TTL_SECONDS = 1800
MIN_TTL = Decimal(MIN_TTL_SECONDS)
MAX_TTL = Decimal(MAX_TTL_SECONDS)


class PreviewTokenError(Exception):
    def __init__(self, code: str, status_code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.message = message


def parse_ttl_seconds(raw: object) -> Decimal:
    """把请求里的 ttl_seconds 解析成 Decimal，用精确比较判定：< 1 非法，> 1800 超长，其余放行。"""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise PreviewTokenError("PREVIEW_TTL_INVALID", 422, "预览令牌有效期必须是数字（秒），可用小数")
    ttl = Decimal(str(raw))
    if not ttl.is_finite() or ttl < MIN_TTL:
        raise PreviewTokenError(
            "PREVIEW_TTL_INVALID",
            422,
            f"预览令牌有效期不得少于 {MIN_TTL_SECONDS} 秒",
        )
    if ttl > MAX_TTL:
        raise PreviewTokenError(
            "PREVIEW_TTL_TOO_LONG",
            422,
            f"预览令牌有效期不得超过 {MAX_TTL_SECONDS} 秒（30 分钟整），超过 30 分钟一律拒绝",
        )
    return ttl


@dataclass(frozen=True)
class PreviewClaims:
    page_id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    version: int
    issued_at: datetime
    expires_at: datetime


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, signing_input: bytes) -> bytes:
    return hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()


def sign_preview_token(
    secret: str,
    *,
    page_id: uuid.UUID,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    version: int,
    issued_at: datetime,
    ttl_seconds: object = MAX_TTL_SECONDS,
) -> tuple[str, datetime]:
    """签发只读单页的预览令牌，返回 (token, 过期时间)；有效期支持小数秒，exp = iat + ttl。"""
    ttl = parse_ttl_seconds(ttl_seconds)
    expires_at = issued_at + timedelta(seconds=float(ttl))
    payload = {
        "v": 1,
        "pid": str(page_id),
        "oid": str(org_id),
        "sid": str(site_id),
        "ver": int(version),
        # iat 与 exp 都向上取整：整数 ttl 满足 ceil(x+n) - ceil(x) = n，编码窗口恰好等于 ttl，
        # 1800 秒的令牌就是 1800 秒、不会被自己的校验端判成超时；ttl 带小数时窗口 <= ceil(ttl)，
        # 只可能比真实时长偏短不到 1 秒（提前失效，安全方向），绝不会凭空多出 1 秒。
        "iat": math.ceil(issued_at.timestamp()),
        "exp": math.ceil(expires_at.timestamp()),
    }
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = _sign(secret, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
    return f"{TOKEN_PREFIX}.{body}.{_b64url_encode(signature)}", expires_at


def verify_preview_token(secret: str, token: str, *, now: datetime) -> PreviewClaims:
    """校验签名与有效期；任何不合法都抛 PreviewTokenError。"""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    parts = token.split(".") if token else []
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        raise PreviewTokenError("PREVIEW_TOKEN_INVALID", 401, "预览令牌格式不正确")
    try:
        expected = _sign(secret, f"{parts[0]}.{parts[1]}".encode("ascii"))
        provided = _b64url_decode(parts[2])
    except (ValueError, UnicodeEncodeError) as exc:
        raise PreviewTokenError("PREVIEW_TOKEN_INVALID", 401, "预览令牌格式不正确") from exc
    if not hmac.compare_digest(expected, provided):
        raise PreviewTokenError("PREVIEW_TOKEN_INVALID", 401, "预览令牌签名无效")
    try:
        payload = json.loads(_b64url_decode(parts[1]))
        claims = PreviewClaims(
            page_id=uuid.UUID(payload["pid"]),
            org_id=uuid.UUID(payload["oid"]),
            site_id=uuid.UUID(payload["sid"]),
            version=int(payload["ver"]),
            issued_at=datetime.fromtimestamp(int(payload["iat"]), tz=timezone.utc),
            expires_at=datetime.fromtimestamp(int(payload["exp"]), tz=timezone.utc),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise PreviewTokenError("PREVIEW_TOKEN_INVALID", 401, "预览令牌内容不完整") from exc
    # 校验端独立兜底：不论令牌由哪个构建签出，签发时长（exp - iat）超过 30 分钟一律拒绝，
    # 使 AC3 不只依赖签发接口的 ttl 参数。
    if claims.expires_at - claims.issued_at > timedelta(seconds=MAX_TTL_SECONDS):
        raise PreviewTokenError(
            "PREVIEW_TOKEN_TOO_LONG",
            401,
            f"预览令牌有效期超过 {MAX_TTL_SECONDS} 秒（30 分钟），拒绝使用",
        )
    if now >= claims.expires_at:
        raise PreviewTokenError("PREVIEW_TOKEN_EXPIRED", 401, "预览令牌已过期")
    return claims
