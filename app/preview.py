"""预览令牌：HMAC-SHA256 签名、严格小于 30 分钟过期、只读单个页面。"""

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
# 有效期口径：AC3 要求「超过 30 分钟的预览令牌被拒绝」，这里按严格小于处理——
# MAX_TTL_SECONDS 是独占边界，ttl >= 1800 一律拒绝（1800 秒整本身也拒绝），
# 默认值取 1799 秒，是严格小于 30 分钟的最大整秒值。区间内允许小数秒。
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
    """ttl_seconds 转 Decimal 精确比较：缺失/非数字/< 1 是请求体校验错误（422），>= 1800 是业务规则拒绝（400）。

    用 Decimal(str(raw)) 而不是 float 比较，1799.99 这类小数秒不会被二进制浮点抬成 1800。
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise PreviewTokenError("PREVIEW_TTL_INVALID", 422, "预览令牌有效期必须是数字（秒），可用小数")
    ttl = Decimal(str(raw))
    if not ttl.is_finite() or ttl < MIN_TTL:
        raise PreviewTokenError("PREVIEW_TTL_INVALID", 422, f"预览令牌有效期不得少于 {MIN_TTL_SECONDS} 秒")
    if ttl >= MAX_TTL:
        raise PreviewTokenError(
            "PREVIEW_TTL_TOO_LONG",
            400,
            f"预览令牌有效期必须严格小于 {MAX_TTL_SECONDS} 秒（30 分钟），{MAX_TTL_SECONDS} 秒本身按拒绝处理，请改用 {DEFAULT_TTL_SECONDS} 秒",
        )
    return ttl


@dataclass(frozen=True)
class PreviewClaims:
    page_id: uuid.UUID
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
  version: int,
  issued_at: datetime,
  ttl_seconds: object = DEFAULT_TTL_SECONDS,
) -> tuple[str, datetime]:
  """签发只读单页的预览令牌，返回 (token, 过期时间)；有效期支持小数秒，exp = iat + ttl。

  载荷只含 v/pid/ver/iat/exp：不带 org_id/site_id，避免把租户与站点标识暴露给持 token 的浏览器；
  需要 site_id 时由服务端从页面记录取（app/api/public.py:72）。
  """
  ttl = parse_ttl_seconds(ttl_seconds)
  expires_at = issued_at + timedelta(seconds=float(ttl))
  payload = {
    "v": 1,
    "pid": str(page_id),
    "ver": int(version),
    # iat 向上取整、exp = iat + floor(ttl)：编码窗口 = floor(ttl) <= 1799，严格小于 1800 秒独占边界。
    # 若 exp 也向上取整，fractional ttl（如 1799.99）会被抬成 1800 秒窗口而遭自家校验端拒绝，
    # 故 exp 用 ttl 的整数部分，窗口只会比真实时长偏短（提前失效，安全方向），绝不会跨过边界。
    "iat": math.ceil(issued_at.timestamp()),
    "exp": math.ceil(issued_at.timestamp()) + int(ttl),
  }
  body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
  signature = _sign(secret, f"{TOKEN_PREFIX}.{body}".encode("ascii"))
  return f"{TOKEN_PREFIX}.{body}.{_b64url_encode(signature)}", expires_at


def verify_preview_token(
  secret: str, token: str, *, now: datetime, page_id: uuid.UUID | None = None
) -> PreviewClaims:
  """校验签名、有效期与页面 scope；任何不合法都抛 PreviewTokenError。

  有效期只看 exp = iat + ttl：iat 落后只意味着剩余寿命变短，不构成拒绝理由。
  page_id 非空时执行第 5 道判定：令牌只对签发时绑定的页面有效，跨页一律 401。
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
      version=int(payload["ver"]),
      issued_at=datetime.fromtimestamp(int(payload["iat"]), tz=timezone.utc),
      expires_at=datetime.fromtimestamp(int(payload["exp"]), tz=timezone.utc),
    )
  except (ValueError, KeyError, TypeError) as exc:
    raise PreviewTokenError("PREVIEW_TOKEN_INVALID", 401, "预览令牌内容不完整") from exc
  # 校验端四道时间判定 + 一道 scope，顺序固定（判据互不重叠，改顺序不改变结果，但保持可读与可回归）：
  # 1) exp 必须晚于 iat，2) 签发时长必须严格小于 30 分钟（>= 1800 秒即拒），3) 签发时刻不得超前容差，
  # 4) 绝对过期。第 2、3 道不依赖签发接口，任何构建签出的令牌都过同一套闸门。
  # 不设「iat 落后即拒」：有效与否只由 exp 决定，时钟落后只让令牌寿命变短。
  if claims.expires_at <= claims.issued_at:
    raise PreviewTokenError("PREVIEW_TOKEN_INVALID", 401, "预览令牌有效期不合法（exp 必须晚于 iat）")
  if claims.expires_at - claims.issued_at >= timedelta(seconds=MAX_TTL_SECONDS):
    raise PreviewTokenError(
      "PREVIEW_TOKEN_TOO_LONG",
      401,
      f"预览令牌有效期必须严格小于 {MAX_TTL_SECONDS} 秒（30 分钟），{MAX_TTL_SECONDS} 秒本身按拒绝处理",
    )
  skew = timedelta(seconds=CLOCK_SKEW_SECONDS)
  if claims.issued_at > now + skew:
    raise PreviewTokenError("PREVIEW_TOKEN_NOT_YET_VALID", 401, f"预览令牌签发时刻晚于当前时间 {CLOCK_SKEW_SECONDS} 秒以上，拒绝使用")
  if now >= claims.expires_at:
    raise PreviewTokenError("PREVIEW_TOKEN_EXPIRED", 401, "预览令牌已过期")
  if page_id is not None and claims.page_id != page_id:
    raise PreviewTokenError("PREVIEW_TOKEN_SCOPE_MISMATCH", 401, "预览令牌不能用于其他页面（scope 绑定 page_id）")
  return claims