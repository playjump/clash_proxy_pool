# 代理健康状态检查 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给代理池加后台健康检查：经 listener 并发探测 gstatic+小米双 204 目标（先到 2xx 者胜），连续失败标 `down` 并从 acquire 排除，探测通过自动恢复。

**Architecture:** 新增 `health.py` 模块（`probe_any` 纯函数 + `HealthChecker` daemon 线程），`probe.py` 抽取公共请求 helper 复用；`PoolManager` 增加 down 状态流转与计数；`ProxyPool` 负责启动/停止检查线程；CLI 显示 down 状态。

**Tech Stack:** Python >=3.10，requests（零新增依赖），threading/ThreadPoolExecutor（不用 asyncio），pytest。

**Spec:** `docs/superpowers/specs/2026-08-25-health-check-design.md`

## Global Constraints

- Python >= 3.10；零新增第三方依赖（探测复用 requests，模式同 `probe.py`）
- 探测请求必须显式传 `proxies={"http": proxy_url, "https": proxy_url}` 覆盖环境代理（LAN Clash 偶发拒连怪癖，沿用 probe.py 已有做法）
- 默认配置：interval=30.0 / timeout=5.0 / concurrency=8 / max_failures=2 / 双目标（gstatic + miui），`health_check=False` 默认关闭（行为不变）
- 所有 `PoolManager` 公开方法保持线程安全
- `ProxyInfo.status` 是字符串："available" / "in_use" / "down"
- 测试命令统一用项目 venv：`.venv/bin/python -m pytest tests/<file> -v`

---

### Task 1: PoolConfig 健康检查字段 + PoolStats.down

**Files:**
- Modify: `src/clash_proxy_pool/config.py:5,31-38,56-63`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `PoolConfig.health_check: bool = False`、`health_check_interval: float = 30.0`、`health_check_timeout: float = 5.0`、`health_check_concurrency: int = 8`、`health_check_targets: list[str]`（默认双目标）、`health_check_max_failures: int = 2`；`PoolStats.down: int = 0`

- [ ] **Step 1: 写失败测试**

`tests/test_config.py` 末尾追加：

```python
def test_pool_config_health_defaults():
    c = PoolConfig(sub_urls=["https://example.com/sub"])
    assert c.health_check is False
    assert c.health_check_interval == 30.0
    assert c.health_check_timeout == 5.0
    assert c.health_check_concurrency == 8
    assert c.health_check_targets == [
        "http://www.gstatic.com/generate_204",
        "http://connect.rom.miui.com/generate_204",
    ]
    assert c.health_check_max_failures == 2


def test_pool_stats_down_default():
    s = PoolStats()
    assert s.down == 0
```

- [ ] **Step 2: 验证失败**

Run: `.venv/bin/python -m pytest tests/test_config.py -v`
Expected: 新测试 FAIL（AttributeError: 'PoolConfig' object has no attribute 'health_check'）

- [ ] **Step 3: 实现**

`config.py` 第 5 行改为 `from dataclasses import dataclass, field`；`PoolConfig` 末尾加：

```python
    mihomo_bin: Path | None = None
    health_check: bool = False
    health_check_interval: float = 30.0
    health_check_timeout: float = 5.0
    health_check_concurrency: int = 8
    health_check_targets: list[str] = field(default_factory=lambda: [
        "http://www.gstatic.com/generate_204",
        "http://connect.rom.miui.com/generate_204",
    ])
    health_check_max_failures: int = 2
```

`PoolStats` 在 `in_use: int = 0` 后加 `down: int = 0`：

```python
@dataclass
class PoolStats:
    total: int = 0
    available: int = 0
    in_use: int = 0
    down: int = 0
    total_usage_count: int = 0
    failed_subscriptions: int = 0
```

- [ ] **Step 4: 验证通过**

Run: `.venv/bin/python -m pytest tests/test_config.py -v`
Expected: 全部 PASS

- [ ] **Step 5: 提交**

```bash
git add src/clash_proxy_pool/config.py tests/test_config.py
git commit -m "feat: add health check config fields and PoolStats.down"
```

