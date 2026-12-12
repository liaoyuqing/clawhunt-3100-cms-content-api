"""运行时配置：所有密钥与外部地址只从环境变量读取。"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from urllib.parse import urlsplit

from pydantic import Field, ValidationError, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 出站 webhook 只允许指向公网主机：禁止回环、链路本地（含云元数据 169.254.169.254）、私有网段与保留网段。
FORBIDDEN_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "metadata"})
FORBIDDEN_SUFFIXES = (".localhost", ".local", ".internal", ".lan")
_HOSTNAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")

# 可预测的占位密钥：出现在环境变量里等同“未配置”，启动直接失败，绝不当成可用密钥。
PLACEHOLDER_SECRETS = frozenset(
    {
        "insecure-default-preview-secret",
        "insecure-default-revalidate-secret",
        "changeme",
        "change-me",
        "secret",
        "your-secret-here",
    }
)
SECRET_ENV_NAMES = {
    "site_preview_secret": "SITE_PREVIEW_SECRET",
    "site_revalidate_secret": "SITE_REVALIDATE_SECRET",
}
REQUIRED_ENV_NAMES = {
    "database_url": "DATABASE_URL",
    "site_preview_secret": "SITE_PREVIEW_SECRET",
    "site_revalidate_url": "SITE_REVALIDATE_URL",
    "site_revalidate_secret": "SITE_REVALIDATE_SECRET",
}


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


def require_secret(name: str, raw: object, *, min_length: int = 16) -> str:
    """secret 只从环境变量读取：缺失/空白/过短/占位值一律 RuntimeError，绝不回落到默认值。"""
    value = raw.strip() if isinstance(raw, str) else ""
    if not value:
        raise RuntimeError(f"缺少环境变量 {name}：secret 只从环境变量读取，缺失即启动失败（无默认值）")
    if value.lower() in PLACEHOLDER_SECRETS:
        raise RuntimeError(
            f"环境变量 {name} 是占位值 {value!r}：secret 必须由部署方注入随机串，不得使用可预测默认值"
        )
    if len(value) < min_length:
        raise RuntimeError(
            f"环境变量 {name} 太短（{len(value)} < {min_length}）：secret 只从环境变量读取且必须不可预测"
        )
    return value


def parse_preview_secrets(raw: str | None) -> dict[str, str]:
    """PREVIEW_SECRETS 只从环境变量读取：json.loads 后必须是 dict[str,str]，空对象/短值/占位值/重复键一律启动失败。"""
    if raw is None or not raw.strip():
        return {}

    def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
        data: dict[str, object] = {}
        for key, value in pairs:
            if key in data:
                raise RuntimeError(f"PREVIEW_SECRETS 含重复 kid={key!r}：轮换映射的键必须唯一")
            data[key] = value
        return data

    try:
        data = json.loads(raw, object_pairs_hook=_no_duplicate_keys)
    except (json.JSONDecodeError, TypeError) as exc:
        raise RuntimeError("PREVIEW_SECRETS 必须是合法 JSON 对象") from exc
    if not isinstance(data, dict):
        raise RuntimeError("PREVIEW_SECRETS 必须是 JSON 对象（kid→secret）")
    if not data:
        raise RuntimeError("PREVIEW_SECRETS 不能是空对象；不轮换时请删除该环境变量")
    for kid, secret in data.items():
        if not isinstance(kid, str) or not kid:
            raise RuntimeError("PREVIEW_SECRETS 的 kid 必须是非空字符串")
        if not isinstance(secret, str):
            raise RuntimeError(f"PREVIEW_SECRETS[{kid}] 必须是字符串")
        require_secret(f"PREVIEW_SECRETS[{kid}]", secret)
    return {str(kid): str(secret) for kid, secret in data.items()}

class Settings(BaseSettings):
    """进程启动所需的全部配置；缺任何一项都直接启动失败，不留默认密钥。"""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = Field(description="SQLAlchemy DSN，驱动为 psycopg3")
    site_preview_secret: str = Field(description="预览令牌 HMAC 密钥；无默认值，缺失/空白/过短/占位值即启动失败")
    site_revalidate_url: str = Field(description="官网前端按路径重新生成接口的完整地址（必须为 https 公网域名）")
    site_revalidate_secret: str = Field(description="revalidate 请求体 HMAC 密钥；无默认值，缺失/空白/过短/占位值即启动失败")
    preview_secrets: dict[str, str] = Field(default_factory=dict, description="kid→secret 轮换映射（PREVIEW_SECRETS JSON）；为空时回落到 SITE_PREVIEW_SECRET/kid=v1")
    preview_active_kid: str = Field(default="v1", description="当前签发使用的 kid，必须存在于 preview_secrets（为空映射时固定 v1）")
    preview_ttl_seconds: int = Field(default=1799, ge=60, le=1800, description="默认 1799 秒；AC3 上限 1800 秒，1800 秒允许，超过才拒绝")
    revalidate_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    db_schema: str | None = Field(default=None, description="把会话 search_path 指到一次性 schema，测试用")
    sql_echo: bool = False
    staff_stub_json: str = Field(default="[]", description="S2-IAM 桩身份的 JSON 清单")

    @field_validator("site_revalidate_url")
    @classmethod
    def _validate_revalidate_url(cls, value: str) -> str:
        """启动期校验：不合规直接抛 ValidationError（error_code 见 RevalidateUrlError），不留默认值。"""
        return check_revalidate_url(value)

    @field_validator("site_preview_secret", "site_revalidate_secret")
    @classmethod
    def _validate_secret(cls, value: str, info: ValidationInfo) -> str:
        """启动期校验：空白、过短、占位值都直接 RuntimeError；两个密钥都没有默认值。"""
        return require_secret(SECRET_ENV_NAMES[info.field_name], value)

    @field_validator("preview_secrets")
    @classmethod
    def _validate_preview_secrets(cls, value: dict[str, str]) -> dict[str, str]:
        """轮换映射里的每个 secret 也必须来自环境变量且不可预测；空映射回落到主密钥。"""
        return {str(kid): require_secret(f"PREVIEW_SECRETS[{kid}]", secret) for kid, secret in value.items()}

    @model_validator(mode="after")
    def _validate_active_kid(self) -> "Settings":
        """签发 kid 必须能取到密钥：映射非空时 active_kid 必须在映射里。"""
        if self.preview_secrets and self.preview_active_kid not in self.preview_secrets:
            raise ValueError(f"PREVIEW_ACTIVE_KID={self.preview_active_kid} 不在 PREVIEW_SECRETS 映射中")
        return self

    @property
    def preview_secret_map(self) -> dict[str, str]:
        """验证端按 token 里的 kid 选密钥；未配置轮换时只有 kid=v1。"""
        return self.preview_secrets or {"v1": self.site_preview_secret}

    @property
    def active_preview_secret(self) -> str:
        """当前签发密钥；映射缺失 active_kid 时启动校验已拦下，这里只做防御性报错。"""
        mapping = self.preview_secret_map
        if self.preview_active_kid not in mapping:
            raise RuntimeError(f"PREVIEW_ACTIVE_KID={self.preview_active_kid} 没有对应 secret")
        return mapping[self.preview_active_kid]


def get_settings() -> Settings:
    """进程启动唯一入口：先显式解析 PREVIEW_SECRETS，再构造 Settings；任一必填项缺失都转成 RuntimeError。"""
    preview_secrets = parse_preview_secrets(os.environ.get("PREVIEW_SECRETS"))
    try:
        return Settings(preview_secrets=preview_secrets)
    except ValidationError as exc:
        missing = sorted({
            REQUIRED_ENV_NAMES.get(str(item["loc"][0]), str(item["loc"][0]))
            for item in exc.errors()
            if item["type"] == "missing" and item.get("loc")
        })
        if missing:
            raise RuntimeError(
                "配置不完整，拒绝启动：缺少环境变量 " + ", ".join(missing)
            ) from exc
        def _env_name(item: dict) -> str:
            loc = item.get("loc") or ()
            key = str(loc[0]) if loc else "配置"
            return REQUIRED_ENV_NAMES.get(key, key)

        detail = "；".join(
            f"环境变量 {_env_name(item)}：{item['msg']}" for item in exc.errors()
        )
        raise RuntimeError(f"配置不合法，拒绝启动：{detail}") from exc
