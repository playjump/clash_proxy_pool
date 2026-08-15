import base64

import pytest

from clash_proxy_pool.fetcher import SubscriptionFetcher, decode_body, parse_nodes

SAMPLE_YAML = """
proxies:
  - name: "JP1"
    type: ss
    server: 1.2.3.4
    port: 8388
    cipher: aes-256-gcm
    password: secret
  - name: "US1"
    type: vmess
    server: 5.6.7.8
    port: 443
    uuid: "1234"
    alterId: 0
    cipher: auto
  - name: "broken"
    type: ss
    port: 8388
    cipher: aes-256-gcm
    password: x
"""


def test_parse_nodes_extracts_valid_nodes():
    nodes = parse_nodes(SAMPLE_YAML)
    assert [n.name for n in nodes] == ["JP1", "US1"]  # "broken" 无 server，跳过
    assert nodes[0].raw["server"] == "1.2.3.4"


def test_parse_nodes_rejects_non_mapping():
    with pytest.raises(ValueError, match="not a mapping"):
        parse_nodes("- just\n- a list\n")


def test_parse_nodes_rejects_missing_proxies():
    with pytest.raises(ValueError, match="no proxies"):
        parse_nodes("port: 7890\n")


def test_decode_body_base64_wrapped():
    encoded = base64.b64encode(SAMPLE_YAML.encode()).decode()
    assert decode_body(encoded.encode()) == SAMPLE_YAML.strip()


def test_decode_body_plain_yaml_passthrough():
    assert decode_body(SAMPLE_YAML.encode()) == SAMPLE_YAML.strip()


def test_decode_body_garbage_returns_original():
    assert decode_body(b"\x00\x01\x02 not yaml") == "\x00\x01\x02 not yaml"


def test_decode_body_empty_raises():
    with pytest.raises(ValueError, match="empty"):
        decode_body(b"   ")


def test_fetch_makes_request_with_ua(monkeypatch):
    import requests

    calls = {}

    class FakeResp:
        def raise_for_status(self):
            pass

        @property
        def content(self):
            return base64.b64encode(SAMPLE_YAML.encode())

    def fake_get(url, timeout, headers):
        calls["url"] = url
        calls["ua"] = headers["User-Agent"]
        calls["timeout"] = timeout
        return FakeResp()

    monkeypatch.setattr("requests.get", fake_get)
    fetcher = SubscriptionFetcher(timeout=7.5)
    nodes = fetcher.fetch("https://example.com/sub")
    assert [n.name for n in nodes] == ["JP1", "US1"]
    assert calls["url"] == "https://example.com/sub"
    assert calls["timeout"] == 7.5
    assert "Mozilla" in calls["ua"]
