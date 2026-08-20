import os

import pytest
import requests

from clash_proxy_pool import PoolConfig, ProxyPool

pytestmark = pytest.mark.integration

SUB_URL = os.environ.get("CLASH_PROXY_POOL_SUB_URL")


@pytest.mark.skipif(not SUB_URL, reason="CLASH_PROXY_POOL_SUB_URL not set")
def test_pool_end_to_end():
    with ProxyPool(PoolConfig(sub_urls=[SUB_URL], max_ips=3)) as pool:
        stats = pool.stats()
        assert stats.total >= 1
        assert stats.available == stats.total

        proxy = pool.acquire()
        assert proxy is not None
        assert proxy.url.startswith("http://127.0.0.1:")

        # 经代理访问出口 IP 校验服务，验证端口真的通了
        resp = requests.get(
            "https://api.ipify.org?format=json",
            proxies={"http": proxy.url, "https": proxy.url},
            timeout=15,
        )
        resp.raise_for_status()
        assert resp.json()["ip"]

        pool.release(proxy)
        assert pool.stats().total_usage_count == 1


@pytest.mark.skipif(not SUB_URL, reason="CLASH_PROXY_POOL_SUB_URL not set")
def test_pool_probe_real_ip():
    import ipaddress

    with ProxyPool(PoolConfig(sub_urls=[SUB_URL], max_ips=2), probe_real_ip=True) as pool:
        assert pool.real_ips_ready.wait(120)  # 2 节点 × 4 服务 × 10s 上限，并行探测留足余量
        ips = [p.real_ip for p in pool.list_proxies()]
        assert any(ips)  # 订阅是真实可用的，至少一个节点探测成功
        for ip in ips:
            if ip is not None:
                ipaddress.ip_address(ip)  # 成功的探测结果必须是合法 IP


@pytest.mark.skipif(not SUB_URL, reason="CLASH_PROXY_POOL_SUB_URL not set")
def test_pool_exclusive_exhaustion():
    with ProxyPool(PoolConfig(sub_urls=[SUB_URL], max_ips=2)) as pool:
        first = pool.acquire()
        second = pool.acquire()
        assert first is not None and second is not None
        assert first.proxy_id != second.proxy_id
        assert pool.acquire() is None  # 池已取空
