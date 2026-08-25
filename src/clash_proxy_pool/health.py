"""健康检查：经池 listener 探测节点可用性（并发多目标，先到 2xx 者胜）。"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from .config import PoolConfig, ProxyInfo
from .probe import request_through_proxy

logger = logging.getLogger(__name__)


def _is_success(resp) -> bool:
    return resp is not None and resp.status_code < 300


def probe_any(proxy_url: str, targets: list[str], timeout: float) -> bool:
    """并发探测全部目标，先到 2xx 者胜；全部失败返回 False。

    胜出后其余 future 尽力而为取消：未发出的直接取消，飞行中的请求
    （requests 语义）自行运行至 timeout 后被回收，结果丢弃。
    """
    if not targets:
        return False
    executor = ThreadPoolExecutor(max_workers=len(targets))
    try:
        futures = [
            executor.submit(request_through_proxy, url, proxy_url, timeout)
            for url in targets
        ]
        pending: list = futures
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                try:
                    ok = _is_success(future.result())
                except Exception:
                    # 飞行中请求的意外异常视为该目标失败，绝不向外抛出
                    ok = False
                if ok:
                    for f in pending:
                        f.cancel()
                    return True
        return False
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


class HealthChecker:
    """后台轮询：对 available/down 代理经 listener 探测，连续失败标 down，成功即恢复。"""

    def __init__(self, manager, is_mihomo_alive, config: PoolConfig):
        self._manager = manager
        self._is_mihomo_alive = is_mihomo_alive
        self._config = config
        self._failures: dict[str, int] = {}
        self._mihomo_alive: bool | None = None  # 上一轮观测的 mihomo 存活状态（None=尚未观测）
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="health-checker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self._config.health_check_timeout + 1)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.check_once()
            except Exception:  # noqa: BLE001 - 检查线程绝不因单轮异常退出
                logger.exception("health check round failed")
            self._stop.wait(self._config.health_check_interval)

    def check_once(self) -> None:
        """跑一轮：mihomo 不活则跳过；对 available/down 代理并发探测并更新状态。"""
        if not self._is_mihomo_alive():
            if self._mihomo_alive is not False:
                logger.warning("health check skipped: mihomo process not alive")
            else:
                logger.debug("health check skipped: mihomo process not alive")
            self._mihomo_alive = False
            return
        if self._mihomo_alive is False:
            logger.info("health check resumed: mihomo process alive")
        self._mihomo_alive = True
        targets = self._config.health_check_targets
        if not targets:
            logger.warning("health check skipped: no targets configured")
            return
        proxies = [
            p for p in self._manager.list_proxies() if p.status in ("available", "down")
        ]
        if not proxies:
            logger.warning("health check skipped: no proxies to probe")
            return
        executor = ThreadPoolExecutor(max_workers=self._config.health_check_concurrency)
        try:
            # 逐个提交并检查 stop：close 之后不再追加新探测，本轮尽快收敛
            futures = {}
            for p in proxies:
                if self._stop.is_set():
                    break
                futures[executor.submit(
                    probe_any, p.url, targets, self._config.health_check_timeout
                )] = p
            for future, p in futures.items():
                ok = future.result()
                if self._stop.is_set():
                    break
                self._apply_result(p, ok)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        # 一轮完整跑完才剪除已不在快照中的失败计数（代理集当前静态，纯防御）
        if not self._stop.is_set():
            seen = {p.proxy_id for p in proxies}
            for pid in [pid for pid in self._failures if pid not in seen]:
                del self._failures[pid]

    def _apply_result(self, proxy: ProxyInfo, ok: bool) -> None:
        if ok:
            self._failures[proxy.proxy_id] = 0
            if proxy.status == "down":
                self._manager.mark_up(proxy.proxy_id)
            return
        n = self._failures.get(proxy.proxy_id, 0) + 1
        self._failures[proxy.proxy_id] = n
        if n >= self._config.health_check_max_failures:
            self._manager.mark_down(proxy.proxy_id)
