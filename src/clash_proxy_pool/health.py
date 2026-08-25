"""健康检查：经池 listener 探测节点可用性（并发多目标，先到 2xx 者胜）。"""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from .probe import request_through_proxy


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
