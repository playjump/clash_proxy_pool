# Clash Proxy Pool (MVP) 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现基于单 mihomo 实例多 mixed-inbound 的 Python IP 代理池库，支持多订阅、独占/共享获取、归还计数，可 pip 安装。

**Architecture:** 单 mihomo 子进程 + N 个 mixed 监听端口（`listeners` 数组，每端口经 `proxy` 字段（SpecialProxy）钉扎一个订阅节点）；`ProxyPool` 门面组合 `SubscriptionFetcher`（拉订阅）→ `build_mihomo_plan`（生成配置+ProxyInfo）→ `MihomoController`（进程生命周期）→ `PoolManager`（线程安全状态机）。所有状态在库进程内，同步 API。

**Tech Stack:** Python ≥ 3.10, uv, pytest, pyyaml, requests

**规格文档:** `docs/superpowers/specs/2026-08-15-clash-proxy-pool-design.md`

## Global Constraints

- 依赖最小化：仅 `pyyaml>=6.0`、`requests>=2.31`；`requires-python = ">=3.10"`（2026-08-15 放宽，实测 3.10 全量绿 / 3.9 库可导入但 dev 的 pytest 9.1.1 要求 ≥3.10）
- 依赖与虚拟环境一律用 uv 管理（`uv sync` / `uv run pytest`），src 布局
- 同步 acquire 无可用时**返回 `None`**，不抛异常
- `release()` 幂等：对已 available 的代理是 no-op（不重复计数）；对未知 id 也是 no-op；每次有效归还 `usage_count += 1`
- 返回给调用者的 `ProxyInfo` 必须是**副本**（内部状态不被外部篡改）
- 节点按订阅顺序取前 `max_ips` 个；端口从 `listen_port_start` 顺序分配；返回地址格式 `http://<host>:<port>`（mixed 端口）
- 缓存目录 `~/.cache/clash-proxy-pool/`（尊重 `XDG_CACHE_HOME`）；二进制缓存到 `<cache>/bin/mihomo`，池目录 `<cache>/pools/<pool_id>/`
- 支持的平台键：linux/amd64、linux/arm64、darwin/amd64、darwin/arm64；其余平台抛 `MihomoError`
- 单元测试不得依赖真实网络、真实订阅、真实 mihomo 二进制（集成测试用 `@pytest.mark.integration` 标记，默认跳过）
- mihomo 配置内节点名必须是唯一且安全的：`<订阅序号>-<原始名>`，`,` 和空格替换为 `_`，重名追加 `-2`、`-3` 后缀；配置内 `name` 用该唯一名，`ProxyInfo.name` 保留订阅原名，`proxy_id` = 该唯一名
- 同进程只允许一个 `ProxyPool` 实例，第二个抛 `PoolAlreadyExistsError`
- 每个任务结束时 `uv run pytest` 全绿（默认排除 integration）并 commit

---

## File Structure

```
clash-proxy-pool/
├── pyproject.toml            # 项目元数据、依赖、pytest 配置、CLI 入口
├── .gitignore                # (已存在)
├── README.md                 # 使用文档（Task 8）
├── src/clash_proxy_pool/
│   ├── __init__.py           # 版本号；Task 8 补全公共导出
│   ├── config.py             # PoolConfig / ProxyInfo / PoolStats / 异常类（无内部依赖）
│   ├── fetcher.py            # SubscriptionFetcher / FetchedNode / decode_body / parse_nodes（依赖 config 之外的纯逻辑）
│   ├── mihomo.py             # build_mihomo_plan / unique_node_name / ensure_mihomo_bin / MihomoController / MihomoPlan
│   ├── manager.py            # PoolManager 线程安全状态机（依赖 config）
│   ├── pool.py               # ProxyPool 门面（依赖全部以上模块）
│   └── cli.py                # clash-proxy-pool CLI（Task 8）
└── tests/
    ├── test_smoke.py         # 包可导入
    ├── test_config.py        # 数据模型默认值
    ├── test_fetcher.py       # 订阅解码/解析/拉取
    ├── test_mihomo_plan.py   # 配置生成 golden 测试
    ├── test_mihomo_ctrl.py   # 二进制下载/进程生命周期（mock 网络与子进程）
    ├── test_manager.py       # 状态机
    ├── test_pool.py          # 门面（fake 组件）
    ├── test_cli.py           # CLI（mock ProxyPool）
    └── test_integration.py   # @integration：真实订阅+真实 mihomo，默认跳过
```

依赖方向：`config` ← `fetcher`/`manager`；`config`+`fetcher` ← `mihomo`；`mihomo`+`manager`+`fetcher`+`config` ← `pool`；`pool` ← `cli`。无环。

---

### Task 1: 项目脚手架（uv + pyproject + 包骨架）

**Files:**
- Create: `pyproject.toml`
- Create: `src/clash_proxy_pool/__init__.py`
- Create: `tests/test_smoke.py`

**Interfaces:**
- Consumes: 无
- Produces: 可 `uv sync` 的项目；`clash_proxy_pool` 包可导入；`uv run pytest` 可运行

- [ ] **Step 1: 创建 pyproject.toml**

```toml
[project]
name = "clash-proxy-pool"
version = "0.1.0"
description = "Mihomo-based multi-node IP proxy pool for crawlers"
readme = "README.md"
requires-python = ">=3.10"
dependencies = [
    "pyyaml>=6.0",
    "requests>=2.31",
]

[project.scripts]
clash-proxy-pool = "clash_proxy_pool.cli:main"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/clash_proxy_pool"]

[tool.pytest.ini_options]
testpaths = ["tests"]
markers = [
    "integration: requires a real subscription URL and mihomo binary (default skipped)",
]
```

（`readme = "README.md"` 在 Task 8 创建 README 前，先放一个空文件 `README.md` 占位，否则 `uv sync` 报错。）

- [ ] **Step 2: 创建包骨架与冒烟测试**

`src/clash_proxy_pool/__init__.py`:
```python
"""Mihomo-based multi-node IP proxy pool for crawlers."""

__version__ = "0.1.0"
```

