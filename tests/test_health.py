import logging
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
        ListenerHandler.active = 0  # 清掉先前 hang 测试的飞行请求残留，保证测量窗口干净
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


def test_check_once_stop_before_round_probes_nothing():
    """stop 已置位（close 之后）：本轮不发任何探测、不应用任何结果。"""
    l = FakeListener()
    try:
        manager, checker = make_checker(l.url, targets=[f"{l.url}{BAD}"], max_failures=1)
        checker._stop.set()  # 模拟 close() 后 stop 已置位
        ListenerHandler.active = 0
        ListenerHandler.max_active = 0
        checker.check_once()
        assert manager.stats().down == 0  # 未应用任何结果
        assert ListenerHandler.max_active == 0  # 未发出任何探测
    finally:
        l.close()


def test_check_once_stop_mid_round_applies_no_results(monkeypatch):
    """stop 在探测飞行中置位：结果不得再应用（mark_down/mark_up 绝不晚于 stop）。"""
    l = FakeListener()
    try:
        manager, checker = make_checker(l.url, targets=[f"{l.url}{BAD}"], max_failures=1)
        release = threading.Event()
        called = []

        def blocking_probe_any(proxy_url, targets, timeout):
            called.append(proxy_url)
            release.wait(timeout=5.0)
            return False

        monkeypatch.setattr(health, "probe_any", blocking_probe_any)
        t = threading.Thread(target=checker.check_once)
        t.start()
        deadline = time.monotonic() + 2.0
        while len(called) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(called) == 2  # 两个探测都已进入阻塞（提交阶段已完成，apply 已阻塞在 result）
        checker._stop.set()  # close 发生在探测飞行中
        release.set()
        t.join(timeout=5.0)
        assert not t.is_alive()  # check_once 正常返回
        assert manager.stats().down == 0  # stop 之后未应用任何标记
    finally:
        l.close()


def test_check_once_all_in_use_no_probes(caplog):
    l = FakeListener()
    try:
        manager, checker = make_checker(l.url, targets=[f"{l.url}{BAD}"], max_failures=1)
        assert manager.acquire() is not None
        assert manager.acquire() is not None  # 全部 in_use
        ListenerHandler.active = 0
        ListenerHandler.max_active = 0
        with caplog.at_level(logging.WARNING, logger="clash_proxy_pool.health"):
            checker.check_once()  # 不应抛异常
        assert manager.stats().down == 0  # 未应用任何结果
        assert manager.stats().in_use == 2
        assert ListenerHandler.max_active == 0  # 无探测流量
        assert any("no proxies" in r.message for r in caplog.records)
    finally:
        l.close()


def test_check_once_empty_manager_returns_cleanly():
    l = FakeListener()
    try:
        manager = PoolManager([])
        config = PoolConfig(
            sub_urls=["https://example.com/sub"],
            health_check=True,
            health_check_timeout=0.5,
            health_check_concurrency=8,
            health_check_targets=[f"{l.url}{OK}"],
        )
        checker = HealthChecker(manager, lambda: True, config)
        ListenerHandler.active = 0
        ListenerHandler.max_active = 0
        checker.check_once()  # 不应抛异常
        assert ListenerHandler.max_active == 0
    finally:
        l.close()


def test_check_once_no_targets_warns_and_skips(caplog):
    l = FakeListener()
    try:
        manager, checker = make_checker(l.url)
        checker._config.health_check_targets = []
        ListenerHandler.active = 0
        ListenerHandler.max_active = 0
        with caplog.at_level(logging.WARNING, logger="clash_proxy_pool.health"):
            checker.check_once()  # 不应抛异常
        assert ListenerHandler.max_active == 0  # 无探测流量
        assert any("no targets configured" in r.message for r in caplog.records)
    finally:
        l.close()
