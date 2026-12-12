"""测试夹具：一次性 schema + Alembic 迁移 + 注入时钟与 webhook 记录器。"""

from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import support as S  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.security import StubStaffDirectory  # noqa: E402

# 迁移建的五张业务表 + alembic 自己的版本表；清理走 DROP SCHEMA ... CASCADE，不再逐表 DROP。
TABLES = (
    "preview_access, site_revalidate_delivery, site_page_block, site_page_revision, site_page, site_media, alembic_version"
)


@pytest.fixture(scope="session")
def database():
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("TEST_DATABASE_URL 未设置：本套件必须连 PostgreSQL 16 实例运行")
    # 每次运行随机后缀；scripts/schema_guard.py 只允许删除 ^cms_ci_[0-9a-f]{8}$ 的 schema。
    schema = "cms_ci_" + uuid.uuid4().hex[:8]
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    os.environ["DATABASE_URL"] = url
    os.environ["DB_SCHEMA"] = schema
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(config, "head")
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema},public"})
    yield {"url": url, "schema": schema, "engine": engine}
    engine.dispose()
    # 单条 DROP SCHEMA ... CASCADE；守卫先断言 schema 白名单、库名与 current_schema，
    # 任何一项不符都在执行 DROP 之前抛错并打印拒绝原因（绝不在 prod DSN 上清理）。
    with admin.connect() as conn:
        S.drop_guarded_schema(conn, schema, make_url(url).database or "")
    admin.dispose()


@pytest.fixture(autouse=True)
def clean_tables(request):
    """用完清表。只有真正请求了 database（或其下游 settings/client）的用例才连库，

    离线自检用例（tests/test_offline_selfcheck.py 等）不触及 database，故无 TEST_DATABASE_URL 也能跑。
    """
    yield
    if "database" not in request.fixturenames:
        return
    database = request.getfixturevalue("database")
    with database["engine"].begin() as conn:
        conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))


@pytest.fixture
def settings(database) -> Settings:
    return Settings(
        database_url=database["url"],
        db_schema=database["schema"],
        site_preview_secret=S.PREVIEW_SECRET,
        site_revalidate_url=S.REVALIDATE_URL,
        site_revalidate_secret=S.REVALIDATE_SECRET,
        preview_ttl_seconds=1799,
        revalidate_timeout_seconds=5,
    )


@pytest.fixture
def clock() -> S.MutableClock:
    return S.MutableClock(datetime(2026, 6, 1, 9, 0, 0, tzinfo=timezone.utc))


@pytest.fixture
def revalidate() -> S.RevalidateRecorder:
    return S.RevalidateRecorder()


@pytest.fixture
def client(settings, clock, revalidate):
    directory = StubStaffDirectory.from_json(json.dumps(S.STAFF_ENTRIES))
    app = create_app(
        settings,
        staff_directory=directory,
        clock=clock,
        revalidate_transport=revalidate.transport,
    )
    with TestClient(app) as test_client:
        yield test_client