---

### Task 2: probe.py 抽取 request_through_proxy 公共 helper

**Files:**
- Modify: `src/clash_proxy_pool/probe.py:40-66`
- Test: `tests/test_probe.py`

**Interfaces:**
- Produces: `request_through_proxy(url: str, proxy_url: str, timeout: float) -> requests.Response | None` —— 经 `proxy_url` 发 GET；传输层失败/超时返回 None，HTTP 状态码由调用方判断（不抛异常）
- Consumes: Task 4 的 `probe_any`、Task 6 的 `HealthChecker`、现有 `probe_real_ip` 全部经它发请求

- [ ] **Step 1: 写失败测试**

`tests/test_probe.py` 追加（复用文件里已有的 `FakeResp`）：

```python
def test_request_through_proxy_returns_response(monkeypatch):
    captured = {}

    def get(url, **kwargs):
        captured.update(url=url, proxies=kwargs.get("proxies"), timeout=kwargs.get("timeout"))
        return FakeResp("ok", status=204)

    monkeypatch.setattr(requests, "get", get)
    resp = probe.request_through_proxy("http://t/g", "http://127.0.0.1:1", 3.0)
    assert resp.status == 204
    assert captured["proxies"] == {"http": "http://127.0.0.1:1", "https": "http://127.0.0.1:1"}
    assert captured["timeout"] == 3.0


def test_request_through_proxy_returns_none_on_error(monkeypatch):
    def get(url, **kwargs):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(requests, "get", get)
    assert probe.request_through_proxy("http://t/g", "http://127.0.0.1:1", 3.0) is None
```

- [ ] **Step 2: 验证失败**

Run: `.venv/bin/python -m pytest tests/test_probe.py -v`
Expected: 新测试 FAIL（AttributeError: module 'clash_proxy_pool.probe' has no attribute 'request_through_proxy'）

- [ ] **Step 3: 实现**

`probe.py` 中新增 helper，并重构 `probe_real_ip` 复用它（多服务顺序切换 + IP 校验逻辑不变）：

```python
def request_through_proxy(
    url: str, proxy_url: str, timeout: float
) -> requests.Response | None:
    """经 proxy_url 发 GET；传输层失败/超时返回 None，HTTP 状态码由调用方判断。"""
    try:
        # 显式 proxies 覆盖环境变量代理（本机 LAN Clash 偶发拒连），
        # 保证探测流量只走池内 listener
        return requests.get(
            url,
            proxies={"http": proxy_url, "https": proxy_url},
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
        )
    except requests.RequestException:
        return None


def probe_real_ip(
    proxy_url: str,
    services: list[str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> str | None:
    """Return the exit IP seen through `proxy_url`, or None if every service failed.

    按顺序尝试各 IP 服务：请求异常、HTTP 错误或响应不是 IP 都视为该服务失败，
    切换下一个；全部失败返回 None（调用方决定如何记录，绝不抛出）。
    """
    for url in services or DEFAULT_IP_SERVICES:
        resp = request_through_proxy(url, proxy_url, timeout)
        if resp is None:
            continue
        try:
            resp.raise_for_status()
        except requests.RequestException:
            continue
        ip = resp.text.strip()
        if _is_valid_ip(ip):
            return ip
    return None
```

注意：`request_through_proxy` 必须保留原来的调用形态（`requests.get(url, proxies=..., timeout=..., headers=...)`），
否则 `test_probe.py` 里现有的 `fake_get`（断言 `kwargs.get("proxies")`）会挂。

- [ ] **Step 4: 验证通过（新旧测试全绿）**

Run: `.venv/bin/python -m pytest tests/test_probe.py -v`
Expected: 全部 PASS（含重构前的 probe_real_ip 全套测试）

- [ ] **Step 5: 提交**

```bash
git add src/clash_proxy_pool/probe.py tests/test_probe.py
git commit -m "refactor: extract request_through_proxy helper shared by probe and health check"
```

---

### Task 3: 本地假 listener 测试脚手架

**Files:**
- Create: `tests/fake_listener.py`
- Test: `tests/test_fake_listener.py`

