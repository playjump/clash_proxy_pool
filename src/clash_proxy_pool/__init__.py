"""Mihomo-based multi-node IP proxy pool for crawlers."""

from .config import (
    MihomoError,
    PoolAlreadyExistsError,
    PoolClosedError,
    PoolConfig,
    PoolStats,
    ProxyInfo,
    ProxyPoolError,
    SubscriptionError,
)
from .pool import ProxyPool

__version__ = "0.1.0"

__all__ = [
    "ProxyPool",
    "PoolConfig",
    "ProxyInfo",
    "PoolStats",
    "ProxyPoolError",
    "SubscriptionError",
    "MihomoError",
    "PoolClosedError",
    "PoolAlreadyExistsError",
    "__version__",
]