`tests/test_smoke.py`:
```python
def test_package_importable():
    import clash_proxy_pool

    assert clash_proxy_pool.__version__ == "0.1.0"
```

- [ ] **Step 3: 空 README 占位 + uv sync**

```bash
touch README.md
uv sync
```

Expected: `.venv/` 与 `uv.lock` 生成，无报错。

- [ ] **Step 4: 运行测试**

Run: `uv run pytest -q`
Expected: PASS (1 passed)

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml uv.lock README.md src/ tests/
git commit -m "chore: scaffold uv project with pytest and src layout"
```

---

### Task 2: 数据模型（config.py）

**Files:**
- Create: `src/clash_proxy_pool/config.py`
- Create: `tests/test_config.py`

**Interfaces:**
- Consumes: 无
- Produces:
  - `PoolConfig(sub_urls: list[str], max_ips: int = 10, listen_host: str = "127.0.0.1", listen_port_start: int = 7891, mihomo_bin: Path | None = None)`
  - `ProxyInfo(proxy_id, name, address, url, real_ip=None, status="available", usage_count=0, held_by=None, acquired_at=None)`
  - `PoolStats(total=0, available=0, in_use=0, total_usage_count=0, failed_subscriptions=0)`
  - 异常：`ProxyPoolError`(基类)、`SubscriptionError`、`MihomoError`、`PoolClosedError`、`PoolAlreadyExistsError`（全部继承 `ProxyPoolError`）

- [ ] **Step 1: 写失败测试**

`tests/test_config.py`:
```python
from pathlib import Path

from clash_proxy_pool.config import (
    MihomoError,
    PoolAlreadyExistsError,
    PoolClosedError,
    PoolConfig,
    PoolStats,
    ProxyInfo,
    ProxyPoolError,
    SubscriptionError,
)


def test_pool_config_defaults():
    cfg = PoolConfig(sub_urls=["https://example.com/sub"])
    assert cfg.max_ips == 10
    assert cfg.listen_host == "127.0.0.1"
    assert cfg.listen_port_start == 7891
    assert cfg.mihomo_bin is None


def test_proxy_info_defaults():
    p = ProxyInfo(proxy_id="0-A", name="A", address="127.0.0.1:7891", url="http://127.0.0.1:7891")
    assert p.real_ip is None
    assert p.status == "available"
    assert p.usage_count == 0
    assert p.held_by is None
    assert p.acquired_at is None


def test_pool_stats_defaults():
    s = PoolStats()
    assert (s.total, s.available, s.in_use, s.total_usage_count, s.failed_subscriptions) == (0, 0, 0, 0, 0)


def test_exceptions_inherit_base():
    for exc in (SubscriptionError, MihomoError, PoolClosedError, PoolAlreadyExistsError):
        assert issubclass(exc, ProxyPoolError)
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_config.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'clash_proxy_pool.config'`

- [ ] **Step 3: 实现 config.py**

```python
"""Data models and exceptions for clash-proxy-pool."""

from __future__ import annotations

from dataclasses import dataclass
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
    total_usage_count: int = 0
    failed_subscriptions: int = 0
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_config.py -q`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add src/clash_proxy_pool/config.py tests/test_config.py
git commit -m "feat: add data models and exception hierarchy"
```

---

### Task 3: 订阅拉取与解析（fetcher.py）

**Files:**
- Create: `src/clash_proxy_pool/fetcher.py`
- Create: `tests/test_fetcher.py`

**Interfaces:**
- Consumes: 无（独立于 config.py）
- Produces:
  - `FetchedNode(name: str, raw: dict)` — `raw` 为订阅 YAML 中该节点完整字段（透传给 mihomo 配置）
  - `decode_body(body: bytes) -> str` — base64 包裹的 YAML 或明文 YAML
  - `parse_nodes(subscription: str) -> list[FetchedNode]` — 缺 `name` 或 `server` 的节点跳过
  - `SubscriptionFetcher(timeout: float = 15.0)`、`.fetch(url: str) -> list[FetchedNode]`（HTTP 非 2xx 抛 `requests.HTTPError`）

- [ ] **Step 1: 写失败测试**

`tests/test_fetcher.py`:
```python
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

    def fake_get(url, timeout, headers):
        calls["url"] = url
        calls["ua"] = headers["User-Agent"]
        calls["timeout"] = timeout
        return requests.Response()  # 未 raise_for_status 前不会用到 body

    class FakeResp:
        def raise_for_status(self):
            pass

        @property
        def content(self):
            return base64.b64encode(SAMPLE_YAML.encode())

    monkeypatch.setattr("requests.get", fake_get)
    fetcher = SubscriptionFetcher(timeout=7.5)
    nodes = fetcher.fetch("https://example.com/sub")
    assert [n.name for n in nodes] == ["JP1", "US1"]
    assert calls["url"] == "https://example.com/sub"
    assert calls["timeout"] == 7.5
    assert "Mozilla" in calls["ua"]
```

（上例中 `fake_get` 返回 `requests.Response()` 与 `FakeResp` 混用属于测试草稿——**正确实现**：`fake_get` 直接返回一个行为正确的 fake 响应对象，见 Step 3 注释。最终以能通过为准，删掉不用的分支。）

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_fetcher.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'clash_proxy_pool.fetcher'`

- [ ] **Step 3: 实现 fetcher.py**

```python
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
            return decoded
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
```

修正测试中的 `test_fetch_makes_request_with_ua` 为（替换 Step 1 中该测试的 fake 部分）：

```python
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
```

（最终 `tests/test_fetcher.py` 中只保留修正后的版本。）

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_fetcher.py -q`
Expected: PASS (7 passed)

- [ ] **Step 5: Commit**

```bash
git add src/clash_proxy_pool/fetcher.py tests/test_fetcher.py
git commit -m "feat: fetch and parse clash subscriptions"
```

---

### Task 4: 配置生成（mihomo.py 中的 build_mihomo_plan）

**Files:**
- Create: `src/clash_proxy_pool/mihomo.py`（本任务只含 plan 构建部分；进程控制 Task 6 追加）
- Create: `tests/test_mihomo_plan.py`

