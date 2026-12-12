"""预览端点 DB 级分钟限流：按页聚合，与令牌无关。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..models import PreviewAccess

PREVIEW_RATE_LIMIT = 60


def consume_preview_access(session: Session, page_id: uuid.UUID, now: datetime) -> int:
    """原子 UPSERT，返回本分钟累计次数；并发请求由数据库行锁串行化。"""
    bucket = now.replace(second=0, microsecond=0)
    statement = (
        insert(PreviewAccess)
        .values(page_id=page_id, minute_bucket=bucket, hits=1)
        .on_conflict_do_update(
            index_elements=[PreviewAccess.page_id, PreviewAccess.minute_bucket],
            set_={"hits": PreviewAccess.hits + 1},
        )
        .returning(PreviewAccess.hits)
    )
    hits = int(session.execute(statement).scalar_one())
    session.commit()
    return hits