**Interfaces:**
- Produces: `FakeListener`（属性 `port: int`、`url: str`、`close()`；类级计数器 `ListenerHandler.active` / `ListenerHandler.max_active`）；路径常量 `OK="/ok"`（204）、`BAD="/bad"`（500）、`SLOW_OK="/slow204"`（睡 0.3s 后 204）、`HANG="/hang"`（睡 30s 不响应）
- Consumes: Task 4、Task 6 全部探测测试

说明：`requests` 对 http 目标经代理走绝对形式请求行（`GET http://host:port/path`），
handler 需归一化 `self.path`。脚手架是测试工具，不参与生产代码。

- [ ] **Step 1: 写脚手架 + 失败测试**

`tests/fake_listener.py`：

```python
"""测试脚手架：本地假 HTTP 代理 listener，按路径返回 204/500/慢 204/挂起。

模拟真实架构：探测请求经代理（绝对形式请求行）到达 listener，
listener 按请求路径决定响应行为。
"""

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OK = "/ok"          # 立即 204
BAD = "/bad"        # 立即 500
SLOW_OK = "/slow204"  # 睡 0.3s 后 204
HANG = "/hang"      # 睡 30s 不响应


class ListenerHandler(BaseHTTPRequestHandler):
    active = 0      # 当前在途请求数
    max_active = 0
    lock = threading.Lock()

    def _path(self):
        path = self.path
        if path.startswith("http://"):  # 代理绝对形式请求行归一化
            path = "/" + path.split("/", 3)[-1]
        return path

    def do_GET(self):
        with ListenerHandler.lock:
            ListenerHandler.active += 1
            ListenerHandler.max_active = max(
                ListenerHandler.max_active, ListenerHandler.active
            )
        try:
            path = self._path()
            if path == OK:
                self.send_response(204)
                self.end_headers()
            elif path == BAD:
                self.send_response(500)
                self.end_headers()
            elif path == SLOW_OK:
                time.sleep(0.3)
                self.send_response(204)
                self.end_headers()
            else:  # HANG 及其他路径
                time.sleep(30)
        finally:
            with ListenerHandler.lock:
                ListenerHandler.active -= 1

    def log_message(self, *args):
        pass


class FakeListener:
    def __init__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), ListenerHandler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
```

`tests/test_fake_listener.py`：

```python
import requests

from fake_listener import BAD, HANG, OK, FakeListener


def test_listener_returns_204(monkeypatch):
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)
    l = FakeListener()
    try:
        r = requests.get(f"{l.url}{OK}", proxies={"http": l.url, "https": l.url}, timeout=2)
        assert r.status_code == 204
        r2 = requests.get(f"{l.url}{BAD}", proxies={"http": l.url, "https": l.url}, timeout=2)
        assert r2.status_code == 500
    finally:
        l.close()


def test_listener_hang_times_out():
    l = FakeListener()
    try:
        try:
            requests.get(f"{l.url}{HANG}", proxies={"http": l.url, "https": l.url}, timeout=0.5)
            assert False, "should have timed out"
        except requests.Timeout:
            pass
    finally:
        l.close()
```

- [ ] **Step 2: 验证通过（脚手架自测）**

Run: `.venv/bin/python -m pytest tests/test_fake_listener.py -v`
Expected: 全部 PASS（204/500/hang 行为正确）

- [ ] **Step 3: 提交**

```bash
git add tests/fake_listener.py tests/test_fake_listener.py
git commit -m "test: add fake listener scaffold for health check tests"
```

---

### Task 4: health.py probe_any —— 并发多目标先到 2xx 者胜

**Files:**
- Create: `src/clash_proxy_pool/health.py`
- Test: `tests/test_health.py`

**Interfaces:**
- Consumes: Task 2 的 `request_through_proxy`、Task 3 的 `FakeListener`
- Produces: `probe_any(proxy_url: str, targets: list[str], timeout: float) -> bool`（任一目标 2xx → True，先到者胜，其余 best-effort 取消；全部失败 → False；空 targets → False）；`_is_success(resp) -> bool`

