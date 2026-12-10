"""官网前端「按路径重新生成」客户端：请求体 HMAC 签名，HTTP 客户端可注入。"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass

import httpx


def page_public_path(slug: str) -> str:
    return f"/pages/{slug}"


@dataclass(frozen=True)
class DeliveryOutcome:
    ok: bool
    status_code: int | None
    error: str | None


class RevalidateClient:
    def __init__(
        self,
        url: str,
        secret: str,
        *,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url = url
        self._secret = secret.encode("utf-8")
        self._timeout = timeout
        self._transport = transport

    def build_body(self, paths: list[str], page_id: uuid.UUID, version: int) -> bytes:
        return json.dumps(
            {"paths": list(paths), "page_id": str(page_id), "version": int(version)},
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")

    def signature(self, body: bytes) -> str:
        return "sha256=" + hmac.new(self._secret, body, hashlib.sha256).hexdigest()

    def send(self, paths: list[str], page_id: uuid.UUID, version: int) -> DeliveryOutcome:
        body = self.build_body(paths, page_id, version)
        headers = {"Content-Type": "application/json", "X-Revalidate-Signature": self.signature(body)}
        try:
            with httpx.Client(transport=self._transport, timeout=self._timeout) as client:
                response = client.post(self._url, content=body, headers=headers)
        except httpx.HTTPError as exc:
            return DeliveryOutcome(ok=False, status_code=None, error=f"{type(exc).__name__}: {exc}")
        if 200 <= response.status_code < 300:
            return DeliveryOutcome(ok=True, status_code=response.status_code, error=None)
        return DeliveryOutcome(ok=False, status_code=response.status_code, error=f"webhook 返回 {response.status_code}")
