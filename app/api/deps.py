"""路由依赖：会话、时钟。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timezone

from fastapi import Request
from sqlalchemy.orm import Session


def utc_now() -> datetime:
    return datetime.now(tz=timezone.utc)


def get_session(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()


def get_clock(request: Request) -> Callable[[], datetime]:
    return request.app.state.clock