- [ ] **Step 1: 写失败测试**

`tests/test_health.py`：

```python
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from clash_proxy_pool import health

from fake_listener import BAD, HANG, OK, SLOW_OK, FakeListener


def test_probe_any_first_success_wins():
    l = FakeListener()
    try:
        # 一个挂起、一个立即 204：应快速返回 True，挂起目标被取消
        import time
        t0 = time.monotonic()
        ok = health.probe_any(l.url, [f"{l.url}{HANG}", f"{l.url}{OK}"], timeout=5.0)
        assert ok is True
        assert time.monotonic() - t0 < 1.0
    finally:
        l.close()


def test_probe_any_waits_for_slow_success_after_fast_failure():
    l = FakeListener()
    try:
        # 先完成的是失败，但要等慢的成功目标 → True
        ok = health.probe_any(l.url, [f"{l.url}{BAD}", f"{l.url}{SLOW_OK}"], timeout=5.0)
        assert ok is True
    finally:
        l.close()


def test_probe_any_all_fail_returns_false():
    l = FakeListener()
    try:
        assert health.probe_any(l.url, [f"{l.url}{BAD}", f"{l.url}{BAD}"], timeout=2.0) is False
    finally:
        l.close()


def test_probe_any_hang_respects_timeout():
    l = FakeListener()
    try:
        assert health.probe_any(l.url, [f"{l.url}{HANG}"], timeout=0.5) is False
    finally:
        l.close()


def test_probe_any_empty_targets_returns_false():
    assert health.probe_any("http://127.0.0.1:1", [], 1.0) is False
```

- [ ] **Step 2: 验证失败**

Run: `.venv/bin/python -m pytest tests/test_health.py -v`
Expected: FAIL（ModuleNotFoundError: No module named 'clash_proxy_pool.health'）

- [ ] **Step 3: 实现**

`src/clash_proxy_pool/health.py`：

```python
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
                if _is_success(future.result()):
                    for f in pending:
                        f.cancel()
                    return True
        return False
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
```

- [ ] **Step 4: 验证通过**

Run: `.venv/bin/python -m pytest tests/test_health.py -v`
Expected: 全部 PASS。注意 hang 测试中飞行线程会在 timeout（0.5s）后自行结束，pytest 退出可能多等 ≤1s，属预期

- [ ] **Step 5: 提交**

```bash
git add src/clash_proxy_pool/health.py tests/test_health.py
git commit -m "feat: probe_any concurrent multi-target health probe, first 2xx wins"
```

---

### Task 5: PoolManager down 状态流转与计数

**Files:**
- Modify: `src/clash_proxy_pool/manager.py:77-86`
- Test: `tests/test_manager.py`

**Interfaces:**
- Produces: `PoolManager.mark_down(proxy_id: str) -> None`（仅 available → down，其余 no-op）、`PoolManager.mark_up(proxy_id: str) -> None`（仅 down → available，其余 no-op）、`stats().down`
- Consumes: Task 6 的 `HealthChecker`（唯一调用方）

- [ ] **Step 1: 写失败测试**

`tests/test_manager.py` 末尾追加：

```python
def test_mark_down_excludes_from_acquire():
    pool = make_pool(2)
    pool.mark_down("0")
    assert pool.stats().down == 1
    assert pool.stats().available == 1
    got = {pool.acquire().proxy_id for _ in range(1)}
    assert "0" not in got  # down 的代理不会再被独占获取


def test_mark_down_only_acts_on_available():
    pool = make_pool(1)
    p = pool.acquire()  # 现在是 in_use
    pool.mark_down(p.proxy_id)  # no-op
    assert pool.stats().in_use == 1
    assert pool.stats().down == 0
    pool.mark_down("nope")  # 未知 id no-op，不抛
    pool.mark_down("0")
    pool.mark_down("0")  # 已 down 再 mark_down 幂等
    assert pool.stats().down == 1


def test_mark_up_restores_available():
    pool = make_pool(1)
    pool.mark_down("0")
    pool.mark_up("0")
    assert pool.stats().down == 0
    assert pool.stats().available == 1
    assert pool.acquire() is not None
    pool.mark_up("0")  # available 再 mark_up no-op
    pool.mark_up("nope")  # 未知 id no-op
    assert pool.stats().available == 1


def test_stats_down_counts():
    pool = make_pool(3)
    pool.mark_down("0")
    pool.mark_down("1")
    assert pool.stats().down == 2
```

