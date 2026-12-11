"""应用装配：配置、数据库、路由、错误形状。"""

from __future__ import annotations

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .api import public, site_admin
from .api.deps import utc_now
from .config import Settings, get_settings
from .db import build_engine, build_session_factory
from .revalidate import RevalidateClient
from .security import StaffDirectory, StubStaffDirectory

DESCRIPTION = """官网内容管理后台接口：草稿、审核、发布、版本归档与回滚、预览令牌、发布后按路径重新生成。"""


def include_routers(app: FastAPI) -> None:
    """挂载两条路由：admin 走员工凭据 + 权限，public 的预览端点只凭签名令牌。"""
    app.include_router(site_admin.router)
    app.include_router(public.router)


def _validation_items(exc: RequestValidationError) -> list[dict]:
    items: list[dict] = []
    for error in exc.errors():
        items.append(
            {
                "loc": [str(part) for part in error.get("loc", ())],
                "msg": str(error.get("msg", "")),
                "type": str(error.get("type", "")),
            }
        )
    return items


def create_app(
    settings: Settings | None = None,
    *,
    staff_directory: StaffDirectory | None = None,
    clock=None,
    revalidate_transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    # 启动即校验：secret 只从环境变量读取，缺失/空白/占位值直接 RuntimeError，绝不使用默认密钥。
    settings = settings or get_settings()
    engine = build_engine(settings)
    app = FastAPI(title="会员空间平台 · 官网内容管理接口", version="1.0.0", description=DESCRIPTION)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = build_session_factory(engine)
    app.state.staff_directory = staff_directory or StubStaffDirectory.from_json(settings.staff_stub_json)
    app.state.clock = clock or utc_now
    app.state.revalidate_client = RevalidateClient(
        settings.site_revalidate_url,
        settings.site_revalidate_secret,
        timeout=settings.revalidate_timeout_seconds,
        transport=revalidate_transport,
    )
    include_routers(app)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "detail": {
                    "code": "VALIDATION_ERROR",
                    "message": "请求体校验失败",
                    "errors": _validation_items(exc),
                }
            },
        )

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.on_event("shutdown")
    def dispose_engine() -> None:
        engine.dispose()

    return app
