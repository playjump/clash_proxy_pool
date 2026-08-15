import pytest

from clash_proxy_pool import cli
from clash_proxy_pool.config import PoolConfig, ProxyInfo, SubscriptionError


class FakePool:
    def __init__(self, config):
        assert config.sub_urls == ["https://a.example/sub"]
        assert config.max_ips == 3

    def list_proxies(self):
        return [ProxyInfo(proxy_id="0-A", name="A", address="127.0.0.1:7891", url="http://127.0.0.1:7891")]

    def stats(self):
        from clash_proxy_pool.config import PoolStats
        return PoolStats(total=1)

    def is_alive(self):
        return True

    def close(self):
        pass


def test_cli_prints_proxies(monkeypatch, capsys):
    import threading

    monkeypatch.setattr(cli, "ProxyPool", FakePool)
    stop_after = threading.Timer(0.1, lambda: monkeypatch.setattr(cli, "_CLI_STOP", True))
    monkeypatch.setattr(cli, "_CLI_STOP", False)
    stop_after.start()
    try:
        assert cli.main(["--url", "https://a.example/sub", "--max-ips", "3"]) == 0
    finally:
        stop_after.cancel()
    out = capsys.readouterr().out
    assert "http://127.0.0.1:7891" in out
    assert "pool ready" in out


def test_cli_failure_returns_1(monkeypatch, capsys):
    class BoomPool:
        def __init__(self, config):
            raise SubscriptionError("boom")

    monkeypatch.setattr(cli, "ProxyPool", BoomPool)
    assert cli.main(["--url", "https://a.example/sub"]) == 1
    assert "boom" in capsys.readouterr().err


def test_cli_requires_url(monkeypatch):
    monkeypatch.setattr(cli, "ProxyPool", FakePool)
    with pytest.raises(SystemExit):
        cli.main([])
