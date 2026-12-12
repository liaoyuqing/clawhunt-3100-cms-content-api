"""安全配置：secret 只从环境变量读取，缺失/空白/占位值启动即失败，无任何默认值。"""

from __future__ import annotations

import pytest

from app.config import PLACEHOLDER_SECRETS, get_settings, require_secret
from app.main import create_app

REQUIRED_ENV = {
    "DATABASE_URL": "postgresql+psycopg://postgres:test@127.0.0.1:54329/postgres",
    "SITE_PREVIEW_SECRET": "config-test-preview-secret-0001",
    "SITE_REVALIDATE_URL": "https://site-revalidate.test/api/revalidate",
    "SITE_REVALIDATE_SECRET": "config-test-revalidate-secret-01",
}


def _set_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in REQUIRED_ENV.items():
        monkeypatch.setenv(key, value)


def test_valid_env_builds_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch)
    settings = get_settings()
    assert settings.site_preview_secret == REQUIRED_ENV["SITE_PREVIEW_SECRET"]
    assert settings.site_revalidate_secret == REQUIRED_ENV["SITE_REVALIDATE_SECRET"]


@pytest.mark.parametrize("name", ["SITE_PREVIEW_SECRET", "SITE_REVALIDATE_SECRET"])
def test_missing_secret_env_fails_startup(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    _set_env(monkeypatch)
    monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match=name):
        get_settings()


@pytest.mark.parametrize("raw", ["", "   ", "short", "insecure-default-preview-secret"])
def test_blank_short_or_placeholder_preview_secret_fails(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    _set_env(monkeypatch)
    monkeypatch.setenv("SITE_PREVIEW_SECRET", raw)
    with pytest.raises(RuntimeError, match="SITE_PREVIEW_SECRET"):
        get_settings()


def test_create_app_without_secret_env_never_uses_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch)
    monkeypatch.delenv("SITE_PREVIEW_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="SITE_PREVIEW_SECRET"):
        create_app()


def test_require_secret_accepts_strong_value() -> None:
    assert require_secret("SITE_PREVIEW_SECRET", "a" * 16) == "a" * 16


def test_placeholder_values_are_never_accepted() -> None:
    for item in PLACEHOLDER_SECRETS:
        with pytest.raises(RuntimeError, match="占位值"):
            require_secret("SITE_REVALIDATE_SECRET", item)
def test_preview_secret_rotation_map_is_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch)
    monkeypatch.setenv("PREVIEW_SECRETS", '{"v1": "rotate-secret-v1-0001", "v2": "rotate-secret-v2-0001"}')
    monkeypatch.setenv("PREVIEW_ACTIVE_KID", "v2")
    settings = get_settings()
    assert settings.preview_active_kid == "v2"
    assert settings.active_preview_secret == "rotate-secret-v2-0001"
    assert settings.preview_secret_map["v1"] == "rotate-secret-v1-0001"


def test_preview_active_kid_must_exist_in_map(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch)
    monkeypatch.setenv("PREVIEW_SECRETS", '{"v1": "rotate-secret-v1-0001"}')
    monkeypatch.setenv("PREVIEW_ACTIVE_KID", "v9")
    with pytest.raises(RuntimeError, match="PREVIEW_ACTIVE_KID"):
        get_settings()


def test_preview_secrets_placeholder_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch)
    monkeypatch.setenv("PREVIEW_SECRETS", '{"v2": "insecure-default-preview-secret"}')
    with pytest.raises(RuntimeError, match="PREVIEW_SECRETS"):
        get_settings()


@pytest.mark.parametrize("raw", ["not-json", "[]", '"x"', '{"v1":"a"'])
def test_preview_secrets_json_must_be_object(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    _set_env(monkeypatch)
    monkeypatch.setenv("PREVIEW_SECRETS", raw)
    with pytest.raises(RuntimeError, match="PREVIEW_SECRETS"):
        get_settings()


@pytest.mark.parametrize("raw", ['{"v1":"short"}', '{"v1":"insecure-default-preview-secret"}'])
def test_preview_secrets_values_reuse_require_secret(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    _set_env(monkeypatch)
    monkeypatch.setenv("PREVIEW_SECRETS", raw)
    with pytest.raises(RuntimeError, match="PREVIEW_SECRETS"):
        get_settings()


def test_preview_secrets_empty_object_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch)
    monkeypatch.setenv("PREVIEW_SECRETS", "{}")
    with pytest.raises(RuntimeError, match="空对象"):
        get_settings()


def test_preview_secrets_duplicate_kid_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch)
    monkeypatch.setenv("PREVIEW_SECRETS", '{"v1":"rotate-secret-v1-0001","v1":"rotate-secret-v1-0002"}')
    with pytest.raises(RuntimeError, match="重复"):
        get_settings()