- [ ] **Step 2: 验证失败**

Run: `.venv/bin/python -m pytest tests/test_manager.py -v`
Expected: 新测试 FAIL（AttributeError: 'PoolManager' object has no attribute 'mark_down'；stats().down 不存在）

- [ ] **Step 3: 实现**

`manager.py` 的 `release` 方法后新增：

```python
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
```

`stats()` 改为：

```python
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
```

注意：`available` 的计算从 `total - in_use` 改为 `total - in_use - down`（现有测试
`test_stats_totals` 无 down 状态，仍成立）。

- [ ] **Step 4: 验证通过**

Run: `.venv/bin/python -m pytest tests/test_manager.py -v`
Expected: 全部 PASS

- [ ] **Step 5: 提交**

```bash
git add src/clash_proxy_pool/manager.py tests/test_manager.py
git commit -m "feat: manager down/up transitions and down count in stats"
```

---

### Task 6: HealthChecker 轮询循环与判定

**Files:**
- Modify: `src/clash_proxy_pool/health.py`
- Test: `tests/test_health.py`

**Interfaces:**
- Consumes: Task 4 的 `probe_any`、Task 5 的 `mark_down`/`mark_up`、Task 3 的 `FakeListener`
- Produces: `HealthChecker(manager, is_mihomo_alive, config)`，方法 `start() -> None`（daemon 线程）、`stop() -> None`（置停止事件 + join，幂等）、`check_once() -> None`（跑一轮，公开供测试确定性调用）

- [ ] **Step 1: 写失败测试**

`tests/test_health.py` 追加：

