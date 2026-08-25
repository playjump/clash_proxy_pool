import pytest

from clash_proxy_pool.config import (
    MihomoError,
    PoolAlreadyExistsError,
    PoolClosedError,
    PoolConfig,
    ProxyInfo,
    SubscriptionError,
)
from clash_proxy_pool.fetcher import FetchedNode
from clash_proxy_pool.pool import ProxyPool

NODE = {"name": "A", "type": "ss", "server": "1.1.1.1", "port": 8388}


@pytest.fixture(autouse=True)
def _isolate_pool_registry():
    """Brief's tests assume a clean module-level registry per test."""
    import clash_proxy_pool.pool as pool_module

    pool_module._active_pools.clear()
    yield
    pool_module._active_pools.clear()


class FakeController:
    def __init__(self, alive=True):
        self.alive = alive
        self.stopped = False

    def start(self):
        pass

    def is_alive(self):
        return self.alive

    def stop(self):
        self.stopped = True


def make_pool(monkeypatch, sub_nodes=None, alive=True, plan_proxies=None, config=None, probe_real_ip=False):
    from clash_proxy_pool.mihomo import MihomoPlan

    if sub_nodes is None:
        sub_nodes = [NODE]
    plan = MihomoPlan(
        config={},
        proxies=plan_proxies if plan_proxies is not None else [
            ProxyInfo(proxy_id="0-A", name="A", address="127.0.0.1:7891",
                      url="http://127.0.0.1:7891")
        ],
        ports=[7891],
        host="127.0.0.1",
    )
    monkeypatch.setattr("clash_proxy_pool.pool.ensure_mihomo_bin", lambda explicit=None: None)
    monkeypatch.setattr("clash_proxy_pool.pool.build_mihomo_plan", lambda *a, **k: plan)
    monkeypatch.setattr("clash_proxy_pool.pool.MihomoController.create",
                        lambda plan, bin_path, pool_id: FakeController(alive=alive))
    monkeypatch.setattr("clash_proxy_pool.pool.SubscriptionFetcher", lambda *a, **k: DummyFetcher(sub_nodes))
    return ProxyPool(config or PoolConfig(sub_urls=["https://example.com/sub"]), probe_real_ip=probe_real_ip)


class DummyFetcher:
    def __init__(self, sub_nodes):
        self.sub_nodes = sub_nodes

    def fetch(self, url):
        if self.sub_nodes is None:
            raise RuntimeError("fetch failed")
        return [FetchedNode(name=n["name"], raw=n) for n in self.sub_nodes]


def test_acquire_release_roundtrip(monkeypatch):
    pool = make_pool(monkeypatch)
    p = pool.acquire()
    assert p is not None
    assert p.url == "http://127.0.0.1:7891"
    pool.release(p)
    assert pool.stats().total_usage_count == 1


def test_acquire_shared(monkeypatch):
    pool = make_pool(monkeypatch)
    assert pool.acquire(shared=True) is not None


def test_acquire_exclude_urls_passthrough(monkeypatch):
    proxies = [
        ProxyInfo(proxy_id="0-A", name="A", address="127.0.0.1:7891",
                  url="http://127.0.0.1:7891"),
        ProxyInfo(proxy_id="0-B", name="B", address="127.0.0.1:7892",
                  url="http://127.0.0.1:7892"),
    ]
    pool = make_pool(monkeypatch, plan_proxies=proxies)
    p = pool.acquire(exclude_urls={"127.0.0.1:7891"})
    assert p is not None
    assert p.address == "127.0.0.1:7892"


def test_acquire_after_close_raises(monkeypatch):
    pool = make_pool(monkeypatch)
    pool.close()
    with pytest.raises(PoolClosedError):
        pool.acquire()
    with pytest.raises(PoolClosedError):
        pool.release("0-A")


def test_close_is_idempotent(monkeypatch):
    pool = make_pool(monkeypatch)
    pool.close()
    pool.close()  # 不抛


def test_mihomo_dead_raises_on_acquire(monkeypatch):
    pool = make_pool(monkeypatch, alive=False)
    with pytest.raises(MihomoError, match="exited"):
        pool.acquire()


def test_all_subscriptions_failed_raises(monkeypatch):
    pool = make_pool(monkeypatch, sub_nodes=None)  # 先建一个合法池
    pool.close()  # 释放注册表槽位，否则第二个构造先触发 PoolAlreadyExistsError
    # make_pool 里 ProxyPool 构造即抛，这里需要 try/except 获取池
    # 见下方实现说明：改用 helper 直接捕获
    with pytest.raises(SubscriptionError):
        make_pool(monkeypatch, sub_nodes=("boom",))


def test_second_pool_in_process_raises(monkeypatch):
    pool = make_pool(monkeypatch)
    with pytest.raises(PoolAlreadyExistsError):
        make_pool(monkeypatch)
    pool.close()


def test_context_manager_closes(monkeypatch):
    with make_pool(monkeypatch) as pool:
        assert pool.stats().total == 1
    with pytest.raises(PoolClosedError):
        pool.acquire()


def test_stats_reports_failed_subscriptions(monkeypatch):
    pool = make_pool(monkeypatch)
    assert pool.stats().failed_subscriptions == 0


def test_probe_disabled_event_ready_immediately(monkeypatch):
    pool = make_pool(monkeypatch)  # probe_real_ip=False
    assert pool.real_ips_ready.is_set()


def test_probe_enabled_populates_real_ip(monkeypatch):
    monkeypatch.setattr("clash_proxy_pool.pool.probe_real_ip", lambda url, **k: "1.2.3.4")
    pool = make_pool(monkeypatch, probe_real_ip=True)
    assert pool.real_ips_ready.wait(5)
    assert pool.list_proxies()[0].real_ip == "1.2.3.4"


def test_probe_enabled_all_failed_sets_event(monkeypatch):
    monkeypatch.setattr("clash_proxy_pool.pool.probe_real_ip", lambda url, **k: None)
    pool = make_pool(monkeypatch, probe_real_ip=True)
    assert pool.real_ips_ready.wait(5)
    assert pool.list_proxies()[0].real_ip is None
    assert pool.stats().total == 1  # 探测失败不影响池本身


def test_wait_real_ips_waits_for_probing(monkeypatch):
    import asyncio
    import threading
    import time

    blocker = threading.Event()
    monkeypatch.setattr(
        "clash_proxy_pool.pool.probe_real_ip",
        lambda url, **k: (blocker.wait(timeout=5), "1.2.3.4")[1],
    )
    pool = make_pool(monkeypatch, probe_real_ip=True)
    assert not pool.real_ips_ready.is_set()  # 探测未完

    results = []
    t = threading.Thread(target=lambda: results.append(asyncio.run(pool.wait_real_ips())))
    t.start()
    time.sleep(0.2)
    assert t.is_alive()  # 还有未完成探测 → 异步函数挂起
    blocker.set()
    t.join(timeout=5)
    assert not t.is_alive()
    assert results == [None]  # 全部完成 → 通过
    assert pool.real_ips_ready.is_set()
    assert pool.list_proxies()[0].real_ip == "1.2.3.4"


def test_wait_real_ips_after_close_raises(monkeypatch):
    import asyncio

    pool = make_pool(monkeypatch)
    pool.close()
    with pytest.raises(PoolClosedError):
        asyncio.run(pool.wait_real_ips())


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
