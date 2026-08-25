"""Minimal CLI: start a pool, print proxies, block until Ctrl+C (verification only)."""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path

from .config import PoolConfig, ProxyPoolError
from .pool import ProxyPool

_CLI_STOP = False


def _handle_signal(signum, frame) -> None:  # noqa: ARG001
    global _CLI_STOP
    _CLI_STOP = True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="clash-proxy-pool", description="Mihomo-based multi-node IP proxy pool")
    parser.add_argument("--url", action="append", required=True, dest="urls", help="clash subscription URL (repeatable)")
    parser.add_argument("--max-ips", type=int, default=10, help="max proxies in the pool (default: 10)")
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--port-start", type=int, default=7891)
    parser.add_argument("--mihomo-bin", default=None, help="path to a mihomo binary (default: auto-download)")
    parser.add_argument("--probe-ip", action="store_true", help="probe each proxy's real exit IP on start")
    args = parser.parse_args(argv)

    config = PoolConfig(
        sub_urls=args.urls,
        max_ips=args.max_ips,
        listen_host=args.listen_host,
        listen_port_start=args.port_start,
        mihomo_bin=Path(args.mihomo_bin) if args.mihomo_bin else None,
    )
    try:
        pool = ProxyPool(config, probe_real_ip=args.probe_ip)
    except ProxyPoolError as e:
        print(f"failed to start pool: {e}", file=sys.stderr)
        return 1

    if args.probe_ip:
        pool.real_ips_ready.wait()
    print(f"pool ready: {pool.stats().total} proxies")
    for p in pool.list_proxies():
        ip = f"  ip={p.real_ip}" if p.real_ip else ""
        down = "  status=down" if p.status == "down" else ""
        print(f"  {p.url}  ({p.name}){ip}{down}")
    print("press Ctrl+C to stop (this CLI is for verification only)")

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    global _CLI_STOP
    _CLI_STOP = False
    try:
        while not _CLI_STOP:
            if not pool.is_alive():
                print("mihomo process died unexpectedly", file=sys.stderr)
                return 1
            threading.Event().wait(1)
    finally:
        pool.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