```python
import threading
import time

from clash_proxy_pool.config import PoolConfig, ProxyInfo
from clash_proxy_pool.health import HealthChecker
from clash_proxy_pool.manager import PoolManager

from fake_listener import BAD, HANG, OK, SLOW_OK, FakeListener, ListenerHandler


def make_proxy(pid: str, listener_url: str) -> ProxyInfo:
    return ProxyInfo(proxy_id=pid, name=pid, address="127.0.0.1:1", url=listener_url)


def make_checker(listener_url, *, alive=True, targets=None, interval=30.0,
                 timeout=0.5, concurrency=8, max_failures=2):
    manager = PoolManager([make_proxy("0", listener_url), make_proxy("1", listener_url)])
    config = PoolConfig(
        sub_urls=["https://example.com/sub"],
        health_check=True,
        health_check_interval=interval,
        health_check_timeout=timeout,
        health_check_concurrency=concurrency,
        health_check_targets=targets or [f"{listener_url}{OK}"],
        health_check_max_failures=max_failures,
    )
    checker = HealthChecker(manager, lambda: alive, config)
    return manager, checker


def test_check_once_keeps_healthy_available():
    l = FakeListener()
    try:
        manager, checker = make_checker(l.url)
        checker.check_once()
        assert manager.stats().available == 2
        assert manager.stats().down == 0
    finally:
        l.close()


def test_check_once_marks_down_after_max_failures():
    l = FakeListener()
    try:
        manager, checker = make_checker(l.url, targets=[f"{l.url}{BAD}"], max_failures=2)
        checker.check_once()  # 第 1 次失败：不降级（防抖）
        assert manager.stats().down == 0
        checker.check_once()  # 第 2 次失败：标 down
        assert manager.stats().down == 2
        assert manager.acquire() is None  # down 的代理不可获取
    finally:
        l.close()


def test_check_once_recovers_down_proxy():
    l = FakeListener()
    try:
        manager, checker = make_checker(l.url, targets=[f"{l.url}{BAD}"], max_failures=1)
        checker.check_once()
        assert manager.stats().down == 2
        checker._config.health_check_targets = [f"{l.url}{OK}"]  # 目标恢复
        checker.check_once()
        assert manager.stats().down == 0
        assert manager.acquire() is not None
    finally:
        l.close()


def test_check_once_resets_counter_after_success():
    l = FakeListener()
    try:
        manager, checker = make_checker(l.url, targets=[f"{l.url}{BAD}"], max_failures=2)
        checker.check_once()  # 失败 1 次
        checker._config.health_check_targets = [f"{l.url}{OK}"]
        checker.check_once()  # 成功：计数清零
        checker._config.health_check_targets = [f"{l.url}{BAD}"]
        checker.check_once()  # 又失败 1 次，不应因历史计数立即降级
        assert manager.stats().down == 0
        checker.check_once()
        assert manager.stats().down == 2
    finally:
        l.close()


def test_check_once_skips_when_mihomo_dead():
    l = FakeListener()
    try:
        manager, checker = make_checker(l.url, alive=False, targets=[f"{l.url}{BAD}"], max_failures=1)
        checker.check_once()
        assert manager.stats().down == 0  # mihomo 死了不标任何代理
    finally:
        l.close()


def test_check_once_skips_in_use_proxies():
    l = FakeListener()
    try:
        manager, checker = make_checker(l.url, targets=[f"{l.url}{BAD}"], max_failures=1)
        p = manager.acquire()  # 占用 "0"
        checker.check_once()
        assert manager.stats().down == 1  # 只有 available 的 "1" 被标 down
        assert manager.stats().in_use == 1
        assert p.proxy_id == "0"
    finally:
        l.close()


def test_check_once_respects_concurrency_limit():
    l = FakeListener()
    try:
        manager, checker = make_checker(
            l.url, targets=[f"{l.url}{SLOW_OK}"], concurrency=2, timeout=5.0
        )
        ListenerHandler.max_active = 0
        checker.check_once()
        assert ListenerHandler.max_active == 2  # 并发限 2
    finally:
        l.close()


def test_dual_target_first_wins_cancels_other():
    l = FakeListener()
    try:
        manager, checker = make_checker(l.url, targets=[f"{l.url}{HANG}", f"{l.url}{OK}"], timeout=5.0)
        t0 = time.monotonic()
        checker.check_once()
        assert time.monotonic() - t0 < 1.0  # 挂起目标被取消，不阻塞本轮
        assert manager.stats().down == 0
    finally:
        l.close()


def test_lifecycle_start_stop():
    l = FakeListener()
    try:
        manager, checker = make_checker(l.url, interval=0.05, targets=[f"{l.url}{OK}"])
        checker.start()
        assert checker._thread is not None
        time.sleep(0.15)  # 至少跑 2 轮
        checker.stop()
        checker.stop()  # 幂等
        assert not checker._thread.is_alive()
    finally:
        l.close()
```

注意：`test_check_once_recovers_down_proxy` 等直接改 `checker._config.health_check_targets`，
`PoolConfig` 是 dataclass，属性可写。

- [ ] **Step 2: 验证失败**

Run: `.venv/bin/python -m pytest tests/test_health.py -v`
Expected: 新测试 FAIL（AttributeError: module 'clash_proxy_pool.health' has no attribute 'HealthChecker'）

- [ ] **Step 3: 实现**

`health.py` 追加：

```python
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from .config import PoolConfig, ProxyInfo

logger = logging.getLogger(__name__)


class HealthChecker:
    """后台轮询：对 available/down 代理经 listener 探测，连续失败标 down，成功即恢复。"""

    def __init__(self, manager, is_mihomo_alive, config: PoolConfig):
        self._manager = manager
        self._is_mihomo_alive = is_mihomo_alive
        self._config = config
        self._failures: dict[str, int] = {}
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
            logger.warning("health check skipped: mihomo process not alive")
            return
        targets = self._config.health_check_targets
        if not targets:
            logger.warning("health check skipped: no targets configured")
            return
        proxies = [
            p for p in self._manager.list_proxies() if p.status in ("available", "down")
        ]
        if not proxies:
            return
        executor = ThreadPoolExecutor(max_workers=self._config.health_check_concurrency)
        try:
            futures = {
                executor.submit(probe_any, p.url, targets, self._config.health_check_timeout): p
                for p in proxies
            }
            for future, p in futures.items():
                self._apply_result(p, future.result())
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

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
```