**Interfaces:**
- Consumes: `FetchedNode`（Task 3）、`ProxyInfo`/`MihomoError`（Task 2）
- Produces:
  - `unique_node_name(sub_index: int, original_name: str, used: set[str]) -> str` — 内部助手
  - `MihomoPlan(config: dict, proxies: list[ProxyInfo], ports: list[int], host: str)`
  - `build_mihomo_plan(subs: list[list[FetchedNode]], host: str, port_start: int, max_ips: int) -> MihomoPlan` — 按订阅顺序取前 `max_ips` 个；config 为可直接 `yaml.safe_dump` 的 dict

- [ ] **Step 1: 写失败测试**

`tests/test_mihomo_plan.py`:
```python
from clash_proxy_pool.fetcher import FetchedNode
from clash_proxy_pool.mihomo import build_mihomo_plan, unique_node_name

NODE_A = {"name": "Japan,Tokyo 1", "type": "ss", "server": "1.1.1.1", "port": 8388}
NODE_B = {"name": "US-1", "type": "ss", "server": "2.2.2.2", "port": 8388}
NODE_C = {"name": "HK-1", "type": "ss", "server": "3.3.3.3", "port": 8388}


def subs(nodes):
    return [[FetchedNode(name=n["name"], raw=n) for n in nodes]]


def test_plan_takes_first_max_ips_in_order():
    plan = build_mihomo_plan(subs([NODE_A, NODE_B, NODE_C]), "127.0.0.1", 7891, max_ips=2)
    assert [p.name for p in plan.proxies] == ["Japan,Tokyo 1", "US-1"]
    assert [p.proxy_id for p in plan.proxies] == ["0-Japan_Tokyo_1", "0-US-1"]
    assert plan.ports == [7891, 7892]
    assert plan.host == "127.0.0.1"


def test_plan_proxy_info_fields():
    plan = build_mihomo_plan(subs([NODE_A]), "127.0.0.1", 7891, max_ips=10)
    p = plan.proxies[0]
    assert p.address == "127.0.0.1:7891"
    assert p.url == "http://127.0.0.1:7891"
    assert p.real_ip is None
    assert p.status == "available"


def test_plan_config_shape():
    plan = build_mihomo_plan(subs([NODE_A, NODE_B]), "127.0.0.1", 7891, max_ips=10)
    cfg = plan.config
    assert cfg["mode"] == "rule"
    assert cfg["allow-lan"] is False
    assert cfg["listeners"] == [
        {"name": "0-Japan_Tokyo_1", "type": "mixed", "port": 7891, "listen": "127.0.0.1", "proxy": "0-Japan_Tokyo_1"},
        {"name": "0-US-1", "type": "mixed", "port": 7892, "listen": "127.0.0.1", "proxy": "0-US-1"},
    ]
    assert cfg["proxies"][0]["name"] == "0-Japan_Tokyo_1"
    assert cfg["proxies"][0]["server"] == "1.1.1.1"  # 原始字段透传
    assert cfg["rules"] == ["MATCH,DIRECT"]


def test_plan_dedup_names_across_subscriptions():
    two_subs = [subs([NODE_B]), subs([NODE_B])]  # 两个订阅都有 "US-1"
    plan = build_mihomo_plan(two_subs, "127.0.0.1", 7891, max_ips=10)
    assert [p.proxy_id for p in plan.proxies] == ["0-US-1", "1-US-1"]


def test_plan_empty_selection():
    plan = build_mihomo_plan(subs([NODE_A]), "127.0.0.1", 7891, max_ips=0)
    assert plan.proxies == []
    assert plan.config["listeners"] == []
    assert plan.config["rules"] == ["MATCH,DIRECT"]


def test_unique_node_name_sanitizes_and_dedups():
    used: set[str] = set()
    assert unique_node_name(0, "Japan,Tokyo 1", used) == "0-Japan_Tokyo_1"
    assert unique_node_name(0, "Japan,Tokyo 1", used) == "0-Japan_Tokyo_1-2"
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_mihomo_plan.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'clash_proxy_pool.mihomo'`

- [ ] **Step 3: 实现 plan 构建（mihomo.py 上半部分）**

```python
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
    listeners: list[dict] = []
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
        listeners.append(
            {"name": unique_name, "type": "mixed", "port": port, "listen": host, "proxy": unique_name}
        )

    config = {
        "mode": "rule",
        "log-level": "warning",
        "allow-lan": False,
        "listeners": listeners,
        "proxies": [{**raw, "name": unique_name} for unique_name, raw in selected],
        "rules": ["MATCH,DIRECT"],
    }
    return MihomoPlan(config=config, proxies=proxies, ports=ports, host=host)
```

注意：`{**raw, "name": unique_name}` —— **必须**把 `name` 放在展开之后，否则 raw 里的原名会覆盖唯一名。

**schema 勘误（2026-08-15 最终审查实证，已对照 MetaCubeX/mihomo Meta 分支源码 + 真实二进制 `mihomo -t` 验证）**：原蓝图使用 `inbound` 键与 `INBOUND-PORT` 规则，两者在 mihomo 中均不存在——监听器数组键是 `listeners`，且每个 listener **必须**带唯一 `name`（mihomo 按 name 键控，重名解析失败）；`INBOUND-PORT` 不是规则类型（会整份配置解析失败，mihomo 启动即退）。正确做法：每 listener 加 `"proxy": <唯一节点名>` 字段（mihomo `SpecialProxy`，语义为"该端口流量直接路由到指定节点"），rules 只留 `MATCH,DIRECT` 兜底。上列测试与实现已按修正后 schema 更新。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_mihomo_plan.py -q`
Expected: PASS (6 passed)

- [ ] **Step 5: Commit**

```bash
git add src/clash_proxy_pool/mihomo.py tests/test_mihomo_plan.py
git commit -m "feat: build mihomo multi-inbound config plan"
```

---

### Task 5: 池状态机（manager.py）

**Files:**
- Create: `src/clash_proxy_pool/manager.py`
- Create: `tests/test_manager.py`

**Interfaces:**
- Consumes: `ProxyInfo`、`PoolStats`（Task 2）
- Produces:
  - `PoolManager(proxies: list[ProxyInfo])`
  - `acquire(shared: bool = False) -> ProxyInfo | None` — 独占：available 中随机，标记 in_use/held_by/acquired_at；共享：全部中随机，不改状态。返回副本
  - `release(proxy: ProxyInfo | str) -> None` — 幂等；有效归还 `usage_count += 1`
  - `list_proxies() -> list[ProxyInfo]`（副本列表）
  - `stats() -> PoolStats`

- [ ] **Step 1: 写失败测试**

`tests/test_manager.py`:
```python
import threading

