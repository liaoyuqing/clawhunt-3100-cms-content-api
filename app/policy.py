"""内容策略的纯决策层：不连库、不依赖框架，只吃普通值与 dataclass，返回普通值或抛 PolicyError。

真库路径（app/services/workflow.py、app/api/site_admin.py）与离线自检、纯单测共用这里的规则，
保证「草稿 → 提交 → 审核 → 发布 → 回滚」的状态机、乐观锁号语义、回滚目标校验与权限矩阵只有一份实现。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable

# ---------- 状态机 ----------

DRAFT = "draft"
IN_REVIEW = "in_review"
PUBLISHED = "published"
ARCHIVED = "archived"

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "submit": frozenset({DRAFT}),
    "approve": frozenset({IN_REVIEW}),
    "reject": frozenset({IN_REVIEW}),
    "archive": frozenset({DRAFT, PUBLISHED}),
    "rollback": frozenset({DRAFT, IN_REVIEW, PUBLISHED}),
}

# 每个动作要求的权限；与 app/api 路由上的 require(...) 一一对应。
ACTION_PERMISSIONS: dict[str, str] = {
    "submit": "content.submit",
    "approve": "content.publish",
    "reject": "content.review",
    "archive": "content.archive",
    "rollback": "content.edit",
    "preview": "content.preview",
}

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "site.admin": frozenset(
        {
            "content.read",
            "content.edit",
            "content.submit",
            "content.review",
            "content.publish",
            "content.archive",
            "content.preview",
            "media.write",
        }
    ),
    "site.editor": frozenset({"content.read", "content.edit", "content.submit", "content.preview", "media.write"}),
    "site.publisher": frozenset(
        {"content.read", "content.review", "content.publish", "content.archive", "content.preview"}
    ),
    "site.viewer": frozenset({"content.read"}),
}

PREVIEW_MAX_WINDOW_SECONDS = 1800


@dataclass(frozen=True)
class PolicyError(Exception):
    """策略拒绝：带 HTTP 状态与机器可读 code，调用方直接映射成 API 错误。"""

    status_code: int
    code: str
    message: str
    extra: dict[str, Any] = field(default_factory=dict)

    def as_detail(self) -> dict[str, Any]:
        detail = {"code": self.code, "message": self.message}
        detail.update(self.extra)
        return detail


def permissions_for(roles: Iterable[str]) -> frozenset[str]:
    granted: set[str] = set()
    for role in roles:
        granted |= ROLE_PERMISSIONS.get(role, frozenset())
    return frozenset(granted)


def check_permission(action: str, permissions: Iterable[str]) -> None:
    required = ACTION_PERMISSIONS[action]
    if required not in frozenset(permissions):
        raise PolicyError(403, "PERMISSION_DENIED", f"缺少权限 {required}", {"required": required})


def check_org(page_org_id: uuid.UUID, staff_org_id: uuid.UUID) -> None:
    """跨组织一律当作不存在（404），不泄漏其它组织是否有该页面。"""
    if page_org_id != staff_org_id:
        raise PolicyError(404, "PAGE_NOT_FOUND", "页面不存在")


# 两类 409 靠 conflict_type 区分：version = 乐观锁版本不符，state = 状态机不允许该动作。
# 判定顺序固定为「先版本、后状态」（见 enforce()），保证版本冲突不会被状态冲突掩盖。
CONFLICT_VERSION = "version"
CONFLICT_STATE = "state"


def check_version(current: int, expected: int) -> None:
    """AC4：乐观锁号。请求携带的 version 落后（或超前）于当前值即 409 / conflict_type=version。"""
    if current != expected:
        raise PolicyError(
            409,
            "VERSION_CONFLICT",
            "页面已被他人修改，请拉取最新版本后重试",
            {"conflict_type": CONFLICT_VERSION, "current_version": current, "expected_version": expected},
        )


def check_transition(action: str, status: str) -> None:
    """状态机：动作只允许在特定状态发起，否则 409 / conflict_type=state。"""
    allowed = ALLOWED_TRANSITIONS[action]
    if status not in allowed:
        raise PolicyError(
            409,
            "INVALID_STATE",
            f"{action} 只允许 {'/'.join(sorted(allowed))} 状态，当前为 {status}",
            {"conflict_type": CONFLICT_STATE, "current_status": status},
        )


def enforce(
    action: str,
    status: str,
    current_version: int,
    expected_version: int,
    permissions: Iterable[str],
) -> None:
    """写操作的统一判定顺序：权限 → 版本 → 状态，三类互不掩盖。

    顺序是契约的一部分：版本不符时直接报 version 冲突，不再暴露状态冲突，
    避免调用方把「别人先改了」误判成「状态不允许」而白等状态变化。
    """
    check_permission(action, permissions)
    check_version(current_version, expected_version)
    check_transition(action, status)


def next_status(action: str) -> str:
    return {"submit": IN_REVIEW, "approve": PUBLISHED, "reject": DRAFT, "archive": ARCHIVED, "rollback": DRAFT}[action]


def check_rollback_target(target_version: int, published_versions: Iterable[int]) -> None:
    """AC6：回滚目标必须是已发布快照，查不到就 404，绝不回退到草稿。"""
    published = sorted(published_versions)
    if target_version not in published:
        raise PolicyError(
            404,
            "REVISION_NOT_FOUND",
            f"页面不存在版本 {target_version} 的已发布快照",
            {"version": target_version, "published_versions": published},
        )


def publish_versions(current_version: int) -> tuple[int, int]:
    """approve 时页面级 version 与线上 live_version 取同一个新值（AC4 与 approve「version 加 1」的和解点）。"""
    return current_version, current_version + 1


def check_preview_window(ttl: Any, max_window: int = PREVIEW_MAX_WINDOW_SECONDS) -> float:
    """预览令牌窗口：必须是 1..1800 秒之间的数字（允许小数秒），超出即拒绝。"""
    from .preview import PreviewTokenError, parse_ttl_seconds

    try:
        ttl_seconds = float(parse_ttl_seconds(ttl))
    except PreviewTokenError as exc:
        raise PolicyError(exc.status_code, exc.code, exc.message) from exc
    if ttl_seconds > max_window:
        raise PolicyError(422, "PREVIEW_TTL_TOO_LONG", f"预览令牌有效期超过 {max_window} 秒（30 分钟）")
    return ttl_seconds
