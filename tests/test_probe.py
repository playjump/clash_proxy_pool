"""Tests for real-IP probing through a pool listener."""

import types

import requests

from clash_proxy_pool import probe


class FakeResp:
    def __init__(self, text: str, status: int = 200):
        self.text = text
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(f"{self.status} error")


def fake_get(responses, order=None, proxy_calls=None):
    """requests.get fake: responses maps url -> FakeResp or exception to raise."""

    def get(url, **kwargs):
        if order is not None:
            order.append(url)
        if proxy_calls is not None:
            proxy_calls.append(kwargs.get("proxies"))
        r = responses[url]
        if isinstance(r, Exception):
            raise r
        return r

    return get


def patch_requests(monkeypatch, responses, order=None, proxy_calls=None):
    # 保留真实异常类：probe 模块用 requests.RequestException 捕获失败
    monkeypatch.setattr(
        probe,
        "requests",
        types.SimpleNamespace(
            get=fake_get(responses, order, proxy_calls),
            RequestException=requests.RequestException,
            ConnectionError=requests.ConnectionError,
            Timeout=requests.Timeout,
            HTTPError=requests.HTTPError,
        ),
    )


def test_first_service_success(monkeypatch):
    order = []
    patch_requests(
        monkeypatch,
        {u: FakeResp("1.2.3.4") for u in probe.DEFAULT_IP_SERVICES},
        order=order,
    )
    assert probe.probe_real_ip("http://127.0.0.1:7891") == "1.2.3.4"
    assert order == [probe.DEFAULT_IP_SERVICES[0]]  # 只请求第一个服务


def test_falls_back_on_connection_error(monkeypatch):
    order = []
    responses = {
        probe.DEFAULT_IP_SERVICES[0]: requests.ConnectionError("no route"),
        probe.DEFAULT_IP_SERVICES[1]: FakeResp("8.8.8.8"),
    }
    patch_requests(monkeypatch, responses, order=order)
    assert probe.probe_real_ip("http://127.0.0.1:7891") == "8.8.8.8"
    assert order == probe.DEFAULT_IP_SERVICES[:2]  # 第一个失败后按序切换


def test_falls_back_on_http_error(monkeypatch):
    responses = {
        probe.DEFAULT_IP_SERVICES[0]: FakeResp("", status=500),
        probe.DEFAULT_IP_SERVICES[1]: FakeResp("8.8.8.8"),
    }
    patch_requests(monkeypatch, responses)
    assert probe.probe_real_ip("http://127.0.0.1:7891") == "8.8.8.8"


def test_all_services_fail_returns_none(monkeypatch):
    patch_requests(monkeypatch, {u: requests.Timeout("slow") for u in probe.DEFAULT_IP_SERVICES})
    assert probe.probe_real_ip("http://127.0.0.1:7891") is None


def test_non_ip_response_skipped(monkeypatch):
    responses = {
        probe.DEFAULT_IP_SERVICES[0]: FakeResp("<html>captive portal</html>"),
        probe.DEFAULT_IP_SERVICES[1]: FakeResp("5.5.5.5"),
    }
    patch_requests(monkeypatch, responses)
    assert probe.probe_real_ip("http://127.0.0.1:7891") == "5.5.5.5"


def test_ipv6_accepted(monkeypatch):
    patch_requests(monkeypatch, {probe.DEFAULT_IP_SERVICES[0]: FakeResp("2001:db8::1\n")})
    assert probe.probe_real_ip("http://127.0.0.1:7891") == "2001:db8::1"  # 尾部空白被去除


def test_proxy_explicitly_used_for_http_and_https(monkeypatch):
    proxy_calls = []
    patch_requests(
        monkeypatch,
        {probe.DEFAULT_IP_SERVICES[0]: FakeResp("1.2.3.4")},
        proxy_calls=proxy_calls,
    )
    probe.probe_real_ip("http://127.0.0.1:7891")
    # 显式 proxies 覆盖环境变量代理（本机 LAN Clash 偶发拒连，不能走它）
    assert proxy_calls and all(
        p == {"http": "http://127.0.0.1:7891", "https": "http://127.0.0.1:7891"} for p in proxy_calls
    )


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
