"""状态机 / 乐观锁 / 回滚目标 / 权限矩阵 / 令牌窗口的离线单测：不设 TEST_DATABASE_URL 也能跑。

本文件只 import app.policy（纯函数模块），不请求 database 夹具，也不 import 任何 SQLAlchemy 引擎。
"""

from __future__ import annotations

import uuid

import pytest

from app import policy
from app.policy import PolicyError
from scripts.schema_guard import UnsafeSchemaError, drop_guarded_schema

ORG = uuid.uuid4()
OTHER_ORG = uuid.uuid4()


# ---------- 状态机 ----------


@pytest.mark.parametrize(
    ("action", "status"),
    [("approve", "draft"), ("submit", "in_review"), ("submit", "published"), ("reject", "draft")],
)
def test_illegal_transition_is_rejected(action, status):
    with pytest.raises(PolicyError) as excinfo:
        policy.check_transition(action, status)
    assert excinfo.value.status_code == 409
    assert excinfo.value.code == "INVALID_STATE"
    assert excinfo.value.as_detail()["conflict_type"] == "state"


@pytest.mark.parametrize(
    ("action", "status", "expected"),
    [
        ("submit", "draft", "in_review"),
        ("approve", "in_review", "published"),
        ("reject", "in_review", "draft"),
        ("archive", "published", "archived"),
        ("archive", "draft", "archived"),
        ("rollback", "published", "draft"),
    ],
)
def test_legal_transition_moves_to_expected_status(action, status, expected):
    policy.check_transition(action, status)
    assert policy.next_status(action) == expected


def test_archived_page_cannot_be_archived_or_rolled_back_again():
    for action in ("archive", "rollback"):
        with pytest.raises(PolicyError) as excinfo:
            policy.check_transition(action, "archived")
        assert excinfo.value.code == "INVALID_STATE"


# ---------- 乐观锁号（AC4） ----------


def test_stale_version_conflicts_with_409():
    with pytest.raises(PolicyError) as excinfo:
        policy.check_version(current=7, expected=6)
    assert excinfo.value.status_code == 409
    assert excinfo.value.code == "VERSION_CONFLICT"
    assert excinfo.value.as_detail() == {
        "code": "VERSION_CONFLICT",
        "message": excinfo.value.message,
        "conflict_type": "version",
        "current_version": 7,
        "expected_version": 6,
    }


def test_matching_version_passes():
    assert policy.check_version(current=7, expected=7) is None


def test_publish_bumps_published_version_by_one_only():
    # 已发布版本号独占：rollback 只改 live_version 指针，不消耗它；每次成功发布才 +1。
    assert policy.next_published_version(7) == 8


# ---------- 回滚目标（AC6） ----------


def test_rollback_to_unpublished_or_draft_version_is_404():
    published = [7, 4]
    for target in (8, 5, 1):
        with pytest.raises(PolicyError) as excinfo:
            policy.check_rollback_target(target, published)
        assert excinfo.value.status_code == 404
        assert excinfo.value.code == "REVISION_NOT_FOUND"
        assert excinfo.value.as_detail()["published_versions"] == [4, 7]


def test_rollback_to_published_version_passes():
    assert policy.check_rollback_target(4, [7, 4]) is None


# ---------- 跨组织 ----------


def test_cross_org_is_indistinguishable_from_missing_page():
    with pytest.raises(PolicyError) as excinfo:
        policy.check_org(OTHER_ORG, ORG)
    assert excinfo.value.status_code == 404
    assert excinfo.value.code == "PAGE_NOT_FOUND"
    assert policy.check_org(ORG, ORG) is None


# ---------- 权限矩阵 ----------


@pytest.mark.parametrize(
    ("roles", "action", "allowed"),
    [
        (("site.editor",), "submit", True),
        (("site.editor",), "approve", False),
        (("site.publisher",), "approve", True),
        (("site.publisher",), "submit", False),
        (("site.viewer",), "preview", False),
        (("site.admin",), "archive", True),
    ],
)
def test_permission_matrix(roles, action, allowed):
    permissions = policy.permissions_for(roles)
    if allowed:
        assert policy.check_permission(action, permissions) is None
    else:
        with pytest.raises(PolicyError) as excinfo:
            policy.check_permission(action, permissions)
        assert excinfo.value.status_code == 403
        assert excinfo.value.code == "PERMISSION_DENIED"


# ---------- 令牌窗口策略（AC3） ----------


@pytest.mark.parametrize("ttl", [1, 900, 1799, 1799.5, 1799.99, 1800])
def test_preview_window_within_thirty_minutes_is_accepted(ttl):
    assert policy.check_preview_window(ttl) == float(ttl)


