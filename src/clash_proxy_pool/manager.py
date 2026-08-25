"""Thread-safe in-memory pool state machine."""

from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import replace
from datetime import datetime

from .config import ProxyInfo, PoolStats

logger = logging.getLogger(__name__)


def pick_by_usage_time(
    proxies: list[ProxyInfo], exclude_urls: set[str] | None = None
) -> ProxyInfo | None:
    """从 proxies 中挑最早被使用的（acquired_at 最小，未使用过的优先），排除 exclude_urls 中的地址。"""
    excluded = exclude_urls or set()
    candidates = [p for p in proxies if p.address not in excluded]
    if not candidates:
        return None
    return min(candidates, key=lambda p: p.acquired_at or datetime.min)


class PoolManager:
    """Owns proxy state transitions. All public methods are thread-safe."""

    def __init__(self, proxies: list[ProxyInfo]):
        self._proxies = {p.proxy_id: p for p in proxies}
        self._lock = threading.Lock()

    def acquire(
        self, shared: bool = False, exclude_urls: set[str] | None = None
    ) -> ProxyInfo | None:
        with self._lock:
            if not self._proxies:
                return None
            if shared:
                p = pick_by_usage_time(list(self._proxies.values()), exclude_urls)
                return replace(p) if p is not None else None
            available = [p for p in self._proxies.values() if p.status == "available"]
            p = pick_by_usage_time(available, exclude_urls)
            if p is None:
                return None
            p.status = "in_use"
            p.held_by = uuid.uuid4().hex  # 持有标记，MVP 不校验
            p.acquired_at = datetime.now()
            return replace(p)

    def release(self, proxy: ProxyInfo | str) -> None:
        pid = proxy.proxy_id if isinstance(proxy, ProxyInfo) else proxy
        with self._lock:
            p = self._proxies.get(pid)
            if p is None:
                logger.warning("release: unknown proxy id %r, ignored", pid)
                return
            if p.status == "available":
                logger.warning("release: proxy %r already available, no-op", pid)
                return
            p.status = "available"
            p.held_by = None
            # acquired_at 保留为"上次使用时间"，release 不清零
            p.usage_count += 1

    def mark_down(self, proxy_id: str) -> None:
        """仅 available → down；其余状态或未知 id 一律 no-op。"""
        with self._lock:
            p = self._proxies.get(proxy_id)
            if p is None or p.status != "available":
                return
            p.status = "down"

    def mark_up(self, proxy_id: str) -> None:
        """仅 down → available；其余状态或未知 id 一律 no-op。"""
        with self._lock:
            p = self._proxies.get(proxy_id)
            if p is None or p.status != "down":
                return
            p.status = "available"

    def set_real_ip(self, proxy_id: str, ip: str) -> None:
        with self._lock:
            p = self._proxies.get(proxy_id)
            if p is not None:
                p.real_ip = ip

    def list_proxies(self) -> list[ProxyInfo]:
        with self._lock:
            return [replace(p) for p in self._proxies.values()]

    def stats(self) -> PoolStats:
        with self._lock:
            total = len(self._proxies)
            in_use = sum(1 for p in self._proxies.values() if p.status == "in_use")
            down = sum(1 for p in self._proxies.values() if p.status == "down")
            return PoolStats(
                total=total,
                available=total - in_use - down,
                in_use=in_use,
                down=down,
                total_usage_count=sum(p.usage_count for p in self._proxies.values()),
            )
