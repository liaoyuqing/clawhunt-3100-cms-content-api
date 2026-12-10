"""运行时配置：所有密钥与外部地址只从环境变量读取。"""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """进程启动所需的全部配置；缺任何一项都直接启动失败，不留默认密钥。"""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = Field(description="SQLAlchemy DSN，驱动为 psycopg3")
    site_preview_secret: str = Field(min_length=16, description="预览令牌 HMAC 密钥")
    site_revalidate_url: str = Field(description="官网前端按路径重新生成接口的完整地址")
    site_revalidate_secret: str = Field(min_length=16, description="revalidate 请求体 HMAC 密钥")
    preview_ttl_seconds: int = Field(default=1800, ge=60, le=3600)
    revalidate_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    db_schema: str | None = Field(default=None, description="把会话 search_path 指到一次性 schema，测试用")
    sql_echo: bool = False
    staff_stub_json: str = Field(default="[]", description="S2-IAM 桩身份的 JSON 清单")
