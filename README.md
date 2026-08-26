# clash-proxy-pool

基于 [Mihomo](https://github.com/MetaCubeX/mihomo) 的多节点 IP 代理池：一个 Clash 订阅 → 多个可同时使用的代理端口，供爬虫使用。

## 安装

包尚未发布到 PyPI，需通过 git 安装（仓库：`github.com/playjump/clash_proxy_pool`）。

**pip：**

```bash
pip install git+https://github.com/playjump/clash_proxy_pool.git
```

**uv：**

在项目里作为依赖添加：

```bash
uv add git+https://github.com/playjump/clash_proxy_pool.git
```

在虚拟环境中安装：

```bash
uv pip install git+https://github.com/playjump/clash_proxy_pool.git
```

作为 CLI 工具全局安装（提供 `clash-proxy-pool` 命令）：

```bash
uv tool install git+https://github.com/playjump/clash_proxy_pool.git
```

锁定到指定提交或分支：在仓库 URL 后加 `@<commit|branch>`，如
`git+https://github.com/playjump/clash_proxy_pool.git@main`。

首次创建池时自动下载 mihomo 二进制（缓存于 `~/.cache/clash-proxy-pool/`）。

## 使用

```python
from clash_proxy_pool import PoolConfig, ProxyPool

pool = ProxyPool(PoolConfig(
    sub_urls=["https://example.com/sub1", "https://example.com/sub2"],
    max_ips=10,
))

# 独占获取：只返回当前未被占用的代理；优先给最早被使用的（未用过的最优先）；无可用时返回 None
proxy = pool.acquire()
if proxy:
    print(proxy.url)          # http://127.0.0.1:7891
    print(proxy.name)         # 订阅中的节点名
    print(proxy.usage_count)  # 该代理累计归还次数

# 共享获取：任何代理都能拿（不占用）
proxy = pool.acquire(shared=True)

# 排除指定地址（如刚失效的代理），set 内是 ProxyInfo.address
proxy = pool.acquire(exclude_urls={"127.0.0.1:7892"})

# 用完后归还（归还次数 +1）
pool.release(proxy)

# 统计与关闭
pool.stats()
pool.close()          # 停止 mihomo
```

### 返回值详情

`acquire()` 与 `list_proxies()` 都返回 `ProxyInfo` 对象（可 `from clash_proxy_pool import ProxyInfo`）。
每次调用返回的是**副本**，修改返回值不影响池内状态。字段：

| 字段 | 类型 | 含义 |
|------|------|------|
| `proxy_id` | `str` | 池内唯一 ID |
| `name` | `str` | 订阅中的节点名 |
| `address` | `str` | `host:port`，也是 `acquire(exclude_urls=...)` 的排除键 |
| `url` | `str` | 完整代理地址（mixed HTTP+SOCKS5），如 `http://127.0.0.1:7891` |
| `real_ip` | `str \| None` | 真实出口 IP；未启用探测或探测未完成时为 `None` |
| `status` | `str` | `available` / `in_use` / `down`，见下表 |
| `usage_count` | `int` | 累计归还次数（每次 `release` +1） |
| `held_by` | `str \| None` | 持有标记（uuid hex），仅 `in_use` 时有值 |
| `acquired_at` | `datetime \| None` | 最近一次被获取的时间；归还后保留为"上次使用时间" |

`status` 取值：

| 值 | 含义 |
|----|------|
| `available` | 空闲，独占获取可选中 |
| `in_use` | 被独占获取占用，健康检查跳过；`release` 后回到 `available` |
| `down` | 健康检查连续失败被标记，独占获取不返回；探测通过后自动恢复 |

**`acquire` 语义：**

- **独占（默认）**：只在 `status == "available"` 中挑选，成功后标记为 `in_use` 并写入 `held_by`、`acquired_at`；无可用代理（含全部被排除）返回 `None`。
- **共享（`shared=True`）**：任意状态（含 `in_use`/`down`）都能拿，不占用、不改状态。
- `exclude_urls`：排除指定 `address` 的集合（如刚失效的代理）。
- 挑选规则：独占与共享都优先返回最早被使用的（`acquired_at` 最小，从未被用过的优先）。
- 池已关闭时抛 `PoolClosedError`；mihomo 进程异常退出时抛 `MihomoError`。

**`list_proxies` 语义：**

返回全部代理（`available`/`in_use`/`down` 都在内）的副本列表；配合 `stats()` 看池概览。
池已关闭时抛 `PoolClosedError`。

### 真实出口 IP 探测

创建池时传 `probe_real_ip=True` 即在后台探测每个节点的真实出口 IP（按序请求
`api.ipify.org` → `api.ip.sb` → `icanhazip.com` → `ipinfo.io`，失败自动切换下一个），
结果写入 `proxy.real_ip`；探测失败不阻塞池，`real_ip` 保持 `None`。

```python
import asyncio

pool = ProxyPool(PoolConfig(sub_urls=["https://example.com/sub"]), probe_real_ip=True)

# 事件：全部探测完成后置位（未启用探测时立即置位）
pool.real_ips_ready.wait()

# 或异步等待：还有代理未探测完时挂起，全部完成后返回
asyncio.run(pool.wait_real_ips())

for p in pool.list_proxies():
    print(p.name, p.real_ip)
```

`requests` 用法：

```python
import requests
proxy = pool.acquire()
resp = requests.get("https://httpbin.org/ip", proxies={"http": proxy.url, "https": proxy.url}, timeout=10)
```

### 健康检查

后台周期性探测节点可用性：并发请求 gstatic（境外出口）与小米
`connect.rom.miui.com/generate_204`（国内出口）两个 204 端点，先到 2xx 者胜——
国内外出口都能覆盖。连续 2 轮失败标记 `status="down"` 并从 acquire 排除，
探测通过 1 次自动恢复。默认关闭：

```python
pool = ProxyPool(PoolConfig(sub_urls=["https://example.com/sub"], health_check=True))
```

可用配置：`health_check_interval`（默认 30s）、`health_check_timeout`（5s）、
`health_check_concurrency`（8）、`health_check_max_failures`（2）、
`health_check_targets`（探测目标列表）。

## CLI（验证用）

```bash
clash-proxy-pool --url https://example.com/sub --max-ips 10
clash-proxy-pool --url https://example.com/sub --probe-ip   # 启动时探测真实出口 IP 并打印
```

## 设计

单 mihomo 实例，每个代理一个 mixed 端口（HTTP+SOCKS5），每个 listener 用 `proxy` 字段（SpecialProxy）绑定固定节点，`MATCH,DIRECT` 兜底。详见 `docs/superpowers/specs/2026-08-15-clash-proxy-pool-design.md`。

## 开发

```bash
uv sync
uv run pytest          # 单元测试（默认跳过集成测试）
uv run pytest -m integration   # 需要真实订阅（环境变量 CLASH_PROXY_POOL_SUB_URL）与真实 mihomo
```

## MVP 边界

异步获取、健康检查/自动换节点、订阅自动刷新、多进程共享、持有超时回收、Windows 支持均未实现（见设计文档 §11）。