@pytest.mark.parametrize("ttl", [1800.5, 1801, 3600])
def test_preview_window_at_or_over_thirty_minutes_is_rejected(ttl):
    with pytest.raises(PolicyError) as excinfo:
        policy.check_preview_window(ttl)
    assert excinfo.value.status_code == 400
    assert excinfo.value.code == "PREVIEW_TTL_TOO_LONG"


@pytest.mark.parametrize("ttl", [0, 0.5, -1, "abc", None])
def test_preview_window_below_one_second_or_not_a_number_is_rejected(ttl):
    with pytest.raises(PolicyError) as excinfo:
        policy.check_preview_window(ttl)
    assert excinfo.value.code == "PREVIEW_TTL_INVALID"

# ---------- 两类 409 的判定顺序（离线锁死） ----------

ALL = policy.permissions_for(["site.admin"])


@pytest.mark.parametrize(
    ("status", "expected_version", "code", "conflict_type"),
    [
        ("draft", 7, "INVALID_STATE", "state"),
        ("published", 7, "INVALID_STATE", "state"),
        ("draft", 6, "INVALID_STATE", "state"),
        ("in_review", 6, "VERSION_CONFLICT", "version"),
    ],
)
def test_enforce_reports_state_before_version(status, expected_version, code, conflict_type):
    """先状态后版本：draft + 陈旧版本报 state，in_review + 陈旧版本报 version。"""
    with pytest.raises(PolicyError) as excinfo:
        policy.enforce("approve", status, current_version=7, expected_version=expected_version, permissions=ALL)
    assert excinfo.value.status_code == 409
    assert excinfo.value.code == code
    assert excinfo.value.as_detail()["conflict_type"] == conflict_type


def test_enforce_checks_permission_first():
    with pytest.raises(PolicyError) as excinfo:
        policy.enforce("approve", "draft", current_version=7, expected_version=3, permissions=policy.permissions_for(["site.editor"]))
    assert excinfo.value.status_code == 403
    assert excinfo.value.code == "PERMISSION_DENIED"


def test_enforce_passes_when_everything_matches():
    assert policy.enforce("approve", "in_review", current_version=7, expected_version=7, permissions=ALL) is None


def test_conflict_type_is_not_shared_between_the_two_codes():
    with pytest.raises(PolicyError) as version_exc:
        policy.check_version(current=7, expected=6)
    with pytest.raises(PolicyError) as state_exc:
        policy.check_transition("approve", "draft")
    assert version_exc.value.as_detail()["conflict_type"] == policy.CONFLICT_VERSION
    assert state_exc.value.as_detail()["conflict_type"] == policy.CONFLICT_STATE

# ---------- 一次性 schema 清理守卫 ----------


class _Row:
    def __init__(self, value):
        self._value = value

    def scalar_one(self):
        return self._value


class _RecordingConn:
    """只记录 SQL，不连库；执行 DROP 视为守卫失败。"""

    def __init__(self, database="cms_dev", current_schema="cms_ci_0123abcd", forbid_drop=True):
        self.sql: list[str] = []
        self._database = database
        self._current = current_schema
        self._forbid_drop = forbid_drop

    def execute(self, statement):
        sql = str(statement)
        if self._forbid_drop and sql.strip().upper().startswith("DROP"):
            raise AssertionError("守卫未通过时不得执行 DROP")
        self.sql.append(sql)
        if "current_database" in sql:
            return _Row(self._database)
        if "current_schema" in sql:
            return _Row(self._current)
        return _Row(None)


@pytest.mark.parametrize("bad_schema", ["public", "prod", "cms_ci_short", "cms_test_0123abcd"])
def test_cleanup_guard_refuses_non_disposable_schema(bad_schema):
    conn = _RecordingConn()
    with pytest.raises(UnsafeSchemaError, match="拒绝清理"):
        drop_guarded_schema(conn, bad_schema, "cms_dev")
    assert conn.sql == [], "白名单拒绝必须发生在任何 SQL 之前"


def test_cleanup_guard_refuses_database_mismatch():
    conn = _RecordingConn(database="prod_main")
    with pytest.raises(UnsafeSchemaError, match="current_database"):
        drop_guarded_schema(conn, "cms_ci_0123abcd", "cms_dev")
    assert not any(sql.strip().upper().startswith("DROP") for sql in conn.sql)


def test_cleanup_guard_issues_one_cascade_drop_after_checks():
    conn = _RecordingConn(forbid_drop=False)
    drop_guarded_schema(conn, "cms_ci_0123abcd", "cms_dev")
    drops = [sql for sql in conn.sql if sql.strip().upper().startswith("DROP")]
    assert len(drops) == 1
    assert "CASCADE" in drops[0].upper()
