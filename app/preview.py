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
# 校验端签发时刻合理性容差：iat 与校验方当前时钟相差超过该值即拒绝（容忍正常时钟漂移）。
CLOCK_SKEW_SECONDS = 300


class PreviewTokenError(Exception):
    def __init__(self, code: str, status_code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.message = message


def parse_ttl_seconds(raw: object) -> Decimal:
  """ttl_seconds 转 Decimal 精确比较：< 1 或非数字是请求体校验错误（422），> 1800 是业务规则拒绝（400）。"""
  if isinstance(raw, bool) or not isinstance(raw, (int, float)):
    raise PreviewTokenError("PREVIEW_TTL_INVALID", 422, "预览令牌有效期必须是数字（秒），可用小数")
  ttl = Decimal(str(raw))
  if not ttl.is_finite() or ttl < MIN_TTL:
    raise PreviewTokenError("PREVIEW_TTL_INVALID", 422, f"预览令牌有效期不得少于 {MIN_TTL_SECONDS} 秒")
  if ttl > MAX_TTL:
    raise PreviewTokenError("PREVIEW_TTL_TOO_LONG", 400, f"预览令牌有效期不得超过 {MAX_TTL_SECONDS} 秒（30 分钟整），超过 30 分钟一律拒绝")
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


def verify_preview_token(
  secret: str, token: str, *, now: datetime, page_id: uuid.UUID | None = None
) -> PreviewClaims:
  """校验签名、有效期与页面 scope；任何不合法都抛 PreviewTokenError。

  page_id 非空时执行第 6 道判定：令牌只对签发时绑定的页面有效，跨页一律 401。
  """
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
  # 校验端五道判定，顺序固定（判据互不重叠，改顺序不改变结果，但保持可读与可回归）：
  # 1) exp 必须晚于 iat，2) 签发时长不得超过 30 分钟，3) 签发时刻不得超前容差，
  # 4) 绝对过期，5) 签发时刻不得落后容差。第 2、3、5 道不依赖签发接口，任何构建签出的令牌都过同一套闸门。
  # 第 3 道（iat 超前）必须在第 4 道之前：否则一个"有效期起点在未来"的令牌会先被判成已过期。
  if claims.expires_at <= claims.issued_at:
    raise PreviewTokenError("PREVIEW_TOKEN_INVALID", 401, "预览令牌有效期不合法（exp 必须晚于 iat）")
  if claims.expires_at - claims.issued_at > timedelta(seconds=MAX_TTL_SECONDS):
    raise PreviewTokenError("PREVIEW_TOKEN_TOO_LONG", 401, f"预览令牌有效期超过 {MAX_TTL_SECONDS} 秒（30 分钟），拒绝使用")
  skew = timedelta(seconds=CLOCK_SKEW_SECONDS)
  if claims.issued_at > now + skew:
    raise PreviewTokenError("PREVIEW_TOKEN_NOT_YET_VALID", 401, f"预览令牌签发时刻晚于当前时间 {CLOCK_SKEW_SECONDS} 秒以上，拒绝使用")
  if now >= claims.expires_at:
    raise PreviewTokenError("PREVIEW_TOKEN_EXPIRED", 401, "预览令牌已过期")
  if claims.issued_at < now - skew:
    raise PreviewTokenError("PREVIEW_TOKEN_IAT_SKEW", 401, f"预览令牌签发时刻早于当前时间 {CLOCK_SKEW_SECONDS} 秒以上，拒绝使用")
  if page_id is not None and claims.page_id != page_id:
    raise PreviewTokenError("PREVIEW_TOKEN_SCOPE_MISMATCH", 401, "预览令牌不能用于其他页面（scope 绑定 page_id）")
  return claims