注意：`check_once` 内 `proxies` 是快照（`list_proxies()` 返回副本），
`_apply_result` 的 `mark_down`/`mark_up` 按 proxy_id 操作内部状态，幂等保护
（如探测期间代理被 acquire 拿走则 mark_down 自动 no-op）。

- [ ] **Step 4: 验证通过**

Run: `.venv/bin/python -m pytest tests/test_health.py -v`
Expected: 全部 PASS（hang 测试的飞行线程在 timeout 后自行结束，pytest 退出可能多等 ≤1s，属预期）

- [ ] **Step 5: 提交**

```bash
git add src/clash_proxy_pool/health.py tests/test_health.py
git commit -m "feat: HealthChecker periodic probe with down/up transitions"
```

---

### Task 7: ProxyPool 集成（启动/停止 HealthChecker）

**Files:**
- Modify: `src/clash_proxy_pool/pool.py:47-93,142-149`
- Test: `tests/test_pool.py`

**Interfaces:**
- Consumes: Task 6 的 `HealthChecker(manager, is_mihomo_alive, config)`；`is_mihomo_alive` 传 `self._controller.is_alive`
- Produces: `config.health_check=True` 时 `ProxyPool` 自建并启动 HealthChecker；`close()` 时停止；`health_check=False`（默认）完全不创建

- [ ] **Step 1: 写失败测试**

`tests/test_pool.py` 追加（复用文件里的 `make_pool` 与 FakeController 模式）：

```python
class FakeHealthChecker:
    instances = []

    def __init__(self, manager, is_mihomo_alive, config):
        FakeHealthChecker.instances.append(self)
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


def test_health_check_off_by_default(monkeypatch):
    monkeypatch.setattr("clash_proxy_pool.pool.HealthChecker", FakeHealthChecker)
    FakeHealthChecker.instances.clear()
    pool = make_pool(monkeypatch)
    try:
        assert FakeHealthChecker.instances == []
    finally:
        pool.close()


def test_health_check_starts_and_stops(monkeypatch):
    monkeypatch.setattr("clash_proxy_pool.pool.HealthChecker", FakeHealthChecker)
    FakeHealthChecker.instances.clear()
    pool = make_pool(monkeypatch, config=PoolConfig(
        sub_urls=["https://example.com/sub"], health_check=True
    ))
    try:
        assert len(FakeHealthChecker.instances) == 1
        assert FakeHealthChecker.instances[0].started
    finally:
        pool.close()
    assert FakeHealthChecker.instances[0].stopped
```

- [ ] **Step 2: 验证失败**

Run: `.venv/bin/python -m pytest tests/test_pool.py -v`
Expected: `test_health_check_starts_and_stops` FAIL（FakeHealthChecker.instances 为空）；
`test_health_check_off_by_default` 先 PASS（当前就没有 checker，属正确现状）

- [ ] **Step 3: 实现**

`pool.py`：

- `__init__` 里 `self._closed = False` 之后加 `self._health: HealthChecker | None = None`
- `real_ips_ready` 分支（现有第 77-84 行）之后加：

```python
            if config.health_check:
                self._health = HealthChecker(
                    self._manager, self._controller.is_alive, config
                )
                self._health.start()
```

- 文件顶部 import：`from .health import HealthChecker`（放 `from .manager import PoolManager` 后面）
- `close()` 中 `self._controller.stop()` 之前加：

```python
        if self._health is not None:
            self._health.stop()
```

- [ ] **Step 4: 验证通过**

Run: `.venv/bin/python -m pytest tests/test_pool.py -v`
Expected: 全部 PASS

- [ ] **Step 5: 提交**

