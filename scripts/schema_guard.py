"""一次性测试 schema 的清理守卫：白名单正则 + 库名/current_schema 断言，最后单条 DROP SCHEMA ... CASCADE。

设计目标：即使 TEST_DATABASE_URL 被指到非测试库、或调用方误传 public/prod，
也绝不在执行任何 DROP 之前放行；所有检查失败都抛 UnsafeSchemaError 并说明拒绝原因。
"""

from __future__ import annotations

import re

SAFE_SCHEMA_PATTERN = r"^cms_ci_[0-9a-f]{8}$"
_SAFE_SCHEMA = re.compile(SAFE_SCHEMA_PATTERN)


class UnsafeSchemaError(RuntimeError):
    """清理目标不像一次性测试 schema；调用方必须在执行任何 DROP 之前抛出。"""


def drop_guarded_schema(conn, schema: str, expected_database: str) -> None:
    """删除一次性 schema；白名单、库名、current_schema 三道断言任一不过即拒绝。

    conn 需支持 conn.execute(<SQLAlchemy text>) 且返回结果有 scalar_one()；
    守卫本身不产生 DROP，只有全部断言通过后才执行单条 DROP SCHEMA ... CASCADE。
    """
    from sqlalchemy import text

    if not _SAFE_SCHEMA.fullmatch(schema):
        raise UnsafeSchemaError(
            f"拒绝清理 schema={schema!r}：一次性测试 schema 必须匹配 {SAFE_SCHEMA_PATTERN}"
            "（疑似生产/公共 schema）；未执行任何 DROP"
        )
    database = conn.execute(text("SELECT current_database()")).scalar_one()
    if not expected_database or database != expected_database:
        raise UnsafeSchemaError(
            f"拒绝清理：current_database()={database!r} 与 TEST_DATABASE_URL 的库名 {expected_database!r} 不一致；"
            "未执行任何 DROP"
        )
    conn.execute(text(f'SET search_path TO "{schema}"'))
    current_schema = conn.execute(text("SELECT current_schema()")).scalar_one()
    if current_schema != schema:
        raise UnsafeSchemaError(
            f"拒绝清理：current_schema()={current_schema!r} 与目标 {schema!r} 不一致；未执行任何 DROP"
        )
    conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
