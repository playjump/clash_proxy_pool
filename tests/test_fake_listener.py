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
