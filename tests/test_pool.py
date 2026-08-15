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


def make_pool(monkeypatch, sub_nodes=None, alive=True, plan_proxies=None, config=None):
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
    return ProxyPool(config or PoolConfig(sub_urls=["https://example.com/sub"]))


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
