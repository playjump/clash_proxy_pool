import os
import platform
import subprocess
from pathlib import Path

import pytest

from clash_proxy_pool.config import MihomoError
from clash_proxy_pool.mihomo import CACHE_DIR, MihomoController, ensure_mihomo_bin


@pytest.fixture(autouse=True)
def _isolate_cache(tmp_path, monkeypatch):
    """Point mihomo.CACHE_DIR at the test's tmp_path so config writing never
    touches the real user cache and path assertions below stay sandboxed."""
    monkeypatch.setattr("clash_proxy_pool.mihomo.CACHE_DIR", tmp_path)


def make_controller(tmp_path: Path, ports=(7891,)) -> MihomoController:
    plan_config = {
        "mode": "rule",
        "inbound": [{"port": p, "listen": "127.0.0.1", "type": "mixed"} for p in ports],
        "proxies": [{"name": "0-A", "type": "ss", "server": "1.1.1.1", "port": 8388}],
        "rules": [f"INBOUND-PORT,{ports[0]},0-A", "MATCH,DIRECT"],
    }
    return MihomoController.create(
        plan=type("P", (), {"config": plan_config, "ports": list(ports), "host": "127.0.0.1"})(),
        bin_path=tmp_path / "mihomo",
        pool_id="test-pool",
    )


class FakeProc:
    def __init__(self, exit_code=None):
        self.exit_code = exit_code
        self.returncode = exit_code  # Popen.returncode 是属性
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.exit_code

    def terminate(self):
        self.terminated = True
        self.exit_code = 0

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return self.exit_code


def test_ensure_bin_explicit_missing_raises(tmp_path):
    with pytest.raises(MihomoError, match="not found"):
        ensure_mihomo_bin(tmp_path / "missing")


def test_ensure_bin_explicit_valid(tmp_path):
    bin_path = tmp_path / "mihomo"
    bin_path.touch()
    assert ensure_mihomo_bin(bin_path) == bin_path


def test_ensure_bin_cached_reused(tmp_path, monkeypatch):
    cached = tmp_path / "bin" / "mihomo"
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    monkeypatch.setattr("os.access", lambda p, m: True)
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(b"\x7fELFfake-binary")  # 非 gzip 才能通过有效性检查

    def boom(*a, **k):
        raise AssertionError("must not hit the network when cached")

    monkeypatch.setattr("requests.get", boom)
    assert ensure_mihomo_bin() == cached


def test_ensure_bin_unsupported_platform(tmp_path, monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Windows")
    with pytest.raises(MihomoError, match="unsupported platform"):
        ensure_mihomo_bin()


def _fake_download(monkeypatch, assets, payload):
    """Install a requests.get mock serving the GitHub API and a gz asset."""
    import gzip
    import io

    seen: list[str] = []

    class FakeResp:
        def __init__(self, url):
            self.url = url

        def raise_for_status(self):
            pass

        def json(self):
            return {"tag_name": "v1.19.29", "assets": assets}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        @property
        def raw(self):
            return io.BytesIO(gzip.compress(payload))

    monkeypatch.setattr("requests.get", lambda url, **kw: (seen.append(url), FakeResp(url))[1])
    return seen


def test_ensure_bin_downloads_decompresses_and_selects_exact_asset(tmp_path, monkeypatch):
    """精确匹配 '<prefix>-<tag>.gz'：不能选中 -compatible / -go1xx / .deb 等变体，且需解压。"""
    monkeypatch.setattr("clash_proxy_pool.mihomo.CACHE_DIR", tmp_path)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    payload = b"\x7fELF" + b"\x00" * 64
    assets = [
        {"name": "mihomo-linux-amd64-compatible-v1.19.29.gz", "browser_download_url": "https://x/compatible"},
        {"name": "mihomo-linux-amd64-v1.19.29.gz", "browser_download_url": "https://x/primary"},
        {"name": "mihomo-linux-amd64-v1.19.29.deb", "browser_download_url": "https://x/deb"},
    ]
    seen = _fake_download(monkeypatch, assets, payload)
    result = ensure_mihomo_bin()
    assert result == tmp_path / "bin" / "mihomo"
    assert result.read_bytes() == payload  # 已解压
    assert os.access(result, os.X_OK)
    assert seen[1] == "https://x/primary"  # 精确命中主 asset，未误选变体


def test_ensure_bin_replaces_poisoned_gzip_cache(tmp_path, monkeypatch):
    """缓存里是 gzip 数据（旧 bug 写入）时不能复用，必须重新下载。"""
    monkeypatch.setattr("clash_proxy_pool.mihomo.CACHE_DIR", tmp_path)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    cached = tmp_path / "bin" / "mihomo"
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(b"\x1f\x8b" + b"garbage")
    os.chmod(cached, 0o755)
    payload = b"\x7fELF" + b"\x00" * 64
    assets = [{"name": "mihomo-linux-amd64-v1.19.29.gz", "browser_download_url": "https://x/primary"}]
    _fake_download(monkeypatch, assets, payload)
    result = ensure_mihomo_bin()
    assert result.read_bytes() == payload  # 重新下载并替换坏缓存


def test_controller_start_ready(tmp_path, monkeypatch):
    ctrl = make_controller(tmp_path)
    assert (tmp_path / "pools" / "test-pool" / "config.yaml").exists()
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: FakeProc())
    monkeypatch.setattr(MihomoController, "_port_open", lambda self, port: True)
    ctrl.start()
    assert ctrl.is_alive()


def test_controller_start_early_exit(tmp_path, monkeypatch):
    ctrl = make_controller(tmp_path)
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: FakeProc(exit_code=1))
    monkeypatch.setattr(MihomoController, "_port_open", lambda self, port: True)
    with pytest.raises(MihomoError, match="exited early"):
        ctrl.start()


def test_controller_start_timeout(tmp_path, monkeypatch):
    ctrl = make_controller(tmp_path)
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: FakeProc())
    monkeypatch.setattr(MihomoController, "_port_open", lambda self, port: False)
    with pytest.raises(MihomoError, match="not ready"):
        ctrl.start(timeout=0.5)


def test_controller_stop_terminates_then_kills(tmp_path, monkeypatch):
    ctrl = make_controller(tmp_path)

    class FakeSlowProc(FakeProc):
        def __init__(self, exit_code=None):
            super().__init__(exit_code)
            self._waited = 0

        def wait(self, timeout=None):
            # Only the first wait (after terminate) times out; the second wait
            # (after kill) returns, as a real killed process would.
            self._waited += 1
            if self._waited == 1:
                raise subprocess.TimeoutExpired(cmd="mihomo", timeout=timeout)
            return self.exit_code

    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: FakeSlowProc())
    monkeypatch.setattr(MihomoController, "_port_open", lambda self, port: True)
    ctrl.start()
    ctrl.stop()
    # FakeProc.wait 首次 raise TimeoutExpired → stop 走 kill 分支
    # 断言 stop 后 is_alive() 为 False（_proc 被置 None 或进程已退）
    assert not ctrl.is_alive()


def test_controller_config_written(tmp_path):
    ctrl = make_controller(tmp_path)
    cfg = (tmp_path / "pools" / "test-pool" / "config.yaml").read_text()
    assert "INBOUND-PORT,7891,0-A" in cfg