```bash
git add src/clash_proxy_pool/pool.py tests/test_pool.py
git commit -m "feat: start/stop HealthChecker from ProxyPool lifecycle"
```

---

### Task 8: CLI 显示 down 状态 + README + 全量回归

**Files:**
- Modify: `src/clash_proxy_pool/cli.py:48-50`
- Modify: `README.md`
- Test: `tests/test_cli.py`

- [ ] **Step 1: 写失败测试**

`tests/test_cli.py` 追加（沿用现有 stop timer + capsys 模式）：

```python
def test_cli_prints_down_status(monkeypatch, capsys):
    import threading

    class DownPool(FakePool):
        def list_proxies(self):
            return [ProxyInfo(proxy_id="0-A", name="A", address="127.0.0.1:7891",
                              url="http://127.0.0.1:7891", status="down")]

    monkeypatch.setattr(cli, "ProxyPool", DownPool)
    stop_after = threading.Timer(0.1, lambda: monkeypatch.setattr(cli, "_CLI_STOP", True))
    monkeypatch.setattr(cli, "_CLI_STOP", False)
    stop_after.start()
    try:
        assert cli.main(["--url", "https://a.example/sub", "--max-ips", "3"]) == 0
    finally:
        stop_after.cancel()
    assert "status=down" in capsys.readouterr().out
```

- [ ] **Step 2: 验证失败**

Run: `.venv/bin/python -m pytest tests/test_cli.py -v`
Expected: 新测试 FAIL（输出中无 "status=down"）

- [ ] **Step 3: 实现**

`cli.py` 第 48-50 行改为：

```python
    for p in pool.list_proxies():
        ip = f"  ip={p.real_ip}" if p.real_ip else ""
        down = "  status=down" if p.status == "down" else ""
        print(f"  {p.url}  ({p.name}){ip}{down}")
```

`README.md` 在「真实出口 IP 探测」小节（现有第 68-87 行区域）之后加：

```markdown
### 健康检查

后台周期性探测节点可用性：并发请求 gstatic（境外出口）与小米
`connect.rom.miui.com/generate_204`（国内出口）两个 204 端点，先到 2xx 者胜——
国内外出口都能覆盖。连续 2 轮失败标记 `status="down"` 并从 acquire 排除，
探测通过 1 次自动恢复。默认关闭：

```python
pool = ProxyPool(PoolConfig(sub_urls=["https://example.com/sub"], health_check=True))
```

可用配置：`health_check_interval`（默认 30s）、`health_check_timeout`（5s）、
`health_check_concurrency`（8）、`health_check_max_failures`（2）、
`health_check_targets`（探测目标列表）。
```

- [ ] **Step 4: 验证通过 + 全量回归**

Run: `.venv/bin/python -m pytest tests/ -q`
Expected: 全部 PASS（原 80 passed, 3 skipped 之上新增的测试全部通过；跳过项仍为需真实订阅的集成测试）

- [ ] **Step 5: 提交**

```bash
git add src/clash_proxy_pool/cli.py tests/test_cli.py README.md
git commit -m "feat: show down status in CLI, document health check in README"
```

---

## Self-Review 记录

- **Spec 覆盖**：§2 双目标先到者胜 → Task 4；§3 HealthChecker/复用 → Task 2/6/7；
  §4 状态机与判定（防抖 2 败、1 过恢复、幂等、in_use 不查）→ Task 5/6；
  §5 六个配置字段 → Task 1；§6 API（stats.down、CLI）→ Task 5/8；
  §7 生命周期（mihomo 死停检、close 停止、异常不抛）→ Task 6/7；
  §8 测试计划全项 → 各 Task 测试步骤。无遗漏。
- **占位符扫描**：所有步骤含完整代码，无 TBD。
- **类型一致性**：`request_through_proxy(url, proxy_url, timeout)` 在 Task 2 定义，
  Task 4/6 按此签名调用；`mark_down/mark_up(proxy_id)` Task 5 定义、Task 6 调用；
  `FakeListener.url` Task 3 定义、Task 4/6 使用；`health_check_targets` 列表字段
  Task 1 定义、Task 6 配置。一致。
