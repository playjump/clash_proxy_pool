"""Fetch and parse clash subscriptions into node lists."""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass

import requests
import yaml

DEFAULT_TIMEOUT = 15.0
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


@dataclass
class FetchedNode:
    """One proxy node extracted from a subscription."""

    name: str
    raw: dict  # full node fields, passed through to the mihomo config


def decode_body(body: bytes) -> str:
    """Decode a subscription body: base64-wrapped YAML or plain YAML."""
    text = body.decode("utf-8", errors="replace").strip()
    if not text:
        raise ValueError("empty subscription body")
    compact = re.sub(r"\s+", "", text)  # base64 ignores whitespace
    try:
        decoded = base64.b64decode(compact).decode("utf-8", errors="replace")
        if "proxies:" in decoded:
            return decoded.strip()
    except (binascii.Error, ValueError):
        pass
    return text


def parse_nodes(subscription: str) -> list[FetchedNode]:
    """Parse YAML subscription text into FetchedNode list."""
    data = yaml.safe_load(subscription)
    if not isinstance(data, dict):
        raise ValueError("subscription is not a mapping")
    proxies = data.get("proxies")
    if not isinstance(proxies, list):
        raise ValueError("subscription has no proxies list")
    nodes = []
    for p in proxies:
        if isinstance(p, dict) and p.get("name") and p.get("server"):
            nodes.append(FetchedNode(name=str(p["name"]), raw=p))
    return nodes


class SubscriptionFetcher:
    """Fetches and parses one or more subscription URLs."""

    def __init__(self, timeout: float = DEFAULT_TIMEOUT):
        self.timeout = timeout

    def fetch(self, url: str) -> list[FetchedNode]:
        resp = requests.get(url, timeout=self.timeout, headers={"User-Agent": USER_AGENT})
        resp.raise_for_status()
        return parse_nodes(decode_body(resp.content))
