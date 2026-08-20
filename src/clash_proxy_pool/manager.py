"""Thread-safe in-memory pool state machine."""

from __future__ import annotations

import logging
import random
import threading
import uuid
from dataclasses import replace
from datetime import datetime

from .config import ProxyInfo, PoolStats

logger = logging.getLogger(__name__)


class PoolManager:
    """Owns proxy state transitions. All public methods are thread-safe."""

    def __init__(self, proxies: list[ProxyInfo]):
        self._proxies = {p.proxy_id: p for p in proxies}
        self._lock = threading.Lock()

    def acquire(self, shared: bool = False) -> ProxyInfo | None:
        with self._lock:
            if not self._proxies:
                return None
            if shared:
                p = random.choice(list(self._proxies.values()))
                return replace(p)
            available = [p for p in self._proxies.values() if p.status == "available"]
            if not available:
                return None
            p = random.choice(available)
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
            p.acquired_at = None
            p.usage_count += 1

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
            return PoolStats(
                total=total,
                available=total - in_use,
                in_use=in_use,
                total_usage_count=sum(p.usage_count for p in self._proxies.values()),
            )
