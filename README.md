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

单 mihomo 实例，每个代理一个 mixed 端口（HTTP+SOCKS5），每个 listener 用 `proxy` 字段（SpecialProxy）绑定固定节点，`MATCH,DIRECT` 兜底。详见 `docs/superpowers/specs/2026-08-15-clash-proxy-pool-design.md`。

## 开发

```bash
uv sync
uv run pytest          # 单元测试（默认跳过集成测试）
uv run pytest -m integration   # 需要真实订阅（环境变量 CLASH_PROXY_POOL_SUB_URL）与真实 mihomo
```

## MVP 边界

异步获取、真实出口 IP 检测、健康检查/自动换节点、订阅自动刷新、多进程共享、持有超时回收、Windows 支持均未实现（见设计文档 §11）。
