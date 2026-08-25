"""Data models and exceptions for clash-proxy-pool."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path


class ProxyPoolError(Exception):
    """Base class for all clash-proxy-pool errors."""


class SubscriptionError(ProxyPoolError):
    """All subscriptions failed to fetch or parse."""


class MihomoError(ProxyPoolError):
    """mihomo failed to start, crashed, or binary could not be obtained."""


class PoolClosedError(ProxyPoolError):
    """Operation attempted on a closed pool."""


class PoolAlreadyExistsError(ProxyPoolError):
    """A second ProxyPool instance was created in the same process."""


@dataclass
class PoolConfig:
    """Configuration for a ProxyPool instance."""

    sub_urls: list[str]
    max_ips: int = 10
    listen_host: str = "127.0.0.1"
    listen_port_start: int = 7891
    mihomo_bin: Path | None = None
    health_check: bool = False
    health_check_interval: float = 30.0
    health_check_timeout: float = 5.0
    health_check_concurrency: int = 8
    health_check_targets: list[str] = field(default_factory=lambda: [
        "http://www.gstatic.com/generate_204",
        "http://connect.rom.miui.com/generate_204",
    ])
    health_check_max_failures: int = 2


@dataclass
class ProxyInfo:
    """Public description of one pooled proxy. Copies are returned to callers."""

    proxy_id: str
    name: str
    address: str
    url: str
    real_ip: str | None = None
    status: str = "available"
    usage_count: int = 0
    held_by: str | None = None
    acquired_at: datetime | None = None


@dataclass
class PoolStats:
    """Snapshot of pool-wide counters."""

    total: int = 0
    available: int = 0
    in_use: int = 0
    down: int = 0
    total_usage_count: int = 0
    failed_subscriptions: int = 0
