"""Mihomo integration: config plan building and subprocess control."""

from __future__ import annotations

import gzip
import logging
import os
import platform
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import requests
import yaml

from .config import MihomoError, ProxyInfo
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


logger = logging.getLogger(__name__)

CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "clash-proxy-pool"

_RELEASE_ASSET_PREFIX = {
    ("linux", "x86_64"): "mihomo-linux-amd64",
    ("linux", "aarch64"): "mihomo-linux-arm64",
    ("darwin", "x86_64"): "mihomo-darwin-amd64",
    ("darwin", "arm64"): "mihomo-darwin-arm64",
}

_READY_POLL_INTERVAL = 0.05

_GZIP_MAGIC = b"\x1f\x8b"


def _is_gzip(path: Path) -> bool:
    """True if the file still starts with gzip magic (an undecoded download)."""
    with open(path, "rb") as f:
        return f.read(2) == _GZIP_MAGIC


def ensure_mihomo_bin(explicit: Path | None = None) -> Path:
    """Return a usable mihomo binary: explicit path, cached copy, or fresh download.

    GitHub Releases 的二进制 asset 名为 '<prefix>-<tag>.gz' 且为 gzip 压缩；
    下载后必须解压再缓存。缓存副本若仍是 gzip 数据（早期 bug 写入）视为无效，
    重新下载，避免坏缓存被永久复用。
    """
    if explicit is not None:
        if not explicit.exists():
            raise MihomoError(f"mihomo binary not found: {explicit}")
        return explicit
    key = (platform.system().lower(), platform.machine().lower())
    asset_prefix = _RELEASE_ASSET_PREFIX.get(key)
    if asset_prefix is None:
        raise MihomoError(f"unsupported platform: {key} (linux/amd64, linux/arm64, darwin/amd64, darwin/arm64)")
    bin_dir = CACHE_DIR / "bin"
    bin_path = bin_dir / "mihomo"
    if bin_path.exists() and os.access(bin_path, os.X_OK) and not _is_gzip(bin_path):
        return bin_path
    bin_dir.mkdir(parents=True, exist_ok=True)
    api = requests.get("https://api.github.com/repos/MetaCubeX/mihomo/releases/latest", timeout=15)
    api.raise_for_status()
    release = api.json()
    tag = release["tag_name"]
    asset_name = f"{asset_prefix}-{tag}.gz"  # 精确匹配，避开 -compatible/-go1xx/.deb 等变体
    try:
        asset = next(a for a in release["assets"] if a["name"] == asset_name)
    except StopIteration:
        names = ", ".join(a["name"] for a in release["assets"])
        raise MihomoError(f"asset {asset_name} not found in release {tag}; available: {names}")
    tmp = bin_dir / f".mihomo-{tag}.tmp"
    with requests.get(asset["browser_download_url"], stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            shutil.copyfileobj(r.raw, f)
    try:
        payload = gzip.decompress(tmp.read_bytes())
    except (gzip.BadGzipFile, EOFError):
        tmp.unlink(missing_ok=True)
        raise MihomoError(f"downloaded asset {asset_name} is not a valid gzip file")
    tmp.write_bytes(payload)
    tmp.chmod(0o755)
    os.replace(tmp, bin_path)
    logger.info("downloaded mihomo %s to %s", tag, bin_path)
    return bin_path


class MihomoController:
    """Writes the config file and manages the mihomo child process."""

    def __init__(self, work_dir: Path, config: dict, host: str, ports: list[int], bin_path: Path):
        self.work_dir = work_dir
        self.config = config
        self.host = host
        self.ports = ports
        self.bin_path = bin_path
        self.log_file = work_dir / "mihomo.log"
        self._proc: subprocess.Popen | None = None

    @classmethod
    def create(cls, plan: "MihomoPlan", bin_path: Path, pool_id: str) -> "MihomoController":
        work_dir = CACHE_DIR / "pools" / pool_id
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / "config.yaml").write_text(
            yaml.safe_dump(plan.config, allow_unicode=True), encoding="utf-8"
        )
        return cls(work_dir, plan.config, plan.host, plan.ports, bin_path)

    def start(self, timeout: float = 30.0) -> None:
        log_f = open(self.log_file, "ab")
        self._proc = subprocess.Popen(
            [str(self.bin_path), "-d", str(self.work_dir), "-f", str(self.work_dir / "config.yaml")],
            stdout=log_f,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                if self._proc.poll() is not None:
                    raise MihomoError(
                        f"mihomo exited early with code {self._proc.returncode}; log tail:\n{self.log_tail()}"
                    )
                if all(self._port_open(p) for p in self.ports):
                    return
                time.sleep(_READY_POLL_INTERVAL)
            raise MihomoError(f"mihomo not ready within {timeout}s; log tail:\n{self.log_tail()}")
        except BaseException:
            self.stop()
            raise
        finally:
            log_f.close()

    def _port_open(self, port: int) -> bool:
        with socket.socket() as s:
            s.settimeout(0.5)
            try:
                s.connect((self.host, port))
                return True
            except OSError:
                return False

    def stop(self) -> None:
        if self._proc is None:
            return
        self._proc.terminate()
        try:
            self._proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=3)
        self._proc = None

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def log_tail(self, lines: int = 20) -> str:
        if not self.log_file.exists():
            return "(no log yet)"
        return "".join(self.log_file.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[-lines:])
