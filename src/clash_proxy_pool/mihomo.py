"""Mihomo integration: config plan building and subprocess control."""

from __future__ import annotations

from dataclasses import dataclass

from .config import ProxyInfo
from .fetcher import FetchedNode


def unique_node_name(sub_index: int, original_name: str, used: set[str]) -> str:
    """Build a config-safe unique node name: '<sub_index>-<sanitized name>'."""
    sanitized = original_name.replace(",", "_").replace(" ", "_")
    base = f"{sub_index}-{sanitized}"
    name = base
    i = 2
    while name in used:
        name = f"{base}-{i}"
        i += 1
    used.add(name)
    return name


@dataclass
class MihomoPlan:
    """A ready-to-run mihomo config plus the pool's public proxy descriptors."""

    config: dict
    proxies: list[ProxyInfo]
    ports: list[int]
    host: str


def build_mihomo_plan(
    subs: list[list[FetchedNode]], host: str, port_start: int, max_ips: int
) -> MihomoPlan:
    """Pick the first `max_ips` nodes in subscription order and map them to ports."""
    selected: list[tuple[str, dict]] = []
    used: set[str] = set()
    for sub_index, nodes in enumerate(subs):
        for n in nodes:
            if len(selected) >= max_ips:
                break
            selected.append((unique_node_name(sub_index, n.name, used), n.raw))
        if len(selected) >= max_ips:
            break

    proxies: list[ProxyInfo] = []
    inbounds: list[dict] = []
    rules: list[str] = []
    ports: list[int] = []
    for i, (unique_name, raw) in enumerate(selected):
        port = port_start + i
        address = f"{host}:{port}"
        ports.append(port)
        proxies.append(
            ProxyInfo(
                proxy_id=unique_name,
                name=raw["name"],
                address=address,
                url=f"http://{address}",
            )
        )
        inbounds.append({"port": port, "listen": host, "type": "mixed"})
        rules.append(f"INBOUND-PORT,{port},{unique_name}")

    rules.append("MATCH,DIRECT")
    config = {
        "mode": "rule",
        "log-level": "warning",
        "allow-lan": False,
        "inbound": inbounds,
        "proxies": [{**raw, "name": unique_name} for unique_name, raw in selected],
        "rules": rules,
    }
    return MihomoPlan(config=config, proxies=proxies, ports=ports, host=host)
