"""运行时配置：所有密钥与外部地址只从环境变量读取。"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 出站 webhook 只允许指向公网主机：禁止回环、链路本地（含云元数据 169.254.169.254）、私有网段与保留网段。
FORBIDDEN_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "metadata"})
FORBIDDEN_SUFFIXES = (".localhost", ".local", ".internal", ".lan")
_HOSTNAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")


class RevalidateUrlError(ValueError):
    """SITE_REVALIDATE_URL 不满足出站安全约束；error_code 供日志与测试断言。"""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(f"[{error_code}] {message}")
        self.error_code = error_code


def check_revalidate_url(raw: str) -> str:
    """启动期与发送期共用：https、带主机、无 userinfo、非 IP 字面量/内网主机、无 query 与 fragment。"""
    if not isinstance(raw, str) or not raw.strip():
        raise RevalidateUrlError("REVALIDATE_URL_EMPTY", "SITE_REVALIDATE_URL 不能为空")
    parts = urlsplit(raw)
    if parts.scheme.lower() != "https":
        raise RevalidateUrlError("REVALIDATE_URL_NOT_HTTPS", "SITE_REVALIDATE_URL 必须是 https")
    if not parts.hostname:
        raise RevalidateUrlError("REVALIDATE_URL_NO_HOST", "SITE_REVALIDATE_URL 必须带主机名")
    if parts.username or parts.password or "@" in parts.netloc:
        raise RevalidateUrlError("REVALIDATE_URL_USERINFO", "SITE_REVALIDATE_URL 不得携带用户名口令")
    if parts.query or parts.fragment or "?" in raw or "#" in raw:
        raise RevalidateUrlError("REVALIDATE_URL_QUERY", "SITE_REVALIDATE_URL 不得带 query 或 fragment")
    host = parts.hostname.lower().rstrip(".")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        raise RevalidateUrlError("REVALIDATE_URL_IP_LITERAL", f"SITE_REVALIDATE_URL 不得使用 IP 字面量（{host}），请填公网域名")
    if host in FORBIDDEN_HOSTNAMES or host.endswith(FORBIDDEN_SUFFIXES) or _HOSTNAME_RE.match(host) is None:
        raise RevalidateUrlError("REVALIDATE_URL_FORBIDDEN_HOST", f"SITE_REVALIDATE_URL 主机 {host} 不在允许范围")
    return raw


class Settings(BaseSettings):
    """进程启动所需的全部配置；缺任何一项都直接启动失败，不留默认密钥。"""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = Field(description="SQLAlchemy DSN，驱动为 psycopg3")
    site_preview_secret: str = Field(min_length=16, description="预览令牌 HMAC 密钥")
    site_revalidate_url: str = Field(description="官网前端按路径重新生成接口的完整地址（必须为 https 公网域名）")
    site_revalidate_secret: str = Field(min_length=16, description="revalidate 请求体 HMAC 密钥")
    preview_ttl_seconds: int = Field(default=1799, ge=60, le=1799, description="默认 1799 秒：严格小于 30 分钟，1800 秒本身按拒绝处理")
    revalidate_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    db_schema: str | None = Field(default=None, description="把会话 search_path 指到一次性 schema，测试用")
    sql_echo: bool = False
    staff_stub_json: str = Field(default="[]", description="S2-IAM 桩身份的 JSON 清单")

    @field_validator("site_revalidate_url")
    @classmethod
    def _validate_revalidate_url(cls, value: str) -> str:
        """启动期校验：不合规直接抛 ValidationError（error_code 见 RevalidateUrlError），不留默认值。"""
        return check_revalidate_url(value)
