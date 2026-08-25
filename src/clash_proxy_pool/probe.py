"""Real-IP probing: ask external IP services through a pool listener.

每个池 listener 通过 SpecialProxy 固定到单一节点，因此经 listener 请求外部
IP 服务返回的即该节点的真实出口 IP。
"""

from __future__ import annotations

import ipaddress
import logging

import requests

logger = logging.getLogger(__name__)

DEFAULT_IP_SERVICES = [
    "https://api.ipify.org",
    "https://api.ip.sb/ip",
    "https://icanhazip.com",
    "https://ipinfo.io/ip",
]

# 单服务超时：探测是串行按序切换的，总耗时上限 ≈ len(services) × timeout
DEFAULT_TIMEOUT = 10.0

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def _is_valid_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text.strip())
        return True
    except ValueError:
        return False


def request_through_proxy(
    url: str, proxy_url: str, timeout: float
) -> requests.Response | None:
    """经 proxy_url 发 GET；传输层失败/超时返回 None，HTTP 状态码由调用方判断。"""
    try:
        # 显式 proxies 覆盖环境变量代理（本机 LAN Clash 偶发拒连），
        # 保证探测流量只走池内 listener
        return requests.get(
            url,
            proxies={"http": proxy_url, "https": proxy_url},
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
        )
    except requests.RequestException:
        return None


def probe_real_ip(
    proxy_url: str,
    services: list[str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> str | None:
    """Return the exit IP seen through `proxy_url`, or None if every service failed.

    按顺序尝试各 IP 服务：请求异常、HTTP 错误或响应不是 IP 都视为该服务失败，
    切换下一个；全部失败返回 None（调用方决定如何记录，绝不抛出）。
    """
    for url in services or DEFAULT_IP_SERVICES:
        resp = request_through_proxy(url, proxy_url, timeout)
        if resp is None:
            continue
        try:
            resp.raise_for_status()
        except requests.RequestException:
            continue
        ip = resp.text.strip()
        if _is_valid_ip(ip):
            return ip
    return None