from clash_proxy_pool.config import ProxyInfo
from clash_proxy_pool.manager import PoolManager


def make_proxy(pid: str) -> ProxyInfo:
    return ProxyInfo(proxy_id=pid, name=pid, address=f"127.0.0.1:{7900 + int(pid)}", url=f"http://127.0.0.1:{7900 + int(pid)}")


def make_pool(n: int = 3) -> PoolManager:
    return PoolManager([make_proxy(str(i)) for i in range(n)])


def test_acquire_exclusive_marks_in_use():
    pool = make_pool(1)
    p = pool.acquire()
    assert p is not None
    assert p.status == "in_use"
    assert pool.stats().available == 0
    assert pool.stats().in_use == 1


def test_acquire_exclusive_exhausts():
    pool = make_pool(1)
    pool.acquire()
    assert pool.acquire() is None  # 无可用 → None，不抛异常


def test_acquire_exclusive_returns_distinct_proxies():
    pool = make_pool(3)
    got = {pool.acquire().proxy_id for _ in range(3)}
    assert got == {"0", "1", "2"}
    assert pool.acquire() is None


def test_acquire_shared_ignores_status():
    pool = make_pool(1)
    first = pool.acquire()  # 独占拿走唯一代理
    second = pool.acquire(shared=True)
    assert second is not None
    assert second.proxy_id == first.proxy_id
    assert pool.stats().in_use == 1  # 共享不改状态


def test_release_returns_and_counts():
    pool = make_pool(1)
    p = pool.acquire()
    pool.release(p)
    assert pool.stats().available == 1
    assert pool.stats().total_usage_count == 1
    assert pool.acquire() is not None


def test_release_accepts_id_string():
    pool = make_pool(1)
    p = pool.acquire()
    pool.release(p.proxy_id)
    assert pool.stats().available == 1


def test_release_is_idempotent():
    pool = make_pool(1)
    p = pool.acquire()
    pool.release(p)
    pool.release(p)  # 已 available，no-op
    assert pool.stats().total_usage_count == 1


def test_release_unknown_id_is_noop():
    pool = make_pool(1)
    pool.release("nope")
    assert pool.stats().total_usage_count == 0


def test_acquire_returns_copy_not_internal_state():
    pool = make_pool(1)
    p = pool.acquire()
    p.status = "available"  # 篡改外部副本
    assert pool.stats().in_use == 1  # 内部状态不受影响


def test_stats_totals():
    pool = make_pool(3)
    a = pool.acquire()
    pool.acquire()
    pool.release(a)
    s = pool.stats()
    assert (s.total, s.available, s.in_use, s.total_usage_count) == (3, 2, 1, 1)


def test_concurrent_acquire_release_consistent():
    pool = make_pool(4)
    errors: list[Exception] = []
    total = 200

    def worker():
        try:
            for _ in range(total):
                while True:
                    p = pool.acquire()
                    if p is not None:
                        break
                pool.release(p)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert pool.stats().total_usage_count == total * 8
    assert pool.stats().available == 4
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_manager.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'clash_proxy_pool.manager'`

- [ ] **Step 3: 实现 manager.py**

```python
"""Thread-safe in-memory pool state machine."""

from __future__ import annotations

import logging
import random
import threading
import uuid
from dataclasses import replace
from datetime import datetime

from .config import ProxyInfo, PoolStats

logger = logging.getLogger(__name__)


class PoolManager:
    """Owns proxy state transitions. All public methods are thread-safe."""

    def __init__(self, proxies: list[ProxyInfo]):
        self._proxies = {p.proxy_id: p for p in proxies}
        self._lock = threading.Lock()

    def acquire(self, shared: bool = False) -> ProxyInfo | None:
        with self._lock:
            if not self._proxies:
                return None
            if shared:
                p = random.choice(list(self._proxies.values()))
                return replace(p)
            available = [p for p in self._proxies.values() if p.status == "available"]
            if not available:
                return None
            p = random.choice(available)
            p.status = "in_use"
            p.held_by = uuid.uuid4().hex  # 持有标记，MVP 不校验
            p.acquired_at = datetime.now()
            return replace(p)

    def release(self, proxy: ProxyInfo | str) -> None:
        pid = proxy.proxy_id if isinstance(proxy, ProxyInfo) else proxy
        with self._lock:
            p = self._proxies.get(pid)
            if p is None:
                logger.warning("release: unknown proxy id %r, ignored", pid)
                return
            if p.status == "available":
                logger.warning("release: proxy %r already available, no-op", pid)
                return
            p.status = "available"
            p.held_by = None
            p.acquired_at = None
            p.usage_count += 1

    def list_proxies(self) -> list[ProxyInfo]:
        with self._lock:
            return [replace(p) for p in self._proxies.values()]

    def stats(self) -> PoolStats:
        with self._lock:
            total = len(self._proxies)
            in_use = sum(1 for p in self._proxies.values() if p.status == "in_use")
            return PoolStats(
                total=total,
                available=total - in_use,
                in_use=in_use,
                total_usage_count=sum(p.usage_count for p in self._proxies.values()),
            )
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_manager.py -q`
Expected: PASS (12 passed)

- [ ] **Step 5: Commit**

```bash
git add src/clash_proxy_pool/manager.py tests/test_manager.py
git commit -m "feat: thread-safe proxy pool state machine"
```

---

### Task 6: mihomo 二进制与进程生命周期（mihomo.py 下半部分）

**Files:**
- Modify: `src/clash_proxy_pool/mihomo.py`（追加 import、常量与 `MihomoController`、`ensure_mihomo_bin`）
- Create: `tests/test_mihomo_ctrl.py`

**Interfaces:**
- Consumes: `MihomoPlan`（Task 4）、`MihomoError`（Task 2）、`yaml`
- Produces:
  - `CACHE_DIR: Path` — `$XDG_CACHE_HOME/clash-proxy-pool` 或 `~/.cache/clash-proxy-pool`
  - `ensure_mihomo_bin(explicit: Path | None = None) -> Path` — 显式路径校验存在；否则按平台从 GitHub Releases 下载/复用缓存
  - `MihomoController.create(plan: MihomoPlan, bin_path: Path, pool_id: str) -> MihomoController`
  - `start(timeout: float = 30.0) -> None`、`stop() -> None`、`is_alive() -> bool`、`log_tail() -> str`

- [ ] **Step 1: 写失败测试**

`tests/test_mihomo_ctrl.py`:
```python
import platform
import subprocess
from pathlib import Path

