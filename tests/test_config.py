from pathlib import Path

from clash_proxy_pool.config import (
    MihomoError,
    PoolAlreadyExistsError,
    PoolClosedError,
    PoolConfig,
    PoolStats,
    ProxyInfo,
    ProxyPoolError,
    SubscriptionError,
)


def test_pool_config_defaults():
    cfg = PoolConfig(sub_urls=["https://example.com/sub"])
    assert cfg.max_ips == 10
    assert cfg.listen_host == "127.0.0.1"
    assert cfg.listen_port_start == 7891
    assert cfg.mihomo_bin is None


def test_proxy_info_defaults():
    p = ProxyInfo(proxy_id="0-A", name="A", address="127.0.0.1:7891", url="http://127.0.0.1:7891")
    assert p.real_ip is None
    assert p.status == "available"
    assert p.usage_count == 0
    assert p.held_by is None
    assert p.acquired_at is None


def test_pool_stats_defaults():
    s = PoolStats()
    assert (s.total, s.available, s.in_use, s.total_usage_count, s.failed_subscriptions) == (0, 0, 0, 0, 0)


def test_exceptions_inherit_base():
    for exc in (SubscriptionError, MihomoError, PoolClosedError, PoolAlreadyExistsError):
        assert issubclass(exc, ProxyPoolError)
