"""revalidate webhook 接收端的 nonce 防重放：nonce 单次消费，TTL 300 秒。

真实部署里 webhook 由官网前端接收；本模块把「接收端必须做的那一步」实现成可直接挂上去的
存储（默认进程内字典，可换成 Redis 实现同一接口），并给出标准处理顺序：
  2) 校验时间戳是否落在 [now - 300, now + 5]（超前容差 5 秒，只吸收 NTP 漂移）；
  3) 校验签名（时间戳 + nonce + 请求体）；
  4) 消费 nonce：首次到达登记并放行，300 秒内同 nonce 第二次到达 -> 409 REVALIDATE_NONCE_REPLAYED。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

NONCE_TTL_SECONDS = 300
MAX_CLOCK_SKEW_SECONDS = 5


@dataclass(frozen=True)
class ReplayDecision:
    accepted: bool
    status_code: int
    code: str | None
    reason: str


class NonceStore:
    """进程内 nonce 集合：值是该 nonce 的过期时刻；线程安全，惰性清理过期项。

    换成 Redis 时实现同样的 `consume(nonce, now) -> ReplayDecision`（SET key NX EX 300 即可）。
    """

    def __init__(self, ttl_seconds: int = NONCE_TTL_SECONDS, clock: Callable[[], float] = time.time) -> None:
        self._ttl = ttl_seconds
        self._clock = clock
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def _sweep(self, now: float) -> None:
        for key, expires_at in list(self._seen.items()):
            if expires_at <= now:
                del self._seen[key]

    def consume(self, nonce: str, now: float | None = None) -> ReplayDecision:
        current = self._clock() if now is None else now
        with self._lock:
            self._sweep(current)
            if nonce in self._seen:
                return ReplayDecision(False, 409, "REVALIDATE_NONCE_REPLAYED", f"nonce 已在 {self._ttl}s 内消费过")
            self._seen[nonce] = current + self._ttl
            return ReplayDecision(True, 200, None, "accepted")

    def __len__(self) -> int:
        return len(self._seen)


def check_timestamp(timestamp: str, now: float, max_skew: int = MAX_CLOCK_SKEW_SECONDS) -> ReplayDecision:
    """时间戳必须可解析且落在 [now - NONCE_TTL_SECONDS, now + max_skew]。"""
    try:
        value = int(timestamp)
    except (TypeError, ValueError):
        return ReplayDecision(False, 400, "REVALIDATE_TIMESTAMP_INVALID", "时间戳不是整数秒")
    if value < now - NONCE_TTL_SECONDS:
        return ReplayDecision(False, 400, "REVALIDATE_TIMESTAMP_STALE", f"时间戳早于 now-{NONCE_TTL_SECONDS}s")
    if value > now + max_skew:
        return ReplayDecision(False, 400, "REVALIDATE_TIMESTAMP_INVALID", f"时间戳超前 {max_skew}s 以上")
    return ReplayDecision(True, 200, None, "accepted")


def accept_revalidate(
    *,
    timestamp: str,
    nonce: str,
    signature_ok: bool,
    store: NonceStore,
    now: float | None = None,
    log: Callable[[str], None] | None = None,
) -> ReplayDecision:
    """接收端标准顺序：时间戳 -> 签名 -> 消费 nonce；重放返回 409 并记日志。"""
    current = time.time() if now is None else now
    decision = check_timestamp(timestamp, current)
    if not decision.accepted:
        return decision
    if not signature_ok:
        return ReplayDecision(False, 401, "REVALIDATE_SIGNATURE_INVALID", "签名不匹配")
    decision = store.consume(nonce, current)
    if not decision.accepted and log is not None:
        log(f"revalidate replay rejected nonce={nonce} ts={timestamp}")
    return decision
