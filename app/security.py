"""员工身份与内容管理权限（S2-IAM 的本地桩，接口边界在 StaffDirectory）。"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Protocol

from fastapi import Header, HTTPException, Request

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


@dataclass(frozen=True)
class StaffPrincipal:
    id: uuid.UUID
    org_id: uuid.UUID
    roles: tuple[str, ...]
    display_name: str = ""

    @property
    def permissions(self) -> frozenset[str]:
        granted: set[str] = set()
        for role in self.roles:
            granted |= ROLE_PERMISSIONS.get(role, frozenset())
        return frozenset(granted)


class StaffDirectory(Protocol):
    """S2-IAM 对接点：把一次性员工令牌换成 StaffPrincipal。"""

    def resolve(self, token: str | None) -> StaffPrincipal | None: ...


@dataclass
class StubStaffDirectory:
    entries: dict[str, StaffPrincipal] = field(default_factory=dict)

    @classmethod
    def from_json(cls, raw: str) -> "StubStaffDirectory":
        entries: dict[str, StaffPrincipal] = {}
        for item in json.loads(raw or "[]"):
            entries[item["token"]] = StaffPrincipal(
                id=uuid.UUID(item["id"]),
                org_id=uuid.UUID(item["org_id"]),
                roles=tuple(item.get("roles", ())),
                display_name=item.get("display_name", ""),
            )
        return cls(entries=entries)

    def resolve(self, token: str | None) -> StaffPrincipal | None:
        if not token:
            return None
        return self.entries.get(token)


def require(permission: str):
    """依赖工厂：校验员工登录与单个内容权限。"""

    def dependency(
        request: Request,
        x_staff_token: str | None = Header(default=None, alias="X-Staff-Token"),
    ) -> StaffPrincipal:
        directory: StaffDirectory = request.app.state.staff_directory
        staff = directory.resolve(x_staff_token)
        if staff is None:
            raise HTTPException(
                status_code=401,
                detail={"code": "UNAUTHENTICATED", "message": "缺少有效的员工登录凭据"},
            )
        if permission not in staff.permissions:
            raise HTTPException(
                status_code=403,
                detail={"code": "PERMISSION_DENIED", "message": f"缺少权限 {permission}", "required": permission},
            )
        return staff

    return dependency
