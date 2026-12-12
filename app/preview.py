"""预览令牌：HMAC-SHA256 签名、不超过 30 分钟过期、只读单个页面。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

TOKEN_PREFIX = "v1"
# 边界错误码只有一个来源：签发与校验、测试、OpenAPI 共用同一字符串，禁止各写一份。
TTL_TOO_LONG = "PREVIEW_TTL_TOO_LONG"
SECRET_UNKNOWN = "PREVIEW_SECRET_UNKNOWN"
# 有效期口径：AC3 要求「超过 30 分钟的预览令牌被拒绝」：MAX_TTL_SECONDS 是上限，ttl > 1800 才拒绝，1800 秒整允许；
# 默认值仍取 1799 秒；区间内允许小数秒。
MIN_TTL_SECONDS = 1
MAX_TTL_SECONDS = 1800
DEFAULT_TTL_SECONDS = 1799
MIN_TTL = Decimal(MIN_TTL_SECONDS)
MAX_TTL = Decimal(MAX_TTL_SECONDS)
# 只容忍「签发时刻超前」的最小必要时钟漂移：容差必须小于令牌最短寿命（1s 起），
# 5 秒足以吸收 NTP 同步误差，又不能让未来签发的令牌靠漂移获得额外存活窗口。
# iat 落后不放宽也不额外拒绝：有效期只由 exp = iat + ttl 决定。
CLOCK_SKEW_SECONDS = 5


class PreviewTokenError(Exception):
    def __init__(self, code: str, status_code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.message = message


def parse_ttl_seconds(raw: object) -> Decimal:
    """ttl_seconds 转 Decimal 精确比较：缺失/非数字/< 1 是请求体校验错误（422）， > 1800 是业务规则拒绝（400）。

    用 Decimal(str(raw)) 而不是 float 比较，1799.99 这类小数秒不会被二进制浮点抬成 1800。
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise PreviewTokenError("PREVIEW_TTL_INVALID", 422, "预览令牌有效期必须是数字（秒），可用小数")
    ttl = Decimal(str(raw))
    if not ttl.is_finite() or ttl < MIN_TTL:
        raise PreviewTokenError("PREVIEW_TTL_INVALID", 422, f"预览令牌有效期不得少于 {MIN_TTL_SECONDS} 秒")
    if ttl > MAX_TTL:
        raise PreviewTokenError(
            TTL_TOO_LONG,
            400,
            f"预览令牌有效期不得超过 {MAX_TTL_SECONDS} 秒（30 分钟），{MAX_TTL_SECONDS} 秒允许，超过才拒绝",
        )
    return ttl


