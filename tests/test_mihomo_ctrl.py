import os
import platform
import subprocess
from pathlib import Path

import pytest
import requests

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
        "listeners": [
            {"name": f"0-A-{i}", "type": "mixed", "port": p, "listen": "127.0.0.1", "proxy": "0-A"}
            for i, p in enumerate(ports)
        ],
        "proxies": [{"name": "0-A", "type": "ss", "server": "1.1.1.1", "port": 8388}],
        "rules": ["MATCH,DIRECT"],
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
    assert "listeners:" in cfg
    assert "proxy: 0-A" in cfg
    assert "MATCH,DIRECT" in cfg
    assert "INBOUND-PORT" not in cfg


def test_controller_config_and_workdir_permissions(tmp_path):
    """订阅含密码/UUID 等机密：config.yaml 必须 0600，pool 工作目录 0700。"""
    make_controller(tmp_path)
    work_dir = tmp_path / "pools" / "test-pool"
    assert (work_dir.stat().st_mode & 0o777) == 0o700
    assert ((work_dir / "config.yaml").stat().st_mode & 0o777) == 0o600


def test_ensure_bin_api_connection_error_wrapped(tmp_path, monkeypatch):
    """首用路径的网络失败必须包装成 MihomoError（提示手动下载 + mihomo_bin），不能裸抛。"""
    monkeypatch.setattr("clash_proxy_pool.mihomo.CACHE_DIR", tmp_path)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")

    def boom(*a, **k):
        raise requests.ConnectionError("no route to host")

    monkeypatch.setattr("requests.get", boom)
    with pytest.raises(MihomoError, match="mihomo_bin"):
        ensure_mihomo_bin()


def test_ensure_bin_api_http_error_wrapped(tmp_path, monkeypatch):
    """GitHub API 返回错误状态（如未认证限流 403）→ HTTPError 必须包装成 MihomoError。"""
    monkeypatch.setattr("clash_proxy_pool.mihomo.CACHE_DIR", tmp_path)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")

    class FakeResp:
        def raise_for_status(self):
            raise requests.HTTPError("403 rate limit")

    monkeypatch.setattr("requests.get", lambda *a, **k: FakeResp())
    with pytest.raises(MihomoError, match="mihomo_bin"):
        ensure_mihomo_bin()


def test_ensure_bin_api_non_json_response_wrapped(tmp_path, monkeypatch):
    """API 返回非 JSON（如 HTML 限流页）→ JSONDecodeError 必须包装成 MihomoError。"""
    monkeypatch.setattr("clash_proxy_pool.mihomo.CACHE_DIR", tmp_path)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")

    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            raise requests.exceptions.JSONDecodeError("Expecting value", "doc", 0)

    monkeypatch.setattr("requests.get", lambda *a, **k: FakeResp())
    with pytest.raises(MihomoError, match="mihomo_bin"):
        ensure_mihomo_bin()


def test_ensure_bin_download_error_wrapped_and_tmp_cleaned(tmp_path, monkeypatch):
    """下载阶段网络失败 → 包装成 MihomoError 且不留半成品 tmp 文件。"""
    monkeypatch.setattr("clash_proxy_pool.mihomo.CACHE_DIR", tmp_path)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")

    class FakeResp:
        def __init__(self, url):
            self.url = url

        def raise_for_status(self):
            if "releases/latest" not in self.url:
                raise requests.ConnectionError("download aborted")

        def json(self):
            return {
                "tag_name": "v1.19.29",
                "assets": [
                    {"name": "mihomo-linux-amd64-v1.19.29.gz", "browser_download_url": "https://x/asset"}
                ],
            }

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        @property
        def raw(self):
            raise AssertionError("copyfileobj must not be reached")

    monkeypatch.setattr("requests.get", lambda url, **kw: FakeResp(url))
    with pytest.raises(MihomoError, match="mihomo_bin"):
        ensure_mihomo_bin()
    assert not (tmp_path / "bin" / ".mihomo-v1.19.29.tmp").exists()


def test_ensure_bin_mid_stream_gzip_corruption_reports_invalid(tmp_path, monkeypatch):
    """gzip 魔数完好但 deflate 流中途损坏（zlib.error）→ 报 'not a valid gzip' 而非裸抛。"""
    import gzip
    import io

    monkeypatch.setattr("clash_proxy_pool.mihomo.CACHE_DIR", tmp_path)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    good = gzip.compress(b"x" * 1000)
    corrupt = good[:10] + b"\x00garbage-not-deflate-data" + good[-8:]  # 保留魔数，破坏数据流

    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "tag_name": "v1.19.29",
                "assets": [
                    {"name": "mihomo-linux-amd64-v1.19.29.gz", "browser_download_url": "https://x/asset"}
                ],
            }

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        @property
        def raw(self):
            return io.BytesIO(corrupt)

    monkeypatch.setattr("requests.get", lambda url, **kw: FakeResp())
    with pytest.raises(MihomoError, match="not a valid gzip"):
        ensure_mihomo_bin()
    assert not (tmp_path / "bin" / ".mihomo-v1.19.29.tmp").exists()
