"""官网前端「按路径重新生成」客户端：请求体 HMAC 签名、时间戳 + nonce 防重放，HTTP 客户端可注入。"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass
from typing import Callable

import httpx

from .config import RevalidateUrlError, check_revalidate_url


def page_public_path(slug: str) -> str:
    return f"/pages/{slug}"


@dataclass(frozen=True)
class DeliveryOutcome:
    ok: bool
    status_code: int | None
    error: str | None


class RevalidateClient:
    """出站只允许 https 公网域名；发送前复检目标、不跟随重定向、签名绑定时间戳与 nonce。"""

    def __init__(
        self,
        url: str,
        secret: str,
        *,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._url = url
        self._secret = secret.encode("utf-8")
        self._timeout = timeout
        self._transport = transport
        self._clock = clock

    @property
    def url(self) -> str:
        return self._url

    def build_body(self, paths: list[str], version: int, timestamp: str) -> bytes:
        """只发事件名、公开路径、版本号与时间戳：不带页面内容、不含 site_id/org_id/page_id 等内部主键。"""
        path = paths[0] if paths else ""
        return json.dumps(
            {"event": "revalidate_page", "path": path, "version": int(version), "ts": int(timestamp)},
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")

    def _signing_text(self, timestamp: str, nonce: str, body: bytes) -> bytes:
        """签名原文 = 时间戳 + "." + nonce + "." + 请求体：时间戳与 nonce 被绑定，旧报文无法原样重放。"""
        return f"{timestamp}.{nonce}.".encode("ascii") + body

    def signature(self, body: bytes, *, timestamp: str, nonce: str) -> str:
        """返回 `X-Revalidate-Signature` 头值，格式契约（不编码、不改 base64）：

        `sha256=`（7 字符固定前缀）+ 64 个小写十六进制字符 = 总长 71；
        字符集 0-9a-f 与那个前缀 `=`，不含 `+`、`/`、空格，属 RFC 7230 的 token68，
        可直接作为 HTTP 头值逐字传输，无需 URL 编码。
        """
        digest = hmac.new(self._secret, self._signing_text(timestamp, nonce, body), hashlib.sha256).hexdigest()
        return "sha256=" + digest

    def check_target(self) -> str | None:
        """发送期二次校验：运行期被改成 http / 内网 / IP 字面量时返回拒绝原因，不发请求。"""
        try:
            check_revalidate_url(self._url)
        except RevalidateUrlError as exc:
            return f"revalidate target rejected: {exc.error_code}"
        return None

    def send(
        self,
        paths: list[str],
        version: int,
        *,
        timestamp: str | None = None,
        idempotency_key: str | None = None,
    ) -> DeliveryOutcome:
        rejected = self.check_target()
        if rejected is not None:
            return DeliveryOutcome(ok=False, status_code=None, error=rejected)
        timestamp = str(int(self._clock())) if timestamp is None else timestamp
        body = self.build_body(paths, version, timestamp)
        nonce = uuid.uuid4().hex
        headers = {
            "Content-Type": "application/json",
            "X-Revalidate-Timestamp": timestamp,
            "X-Revalidate-Nonce": nonce,
            "X-Revalidate-Signature": self.signature(body, timestamp=timestamp, nonce=nonce),
        }
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        try:
            with httpx.Client(transport=self._transport, timeout=self._timeout, follow_redirects=False) as client:
                response = client.post(self._url, content=body, headers=headers)
        except httpx.HTTPError as exc:
            return DeliveryOutcome(ok=False, status_code=None, error=f"{type(exc).__name__}: {exc}")
        if response.is_redirect or 300 <= response.status_code < 400:
            return DeliveryOutcome(ok=False, status_code=response.status_code, error="redirect rejected")
        if 200 <= response.status_code < 300:
            return DeliveryOutcome(ok=True, status_code=response.status_code, error=None)
        return DeliveryOutcome(ok=False, status_code=response.status_code, error=f"webhook 返回 {response.status_code}")
