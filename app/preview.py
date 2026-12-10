"""预览令牌：HMAC-SHA256 签名、30 分钟过期、只读单个页面。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

TOKEN_PREFIX = "v1"
# 有效期闭区间 [1, 1800] 秒：1800 秒即 30 分钟整，允许；超过 1800 秒拒绝。
MIN_TTL_SECONDS = 1
MAX_TTL_SECONDS = 1800


class PreviewTokenError(Exception):
    def __init__(self, code: str, status_code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.message = message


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
    ttl_seconds: int = 1800,
) -> tuple[str, datetime]:
    """签发只读单页的预览令牌，返回 (token, 过期时间)。"""
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int):
        raise PreviewTokenError(
            "PREVIEW_TTL_INVALID",
            422,
            "预览令牌有效期必须是整数秒",
        )
    if ttl_seconds < MIN_TTL_SECONDS:
        raise PreviewTokenError(
            "PREVIEW_TTL_INVALID",
            422,
            f"预览令牌有效期不得少于 {MIN_TTL_SECONDS} 秒",
        )
    if ttl_seconds > MAX_TTL_SECONDS:
        raise PreviewTokenError(
            "PREVIEW_TTL_TOO_LONG",
            422,
            f"预览令牌有效期不得超过 {MAX_TTL_SECONDS} 秒（30 分钟）",
        )
    expires_at = issued_at + timedelta(seconds=ttl_seconds)
    payload = {
        "v": 1,
        "pid": str(page_id),
        "oid": str(org_id),
        "sid": str(site_id),
        "ver": int(version),
        "iat": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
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
    if now >= claims.expires_at:
        raise PreviewTokenError("PREVIEW_TOKEN_EXPIRED", 401, "预览令牌已过期")
    return claims