import pytest

from clash_proxy_pool.config import MihomoError
from clash_proxy_pool.mihomo import CACHE_DIR, MihomoController, ensure_mihomo_bin


def make_controller(tmp_path: Path, ports=(7891,)) -> MihomoController:
    plan_config = {
        "mode": "rule",
        "listeners": [
            {"name": "0-A", "type": "mixed", "port": p, "listen": "127.0.0.1", "proxy": "0-A"} for p in ports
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
    monkeypatch.setattr("clash_proxy_pool.mihomo.CACHE_DIR", tmp_path)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    monkeypatch.setattr("os.access", lambda p, m: True)
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(b"\x7fELFfake-binary")  # 非 gzip，通过缓存有效性检查

    def boom(*a, **k):
        raise AssertionError("must not hit the network when cached")

    monkeypatch.setattr("requests.get", boom)
    assert ensure_mihomo_bin() == cached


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


def test_ensure_bin_unsupported_platform(tmp_path, monkeypatch):
    monkeypatch.setattr("clash_proxy_pool.mihomo.CACHE_DIR", tmp_path)
    monkeypatch.setattr("platform.system", lambda: "Windows")
    with pytest.raises(MihomoError, match="unsupported platform"):
        ensure_mihomo_bin()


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
        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd="mihomo", timeout=timeout)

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
    assert "proxy: 0-A" in cfg
```

注意 FakeProc 的 `returncode` 应是**属性**不是方法（`Popen.returncode` 是属性）；`_port_open` 返回 `False` 时 `start(timeout=0.5)` 会在 0.5s 后抛错——为了测试不慢，把 `start` 的 sleep 间隔设为 0.05s（见 Step 3）。以上测试若细节不符以"能正确验证行为"为准微调。

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_mihomo_ctrl.py -q`
Expected: FAIL — `AttributeError: module 'clash_proxy_pool.mihomo' has no attribute 'MihomoController'`

- [ ] **Step 3: 实现（追加到 mihomo.py）**

```python
import gzip
import zlib
import logging
import os
import platform
import shutil
import socket
import subprocess
import time
from pathlib import Path

import requests
import yaml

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
    except (gzip.BadGzipFile, EOFError, zlib.error):
        tmp.unlink(missing_ok=True)
        raise MihomoError(f"downloaded asset {asset_name} is not a valid gzip file")
    tmp.write_bytes(payload)
    tmp.chmod(0o755)
    os.replace(tmp, bin_path)
    logger.info("downloaded mihomo %s to %s", tag, bin_path)
    return bin_path
```

**勘误（2026-08-15 最终审查）**：上列蓝图的 API 请求段与下载段需整体包一层 `except Exception → MihomoError(...)`（附手动下载地址与 `mihomo_bin` 参数提示，`raise ... from exc`），否则 `ConnectionError`/`Timeout`/`HTTPError`/`JSONDecodeError` 会裸穿出 `ProxyPool.__init__` 与 CLI（CLI 只捕获 `ProxyPoolError`）。具体 handler 用 `except MihomoError: raise` 保序放在最前；下载段通用 handler 内清理半写 tmp。另：config.yaml 写入后 `chmod 0o600`、workdir `chmod 0o700`（含订阅凭据）。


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
```

（`MihomoPlan` 在 Task 4 已定义于同一文件——`create` 的类型注解 `"MihomoPlan"` 字符串形式即可。`logger`/`requests`/`yaml` 等 import 放在文件顶部与 Task 4 的 import 合并。）

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_mihomo_ctrl.py -q`
Expected: PASS (11 passed)

- [ ] **Step 5: Commit**

```bash
git add src/clash_proxy_pool/mihomo.py tests/test_mihomo_ctrl.py
git commit -m "feat: mihomo binary download and process lifecycle"
```

---

### Task 7: ProxyPool 门面（pool.py）

**Files:**
- Create: `src/clash_proxy_pool/pool.py`
- Create: `tests/test_pool.py`

**Interfaces:**
- Consumes: 全部上游模块
- Produces:
  - `ProxyPool(config: PoolConfig, fetcher: SubscriptionFetcher | None = None)`
  - `acquire(shared: bool = False) -> ProxyInfo | None`（mihomo 已死 → 抛 `MihomoError`）
  - `release(proxy) -> None`、`list_proxies() -> list[ProxyInfo]`、`stats() -> PoolStats`、`is_alive() -> bool`
  - `close() -> None`（幂等）、`__enter__`/`__exit__`
  - 模块级注册表：同进程第二个实例抛 `PoolAlreadyExistsError`

- [ ] **Step 1: 写失败测试**

`tests/test_pool.py`:
```python
import pytest

from clash_proxy_pool.config import (
    MihomoError,
    PoolAlreadyExistsError,
    PoolClosedError,
    PoolConfig,
    SubscriptionError,
)
from clash_proxy_pool.fetcher import FetchedNode
from clash_proxy_pool.pool import ProxyPool

NODE = {"name": "A", "type": "ss", "server": "1.1.1.1", "port": 8388}


class FakeController:
    def __init__(self, alive=True):
        self.alive = alive
        self.stopped = False

    def is_alive(self):
        return self.alive

    def stop(self):
        self.stopped = True


def make_pool(monkeypatch, sub_nodes=None, alive=True, plan_proxies=None, config=None):
    from clash_proxy_pool.mihomo import MihomoPlan

    if sub_nodes is None:
        sub_nodes = [NODE]
    plan = MihomoPlan(
        config={},
        proxies=plan_proxies if plan_proxies is not None else [
            type("P", (), {"proxy_id": "0-A", "name": "A", "address": "127.0.0.1:7891",
                           "url": "http://127.0.0.1:7891", "real_ip": None, "status": "available",
                           "usage_count": 0, "held_by": None, "acquired_at": None})()
        ],
        ports=[7891],
        host="127.0.0.1",
    )
    monkeypatch.setattr("clash_proxy_pool.pool.ensure_mihomo_bin", lambda explicit=None: None)
    monkeypatch.setattr("clash_proxy_pool.pool.build_mihomo_plan", lambda *a, **k: plan)
    monkeypatch.setattr("clash_proxy_pool.pool.MihomoController.create",
                        lambda plan, bin_path, pool_id: FakeController(alive=alive))
    monkeypatch.setattr("clash_proxy_pool.pool.SubscriptionFetcher", lambda *a, **k: DummyFetcher(sub_nodes))
    return ProxyPool(config or PoolConfig(sub_urls=["https://example.com/sub"]))


class DummyFetcher:
    def __init__(self, sub_nodes):
        self.sub_nodes = sub_nodes

    def fetch(self, url):
        if self.sub_nodes is None:
            raise RuntimeError("fetch failed")
        return [FetchedNode(name=n["name"], raw=n) for n in self.sub_nodes]


def test_acquire_release_roundtrip(monkeypatch):
    pool = make_pool(monkeypatch)
    p = pool.acquire()
    assert p is not None
    assert p.url == "http://127.0.0.1:7891"
    pool.release(p)
    assert pool.stats().total_usage_count == 1


def test_acquire_shared(monkeypatch):
    pool = make_pool(monkeypatch)
    assert pool.acquire(shared=True) is not None


def test_acquire_after_close_raises(monkeypatch):
    pool = make_pool(monkeypatch)
    pool.close()
    with pytest.raises(PoolClosedError):
        pool.acquire()
    with pytest.raises(PoolClosedError):
        pool.release("0-A")


def test_close_is_idempotent(monkeypatch):
    pool = make_pool(monkeypatch)
    pool.close()
    pool.close()  # 不抛


def test_mihomo_dead_raises_on_acquire(monkeypatch):
    pool = make_pool(monkeypatch, alive=False)
    with pytest.raises(MihomoError, match="exited"):
        pool.acquire()


def test_all_subscriptions_failed_raises(monkeypatch):
    pool = make_pool(monkeypatch, sub_nodes=None)  # fetch 抛异常 → 全部失败
    # make_pool 里 ProxyPool 构造即抛，这里需要 try/except 获取池
    # 见下方实现说明：改用 helper 直接捕获
    with pytest.raises(SubscriptionError):
        make_pool(monkeypatch, sub_nodes=("boom",))


def test_second_pool_in_process_raises(monkeypatch):
    pool = make_pool(monkeypatch)
    with pytest.raises(PoolAlreadyExistsError):
        make_pool(monkeypatch)
    pool.close()


def test_context_manager_closes(monkeypatch):
    with make_pool(monkeypatch) as pool:
        assert pool.stats().total == 1
    with pytest.raises(PoolClosedError):
        pool.acquire()


def test_stats_reports_failed_subscriptions(monkeypatch):
    pool = make_pool(monkeypatch)
    assert pool.stats().failed_subscriptions == 0
```

`test_all_subscriptions_failed_raises` 的语义：`DummyFetcher(sub_nodes="boom")` 时 fetch 抛 RuntimeError → 池构造时所有订阅失败 → 抛 `SubscriptionError`。`make_pool` 中 `sub_nodes=None` 分支与 `"boom"` 分支合并为：`fetch` 对非列表输入抛异常即可。

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_pool.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'clash_proxy_pool.pool'`

- [ ] **Step 3: 实现 pool.py**

```python
"""Public facade: ProxyPool wires fetcher, plan builder, controller, and manager."""

from __future__ import annotations

import logging
import threading
import uuid
from pathlib import Path

from .config import (
    MihomoError,
    PoolAlreadyExistsError,
    PoolClosedError,
    PoolConfig,
    ProxyInfo,
    PoolStats,
    SubscriptionError,
)
from .fetcher import FetchedNode, SubscriptionFetcher
from .manager import PoolManager
from .mihomo import MihomoController, build_mihomo_plan, ensure_mihomo_bin

logger = logging.getLogger(__name__)

_active_pools: set[str] = set()
_registry_lock = threading.Lock()


def _acquire_pool_slot(pool_id: str) -> None:
    with _registry_lock:
        if _active_pools:
            raise PoolAlreadyExistsError("only one ProxyPool instance per process is allowed")
        _active_pools.add(pool_id)


def _release_pool_slot(pool_id: str) -> None:
    with _registry_lock:
        _active_pools.discard(pool_id)


class ProxyPool:
    """Thread-safe proxy pool backed by a single mihomo child process."""

    def __init__(self, config: PoolConfig, fetcher: SubscriptionFetcher | None = None):
        self._config = config
        self._closed = False
        self._pool_id = uuid.uuid4().hex[:8]
        _acquire_pool_slot(self._pool_id)
        try:
            self._failed_subs = 0
            subs: list[list[FetchedNode]] = []
            fetcher = fetcher or SubscriptionFetcher()
            for url in config.sub_urls:
                try:
                    subs.append(fetcher.fetch(url))
                except Exception as e:  # noqa: BLE001 - one bad subscription must not kill the pool
                    self._failed_subs += 1
                    logger.warning("subscription %s failed: %s", url, e)
            if not subs:
                raise SubscriptionError(f"all {len(config.sub_urls)} subscriptions failed")

            bin_path = ensure_mihomo_bin(config.mihomo_bin)
            plan = build_mihomo_plan(subs, config.listen_host, config.listen_port_start, config.max_ips)
            if not plan.proxies:
                raise SubscriptionError("no usable proxies found in subscriptions")
            self._controller = MihomoController.create(plan, bin_path, self._pool_id)
            self._controller.start()
            self._manager = PoolManager(plan.proxies)
        except BaseException:
            _release_pool_slot(self._pool_id)
            raise

    def acquire(self, shared: bool = False) -> ProxyInfo | None:
        self._ensure_open()
        if not self._controller.is_alive():
            raise MihomoError("mihomo process exited unexpectedly")
        return self._manager.acquire(shared=shared)

    def release(self, proxy: ProxyInfo | str) -> None:
        self._ensure_open()
        self._manager.release(proxy)

    def list_proxies(self) -> list[ProxyInfo]:
        self._ensure_open()
        return self._manager.list_proxies()

    def stats(self) -> PoolStats:
        self._ensure_open()
        s = self._manager.stats()
        s.failed_subscriptions = self._failed_subs
        return s

    def is_alive(self) -> bool:
        return not self._closed and self._controller.is_alive()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._controller.stop()
        finally:
            _release_pool_slot(self._pool_id)

    def _ensure_open(self) -> None:
        if self._closed:
            raise PoolClosedError("pool is closed")

    def __enter__(self) -> "ProxyPool":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
```

（决策：订阅解析后**一个可用节点都没有**时抛 `SubscriptionError("no usable proxies found")`——规格未覆盖此场景，按 fail-fast 处理。）

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_pool.py -q`
Expected: PASS（10 passed）

- [ ] **Step 5: Commit**

```bash
git add src/clash_proxy_pool/pool.py tests/test_pool.py
git commit -m "feat: ProxyPool facade wiring fetcher, controller, and manager"
```

---

### Task 8: CLI、公共导出、README、打包验证

**Files:**
- Create: `src/clash_proxy_pool/cli.py`
- Create: `tests/test_cli.py`
- Create: `README.md`（替换 Task 1 的空占位）
- Modify: `src/clash_proxy_pool/__init__.py`（补公共导出）

**Interfaces:**
- Consumes: `ProxyPool`、`PoolConfig`、异常（Task 7/2）
- Produces:
  - CLI 入口 `clash-proxy-pool`：`--url`(可重复,必填)、`--max-ips`(默认10)、`--listen-host`(默认127.0.0.1)、`--port-start`(默认7891)、`--mihomo-bin`(可选)；启动后打印代理列表并阻塞等 Ctrl+C
  - `clash_proxy_pool.__init__` 导出 `ProxyPool`、`PoolConfig`、`ProxyInfo`、`PoolStats` 及各异常

- [ ] **Step 1: 写失败测试**

`tests/test_cli.py`:
```python
import pytest

from clash_proxy_pool import cli
from clash_proxy_pool.config import PoolConfig, ProxyInfo, SubscriptionError


class FakePool:
    def __init__(self, config):
        assert config.sub_urls == ["https://a.example/sub"]
        assert config.max_ips == 3

    def list_proxies(self):
        return [ProxyInfo(proxy_id="0-A", name="A", address="127.0.0.1:7891", url="http://127.0.0.1:7891")]

    def stats(self):
        from clash_proxy_pool.config import PoolStats
        return PoolStats(total=1)

    def close(self):
        pass


def test_cli_prints_proxies(monkeypatch, capsys):
    import threading

    monkeypatch.setattr(cli, "ProxyPool", FakePool)
    stop_after = threading.Timer(0.1, lambda: monkeypatch.setattr(cli, "_CLI_STOP", True))
    monkeypatch.setattr(cli, "_CLI_STOP", False)
    stop_after.start()
    try:
        assert cli.main(["--url", "https://a.example/sub", "--max-ips", "3"]) == 0
    finally:
        stop_after.cancel()
    out = capsys.readouterr().out
    assert "http://127.0.0.1:7891" in out
    assert "pool ready" in out


def test_cli_failure_returns_1(monkeypatch, capsys):
    class BoomPool:
        def __init__(self, config):
            raise SubscriptionError("boom")

    monkeypatch.setattr(cli, "ProxyPool", BoomPool)
    assert cli.main(["--url", "https://a.example/sub"]) == 1
    assert "boom" in capsys.readouterr().err


def test_cli_requires_url(monkeypatch):
    monkeypatch.setattr(cli, "ProxyPool", FakePool)
    with pytest.raises(SystemExit):
        cli.main([])
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_cli.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'clash_proxy_pool.cli'`

- [ ] **Step 3: 实现 cli.py**

```python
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
    args = parser.parse_args(argv)

    config = PoolConfig(
        sub_urls=args.urls,
        max_ips=args.max_ips,
        listen_host=args.listen_host,
        listen_port_start=args.port_start,
        mihomo_bin=Path(args.mihomo_bin) if args.mihomo_bin else None,
    )
    try:
        pool = ProxyPool(config)
    except ProxyPoolError as e:
        print(f"failed to start pool: {e}", file=sys.stderr)
        return 1

    print(f"pool ready: {pool.stats().total} proxies")
    for p in pool.list_proxies():
        print(f"  {p.url}  ({p.name})")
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
```

（测试里 `_CLI_STOP` 用 monkeypatch 置 True 来结束阻塞循环——实现与测试通过模块级全局变量配合。）

- [ ] **Step 4: 更新 __init__.py 公共导出**

```python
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
```

- [ ] **Step 5: 写 README.md**

```markdown
# clash-proxy-pool

基于 [Mihomo](https://github.com/MetaCubeX/mihomo) 的多节点 IP 代理池：一个 Clash 订阅 → 多个可同时使用的代理端口，供爬虫使用。

## 安装

```bash
pip install clash-proxy-pool
```

首次创建池时自动下载 mihomo 二进制（缓存于 `~/.cache/clash-proxy-pool/`）。

## 使用

```python
from clash_proxy_pool import PoolConfig, ProxyPool

pool = ProxyPool(PoolConfig(
    sub_urls=["https://example.com/sub1", "https://example.com/sub2"],
    max_ips=10,
))

# 独占获取：只返回当前未被占用的代理；无可用时返回 None
proxy = pool.acquire()
if proxy:
    print(proxy.url)          # http://127.0.0.1:7891
    print(proxy.name)         # 订阅中的节点名
    print(proxy.usage_count)  # 该代理累计归还次数

# 共享获取：任何代理都能拿（不占用）
proxy = pool.acquire(shared=True)

# 用完后归还（归还次数 +1）
pool.release(proxy)

# 统计与关闭
pool.stats()
pool.close()          # 停止 mihomo
```

`requests` 用法：

```python
import requests
proxy = pool.acquire()
resp = requests.get("https://httpbin.org/ip", proxies={"http": proxy.url, "https": proxy.url}, timeout=10)
```

## CLI（验证用）

```bash
clash-proxy-pool --url https://example.com/sub --max-ips 10
```

## 设计

单 mihomo 实例，每个代理一个 mixed 端口（HTTP+SOCKS5），`listeners` 的 `proxy` 字段钉扎固定节点。详见 `docs/superpowers/specs/2026-08-15-clash-proxy-pool-design.md`。

## 开发

```bash
uv sync
uv run pytest          # 单元测试（默认跳过集成测试）
uv run pytest -m integration   # 需要真实订阅（环境变量 CLASH_PROXY_POOL_SUB_URL）与真实 mihomo
```

## MVP 边界

异步获取、真实出口 IP 检测、健康检查/自动换节点、订阅自动刷新、多进程共享、持有超时回收、Windows 支持均未实现（见设计文档 §11）。
```

- [ ] **Step 6: 全量测试 + 安装验证**

```bash
uv run pytest -q
python -m build 2>/dev/null || uv build
```

Expected: 全绿（排除 integration）；`uv build` 产出 wheel。

验证 CLI 入口可用：

```bash
uv run clash-proxy-pool --help
```

Expected: 打印帮助且退出码 0。

- [ ] **Step 7: Commit**

```bash
git add src/clash_proxy_pool/__init__.py src/clash_proxy_pool/cli.py tests/test_cli.py README.md
git commit -m "feat: CLI, public exports, and README"
```

---

### Task 9: 集成测试（真实订阅 + 真实 mihomo，默认跳过）

**Files:**
- Create: `tests/test_integration.py`

**Interfaces:**
- Consumes: `ProxyPool`（Task 7）
- Produces: 手动/CI 验证闭环的集成测试（`@pytest.mark.integration`）

- [ ] **Step 1: 写集成测试**

`tests/test_integration.py`:
```python
import os

import pytest
import requests

from clash_proxy_pool import PoolConfig, ProxyPool

pytestmark = pytest.mark.integration

SUB_URL = os.environ.get("CLASH_PROXY_POOL_SUB_URL")


@pytest.mark.skipif(not SUB_URL, reason="CLASH_PROXY_POOL_SUB_URL not set")
def test_pool_end_to_end():
    with ProxyPool(PoolConfig(sub_urls=[SUB_URL], max_ips=3)) as pool:
        stats = pool.stats()
        assert stats.total >= 1
        assert stats.available == stats.total

        proxy = pool.acquire()
        assert proxy is not None
        assert proxy.url.startswith("http://127.0.0.1:")

        # 经代理访问出口 IP 校验服务，验证端口真的通了
        resp = requests.get(
            "https://api.ipify.org?format=json",
            proxies={"http": proxy.url, "https": proxy.url},
            timeout=15,
        )
        resp.raise_for_status()
        assert resp.json()["ip"]

        pool.release(proxy)
        assert pool.stats().total_usage_count == 1


@pytest.mark.skipif(not SUB_URL, reason="CLASH_PROXY_POOL_SUB_URL not set")
def test_pool_exclusive_exhaustion():
    with ProxyPool(PoolConfig(sub_urls=[SUB_URL], max_ips=2)) as pool:
        first = pool.acquire()
        second = pool.acquire()
        assert first is not None and second is not None
        assert first.proxy_id != second.proxy_id
        assert pool.acquire() is None  # 池已取空
```

- [ ] **Step 2: 运行确认默认跳过**

Run: `uv run pytest -q`
Expected: PASS（integration 标记的两个用例被 skip 收集，整体全绿）

- [ ] **Step 3: 手动验证（可选，需要真实订阅）**

```bash
CLASH_PROXY_POOL_SUB_URL="<你的订阅地址>" uv run pytest tests/test_integration.py -m integration -v
```

Expected: 2 passed（会自动下载 mihomo 二进制并真实建池、真实出站）。

- [ ] **Step 4: Commit**

```bash
git add tests/test_integration.py
git commit -m "test: end-to-end integration tests behind integration marker"
```

---

## 自审记录

- **规格覆盖**：§3 组件（fetcher/plan/controller/manager/facade）→ Task 3/4/6/5/7；§4 数据模型 → Task 2；§5 API → Task 7；§6 订阅/配置/进程/二进制 → Task 3/4/6；§8 错误处理 → Task 2 异常 + Task 7 门面行为；§9 测试 → Task 各 + Task 9；§10 结构/打包 → Task 1/8。
- **规格外补充（实施时确认）**：订阅全部解析后节点数为 0 → 抛 `SubscriptionError`（fail-fast）；`ProxyPool.is_alive()` 供 CLI 使用。
- **类型一致性**：`MihomoPlan(config/proxies/ports/host)` 在 Task 4 定义、Task 6 `create` 消费、Task 7 pool 消费，字段名一致；`acquire/release/list_proxies/stats` 签名在 Task 5 定义、Task 7 透传一致；`ProxyInfo` 字段全部通过 `dataclasses.replace` 复制，不破坏默认值。
