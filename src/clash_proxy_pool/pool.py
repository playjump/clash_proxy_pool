"""Public facade: ProxyPool wires fetcher, plan builder, controller, and manager."""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import (
    MihomoError,
    PoolAlreadyExistsError,
    PoolClosedError,
    PoolConfig,
    ProxyInfo,
    PoolStats,
    SubscriptionError,
)
from .fetcher import FetchedNode, SubscriptionFetcher
from .health import HealthChecker
from .manager import PoolManager
from .mihomo import MihomoController, build_mihomo_plan, ensure_mihomo_bin
from .probe import probe_real_ip

logger = logging.getLogger(__name__)

_active_pools: set[str] = set()
_registry_lock = threading.Lock()


def _acquire_pool_slot(pool_id: str) -> None:
    with _registry_lock:
        if _active_pools:
            raise PoolAlreadyExistsError("only one ProxyPool instance per process is allowed")
        _active_pools.add(pool_id)


def _release_pool_slot(pool_id: str) -> None:
    with _registry_lock:
        _active_pools.discard(pool_id)


class ProxyPool:
    """Thread-safe proxy pool backed by a single mihomo child process."""

    def __init__(
        self,
        config: PoolConfig,
        fetcher: SubscriptionFetcher | None = None,
        probe_real_ip: bool = False,
    ):
        self._config = config
        self._closed = False
        self._health: HealthChecker | None = None
        self._pool_id = uuid.uuid4().hex[:8]
        _acquire_pool_slot(self._pool_id)
        try:
            self._failed_subs = 0
            subs: list[list[FetchedNode]] = []
            fetcher = fetcher or SubscriptionFetcher()
            for url in config.sub_urls:
                try:
                    subs.append(fetcher.fetch(url))
                except Exception as e:  # noqa: BLE001 - one bad subscription must not kill the pool
                    self._failed_subs += 1
                    logger.warning("subscription %s failed: %s", url, e)
            if not subs:
                raise SubscriptionError(f"all {len(config.sub_urls)} subscriptions failed")

            bin_path = ensure_mihomo_bin(config.mihomo_bin)
            plan = build_mihomo_plan(subs, config.listen_host, config.listen_port_start, config.max_ips)
            if not plan.proxies:
                raise SubscriptionError("no usable proxies found in subscriptions")
            self._controller = MihomoController.create(plan, bin_path, self._pool_id)
            self._controller.start()
            self._manager = PoolManager(plan.proxies)
            # 探测放后台线程：创建不阻塞，real_ips_ready 在全部完成（或未启用）时置位
            self.real_ips_ready = threading.Event()
            if probe_real_ip:
                threading.Thread(
                    target=self._probe_real_ips, daemon=True, name="real-ip-probe"
                ).start()
            else:
                self.real_ips_ready.set()
            if config.health_check:
                self._health = HealthChecker(
                    self._manager, self._controller.is_alive, config
                )
                self._health.start()
        except BaseException:
            _release_pool_slot(self._pool_id)
            raise

    def acquire(
        self, shared: bool = False, exclude_urls: set[str] | None = None
    ) -> ProxyInfo | None:
        self._ensure_open()
        if not self._controller.is_alive():
            raise MihomoError("mihomo process exited unexpectedly")
        return self._manager.acquire(shared=shared, exclude_urls=exclude_urls)

    def release(self, proxy: ProxyInfo | str) -> None:
        self._ensure_open()
        self._manager.release(proxy)

    def list_proxies(self) -> list[ProxyInfo]:
        self._ensure_open()
        return self._manager.list_proxies()

    def stats(self) -> PoolStats:
        self._ensure_open()
        s = self._manager.stats()
        s.failed_subscriptions = self._failed_subs
        return s

    async def wait_real_ips(self) -> None:
        """Wait until every real-IP probe finished; returns once all are done."""
        self._ensure_open()
        await asyncio.to_thread(self.real_ips_ready.wait)

    def _probe_real_ips(self) -> None:
        """Background pass: probe every proxy's exit IP in parallel, then set the event."""
        try:
            proxies = self._manager.list_proxies()
            if not proxies:
                return
            # ThreadPoolExecutor 线程为 daemon（3.9+），池关闭后不会卡解释器退出
            with ThreadPoolExecutor(max_workers=len(proxies)) as ex:
                futures = [ex.submit(probe_real_ip, p.url) for p in proxies]
                for p, fut in zip(proxies, futures):
                    try:
                        ip = fut.result()
                    except Exception as e:  # noqa: BLE001 - 探测失败绝不能影响池
                        logger.warning("real-ip probe failed for %s: %s", p.proxy_id, e)
                        continue
                    if ip:
                        self._manager.set_real_ip(p.proxy_id, ip)
                    else:
                        logger.warning("real-ip probe returned no IP for %s", p.proxy_id)
        finally:
            # 全部探测结束（无论成功与否）即置位；探测自带超时，事件必然触发
            self.real_ips_ready.set()

    def is_alive(self) -> bool:
        return not self._closed and self._controller.is_alive()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._health is not None:
            self._health.stop()
        try:
            self._controller.stop()
        finally:
            _release_pool_slot(self._pool_id)

    def _ensure_open(self) -> None:
        if self._closed:
            raise PoolClosedError("pool is closed")

    def __enter__(self) -> "ProxyPool":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