@dataclass(frozen=True)
class PreviewClaims:
    page_id: uuid.UUID
    org_id: uuid.UUID
    version: int
    issued_at: datetime
    expires_at: datetime
    kid: str = "v1"
    nonce: str = ""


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
  version: int,
  issued_at: datetime,
  ttl_seconds: object = DEFAULT_TTL_SECONDS,
  kid: str = "v1",
  nonce: str | None = None,
) -> tuple[str, datetime]:
  """签发只读单页的预览令牌，返回 (token, 过期时间)；有效期支持小数秒，exp = iat + ttl。

  载荷含 v/pid/org/ver/iat/exp：org 是页面归属组织，签名保护、不可篡改；端点据此在 SQL 里
  做租户过滤，因此令牌持有者（外部评审/客户）无需员工会话，也读不到其它组织的页面。
  不写 site_id：需要时由服务端从页面记录取（app/api/public.py:read_preview_page）。
  """
  ttl = parse_ttl_seconds(ttl_seconds)
  expires_at = issued_at + timedelta(seconds=float(ttl))
  payload = {
    "v": 1,
    "pid": str(page_id),
    "org": str(org_id),
    "ver": int(version),
    "kid": str(kid),
    "nonce": nonce or uuid.uuid4().hex,
    # iat 向上取整、exp = iat + floor(ttl)：编码窗口 = floor(ttl) <= 1800，1800 秒整允许。
    # 若 exp 也向上取整，fractional ttl（如 1799.99）可能被抬到 1801 秒窗口而遭自家校验端拒绝，
    # 故 exp 用 ttl 的整数部分，窗口只会比真实时长偏短（提前失效，安全方向），绝不会跨过边界。
    "iat": math.ceil(issued_at.timestamp()),
    "exp": math.ceil(issued_at.timestamp()) + int(ttl),
  }
  body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
  signature = _sign(secret, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
  return f"{TOKEN_PREFIX}.{body}.{_b64url_encode(signature)}", expires_at


def verify_preview_token(
  secret: str, token: str, *, now: datetime, page_id: uuid.UUID | None = None,
  secrets: Mapping[str, str] | None = None,
) -> PreviewClaims:
  """校验 HMAC 签名、TTL<=1800、绝对过期、page scope 与 kid；任一不合法抛 PreviewTokenError。"""
  if now.tzinfo is None:
    now = now.replace(tzinfo=timezone.utc)
  parts = token.split(".") if token else []
  if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
    raise PreviewTokenError("PREVIEW_TOKEN_INVALID", 401, "令牌格式不正确")
  try:
    payload = json.loads(_b64url_decode(parts[1]))
    kid = str(payload.get("kid", "v1"))
    signing_key = secret
    if secrets is not None:
      # 未知 kid 必须先按成员判断，不能先下标/取值；空值同样按未知密钥 401，绝不让 KeyError 变成 500。
      if kid not in secrets:
        raise PreviewTokenError(SECRET_UNKNOWN, 401, f"未知 kid={kid}")
      selected = secrets.get(kid) or None
      if selected is None:
        raise PreviewTokenError(SECRET_UNKNOWN, 401, f"未知 kid={kid}")
      signing_key = selected
    expected = _sign(signing_key, f"{parts[0]}.{parts[1]}".encode("ascii"))
    provided = _b64url_decode(parts[2])
  except (ValueError, KeyError, TypeError, UnicodeEncodeError) as exc:
    raise PreviewTokenError("PREVIEW_TOKEN_INVALID", 401, "令牌格式不正确") from exc
  if not hmac.compare_digest(expected, provided):
    raise PreviewTokenError("PREVIEW_TOKEN_INVALID", 401, "签名无效")
  try:
    claims = PreviewClaims(
      page_id=uuid.UUID(payload["pid"]),
      org_id=uuid.UUID(payload["org"]),
      version=int(payload["ver"]),
      issued_at=datetime.fromtimestamp(int(payload["iat"]), tz=timezone.utc),
      expires_at=datetime.fromtimestamp(int(payload["exp"]), tz=timezone.utc),
      kid=kid,
      nonce=str(payload.get("nonce", "")),
    )
  except (ValueError, KeyError, TypeError) as exc:
    raise PreviewTokenError("PREVIEW_TOKEN_INVALID", 401, "令牌内容不完整") from exc
  if claims.expires_at <= claims.issued_at:
    raise PreviewTokenError("PREVIEW_TOKEN_INVALID", 401, "exp 必须晚于 iat")
  if claims.expires_at - claims.issued_at > timedelta(seconds=MAX_TTL_SECONDS):
    raise PreviewTokenError(TTL_TOO_LONG, 401, "有效期不得超过 1800 秒")
  if claims.issued_at > now + timedelta(seconds=CLOCK_SKEW_SECONDS):
    raise PreviewTokenError("PREVIEW_TOKEN_NOT_YET_VALID", 401, "令牌尚未生效")
  if now >= claims.expires_at:
    raise PreviewTokenError("PREVIEW_TOKEN_EXPIRED", 401, "令牌已过期")
  if page_id is not None and claims.page_id != page_id:
    raise PreviewTokenError("PREVIEW_TOKEN_SCOPE_MISMATCH", 401, "令牌不能用于其他页面")
  return claims
