"""预览令牌 nonce 的一次性消费：数据库主键冲突即重放，多 worker 共享同一张表。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import PreviewNonce
from ..preview import MAX_TTL_SECONDS


def consume_preview_nonce(session: Session, nonce: str, now: datetime) -> bool:
    """先清理过期行，再原子 INSERT；主键冲突说明该 nonce 已被消费，返回 False（调用方 401）。"""
    if not nonce:
        return False
    session.execute(delete(PreviewNonce).where(PreviewNonce.expires_at <= now))
    session.add(PreviewNonce(nonce=nonce, expires_at=now + timedelta(seconds=MAX_TTL_SECONDS)))
    try:
        session.commit()
        return True
    except IntegrityError:
        session.rollback()
        return False
