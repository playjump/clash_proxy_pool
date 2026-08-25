import pytest

from clash_proxy_pool import cli
from clash_proxy_pool.config import PoolConfig, ProxyInfo, SubscriptionError


class FakePool:
    def __init__(self, config, probe_real_ip=False):
        assert config.sub_urls == ["https://a.example/sub"]
        assert config.max_ips == 3
        self.probe_real_ip = probe_real_ip
        import threading

        self.real_ips_ready = threading.Event()
        self.real_ips_ready.set()

    def list_proxies(self):
        return [ProxyInfo(proxy_id="0-A", name="A", address="127.0.0.1:7891",
                          url="http://127.0.0.1:7891", real_ip="1.2.3.4")]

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
        def __init__(self, config, probe_real_ip=False):
            raise SubscriptionError("boom")

    monkeypatch.setattr(cli, "ProxyPool", BoomPool)
    assert cli.main(["--url", "https://a.example/sub"]) == 1
    assert "boom" in capsys.readouterr().err


def test_cli_probe_ip_passes_through(monkeypatch, capsys):
    import threading

    captured = {}

    class CapturingPool(FakePool):
        def __init__(self, config, probe_real_ip=False):
            super().__init__(config, probe_real_ip=probe_real_ip)
            captured["probe_real_ip"] = probe_real_ip

    monkeypatch.setattr(cli, "ProxyPool", CapturingPool)
    stop_after = threading.Timer(0.1, lambda: monkeypatch.setattr(cli, "_CLI_STOP", True))
    monkeypatch.setattr(cli, "_CLI_STOP", False)
    stop_after.start()
    try:
        assert cli.main(["--url", "https://a.example/sub", "--max-ips", "3", "--probe-ip"]) == 0
    finally:
        stop_after.cancel()
    assert captured["probe_real_ip"] is True
    out = capsys.readouterr().out
    assert "ip=1.2.3.4" in out


def test_cli_requires_url(monkeypatch):
    monkeypatch.setattr(cli, "ProxyPool", FakePool)
    with pytest.raises(SystemExit):
        cli.main([])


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
