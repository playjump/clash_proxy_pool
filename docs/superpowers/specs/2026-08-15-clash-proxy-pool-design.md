# Clash Proxy Pool 设计文档（MVP）

日期：2026-08-15
状态：已与用户逐节确认

## 1. 背景与目标

基于 Mihomo（Clash Meta 内核）构建 IP 代理池：输入一个或多个 Clash 订阅地址，池中代理节点**同时可用**（打破"一次只能用一节点"的 GUI 限制），供爬虫程序通过 Python API 按需获取代理地址。

- 支持 pip 安装，Python 直接调用
- 支持多个订阅地址（节点合并）
- 池内代理数量上限 `max_ips`，默认 10

## 2. 决策记录（已确认）

| 决策点 | 结论 |
|---|---|
| 多节点机制 | 单 mihomo 实例 + N 个 mixed 监听端口（`listeners` 数组，每端口经 `proxy` 字段（SpecialProxy）钉扎一个节点） |
| 依赖管理 | uv（pyproject.toml + 虚拟环境 + uv.lock） |
| 调用形态 | 纯 Python 库，进程内管理 mihomo 子进程；附轻量 CLI 供验证 |
| 代理协议 | mixed（同一端口同时支持 HTTP 和 SOCKS5）；返回 `http://127.0.0.1:<port>` |
| 获取语义 | 独占/共享 × 同步（异步 API 已砍，后续扩展） |
| 同步无可用 | 返回 `None`（不抛异常） |
| 使用次数 | `release()` 时 +1；两种模式通用；acquire 不计数 |
| 池容量 | 按订阅顺序取前 N 个节点激活，其余忽略 |
| 订阅刷新 | 启动时拉取一次；`refresh()` 占位后续开发 |
| mihomo 二进制 | 首次使用自动从 GitHub Releases 下载，缓存到 `~/.cache/clash-proxy-pool/` |
| 平台 | Linux x86_64/arm64 + macOS（MVP）；Windows 不支持 |

## 3. 架构

```
┌───────────────────────────────────────────────┐
│  爬虫进程: pool.acquire() → "http://127.0.0.1:7891"  │
└───────────────────┬───────────────────────────┘
                    │ 进程内
┌───────────────────▼───────────────────────────┐
│            clash_proxy_pool (库)              │
│  ┌─────────────────────────────────────────┐  │
│  │ ProxyPool (门面，唯一对外入口)            │  │
│  │   ├─ 构造: 拉订阅→建池→启动 mihomo        │  │
│  │   ├─ acquire / release / stats / close  │  │
│  │   └─ 持有 PoolManager + MihomoController│  │
│  └───────┬──────────────────────┬──────────┘  │
│  ┌───────▼────────┐  ┌──────────▼──────────┐  │
│  │ SubscriptionFetcher │  MihomoController │  │
│  │ 拉订阅→解析节点列表 │  │ 下二进制/生成配置/ │  │
│  │ (纯函数,易测)      │  │ 启停子进程/端口分配 │  │
│  └──────────────────┘  └────────────────────┘  │
│  ┌─────────────────────────────────────────┐  │
│  │ PoolManager (池状态机)                   │  │
│  │  代理状态/占用/等待队列/分配策略          │  │
│  └─────────────────────────────────────────┘  │
└───────────────────┬───────────────────────────┘
                    │ spawn
┌───────────────────▼───────────────────────────┐
│   mihomo 子进程 (单实例)                        │
│   7891→节点1  7892→节点2  …  7900→节点10        │
└───────────────────────────────────────────────┘
```

组件职责：
- **ProxyPool**：门面。构造、获取/归还、统计、关闭；模块级注册表防止同进程创建第二个池实例（端口冲突）。
- **SubscriptionFetcher**：拉取订阅、解码、解析出节点列表。纯逻辑，无 IO 副作用之外的状态，易测。
- **MihomoController**：mihomo 二进制下载（首次）、配置生成、子进程启停、就绪探测、端口分配。
- **PoolManager**：纯内存状态机。代理状态迁移、分配策略、使用计数。不依赖 mihomo（测试用 fake controller）。

## 4. 数据模型

```python
@dataclass
class PoolConfig:
    sub_urls: list[str]            # 订阅地址，支持多个
    max_ips: int = 10              # 池内激活节点数
    listen_host: str = "127.0.0.1"
    listen_port_start: int = 7891  # 端口从该值顺序分配
    mihomo_bin: Path | None = None # None = 自动下载/缓存

@dataclass
class ProxyInfo:
    proxy_id: str                  # 唯一 id（"<订阅序号>:<节点名>"，节点名重复时去重/加后缀）
    name: str                      # 订阅中的节点名
    address: str                   # "127.0.0.1:7891"
    url: str                       # "http://127.0.0.1:7891"（mixed 端口，给爬虫）
    real_ip: str | None = None     # 出口真实 IP，MVP 留空
    status: str = "available"      # available | in_use（disabled 预留）
    usage_count: int = 0           # 归还次数累计（release +1）
    held_by: str | None = None     # 独占时当前持有者 id（MVP 不校验，仅记录）
    acquired_at: datetime | None = None

@dataclass
class PoolStats:
    total: int                     # 池内代理总数
    available: int
    in_use: int
    total_usage_count: int         # 全部代理累计使用次数
    failed_subscriptions: int      # 拉取失败的订阅数
```

状态机：`available → in_use → available`。`DISABLED` 状态预留（健康检查后标记），MVP 不触发。

异常类型（`clash_proxy_pool.exceptions`）：
- `SubscriptionError`：全部订阅拉取失败
- `MihomoError`：mihomo 启动失败 / 就绪超时（附日志尾部）
- `PoolClosedError`：池关闭后调用 acquire/release
- `PoolAlreadyExistsError`：同进程重复创建池实例

## 5. 公开 API

```python
pool = ProxyPool(PoolConfig(sub_urls=[...], max_ips=10))

pool.acquire(shared=False, exclude_urls=None)  # 同步+独占：无可用 → None；exclude_urls 排除对应 address 的代理
pool.acquire(shared=True, exclude_urls=None)   # 同步+共享：任何代理都能拿（状态不变）
pool.release(proxy)                 # 接受 ProxyInfo 或 proxy_id；usage_count +1
pool.list_proxies() -> list[ProxyInfo]
pool.stats() -> PoolStats
pool.close()                        # 停止 mihomo、释放资源
# 支持 with 语句
```

语义细节：
- **release 宽松策略**：不做持有者校验；release 总是把代理标记为可用（幂等——对已 available 的代理 release 是 no-op 并告警记录）。爬虫崩溃不归还的场景下宽松优于严格。
- **shared acquire**：从全部代理中按使用时间挑最早被使用的（状态不变，未使用过的优先），可同时借给多个调用者；使用次数仍按 release 累计。
- **独占 acquire**：只从 available 集合按使用时间挑最早被使用的；标记 in_use、记录 held_by/acquired_at。
- **分配策略**：最先使用优先（`acquired_at` 最小者；`acquired_at` 在 release 时保留，作"上次使用时间"；未使用过视为最早）。封装在 `PoolManager.pick_by_usage_time` 内，后续可换。
- **exclude_urls**：排除集合内 `address` 的代理；独占模式下全部可用代理被排除 → None。
- 池已 close 后调用 → 抛 `PoolClosedError`。

## 6. mihomo 集成

### 订阅拉取（SubscriptionFetcher）

1. 对每个 `sub_urls` 发起 GET（requests，浏览器 UA 伪装，合理超时如 15s）
2. 响应体：base64 编码的 YAML（clash 订阅典型格式）或明文 YAML → 解码/解析
3. 提取 `proxies:` 列表（name/type/server/port/凭据字段原样保留，配置生成时透传）
4. 单个订阅失败 → 跳过并计入 `failed_subscriptions`；全部失败 → 抛 `SubscriptionError`

### 配置生成（MihomoController）

```yaml
mode: rule
log-level: warning
allow-lan: false
listeners:
  - name: 0-节点A
    type: mixed
    port: 7891
    listen: 127.0.0.1
    proxy: 0-节点A    # SpecialProxy：该端口流量直接路由到指定节点
  - name: 0-节点B
    type: mixed
    port: 7892
    # ...
proxies:
  - {name: 0-节点A, type: ss, server: ..., port: ..., ...}  # 订阅节点原样透传，取前 N 个
rules:
  - MATCH,DIRECT    # 兜底；listener 的 proxy 钉扎优先于规则
```

- 节点在配置中统一重命名为唯一名 `<订阅序号>-<原始节点名>`（重名时追加数字后缀），保证与 listener 一一对应；`ProxyInfo.name` 保留订阅中的原始节点名，`proxy_id` 即配置中的唯一节点名。
- 配置写入 `~/.cache/clash-proxy-pool/<pool-id>/config.yaml`（pool-id 按时间戳生成），便于排查。
- schema 已对照 MetaCubeX/mihomo Meta 分支源码核实（2026-08-15，mihomo ≥ 1.18）：监听器数组键为 `listeners`，每个 listener 必须带唯一 `name`（mihomo 按 name 键控、重名解析失败）；`INBOUND-PORT` 规则类型不存在（近似语义为 `IN-PORT`，匹配入站端口）。采用每 listener 的 `proxy` 字段（`SpecialProxy`）钉扎节点，rules 仅保留 `MATCH,DIRECT` 兜底。

### 进程生命周期

- 启动：`subprocess.Popen([mihomo_bin, "-d", <dir>, "-f", <config>])`；stdout/stderr 重定向到日志文件
- 就绪探测：循环 TCP connect 所有端口，30s 超时；失败抛 `MihomoError`（附日志尾部）
- mihomo 中途崩溃：`acquire()` 时 `poll()` 检测到 → 抛 `MihomoError`；MVP 不自动重启
- 关闭：`terminate()` → 3s 超时 → `kill()`

### 二进制下载

- 首次使用：按平台/架构从 mihomo GitHub Releases 下载对应 asset，校验文件名匹配，缓存到 `~/.cache/clash-proxy-pool/bin/`
- 下载失败 → 明确报错提示手动下载并可用 `mihomo_bin` 参数指定

## 7. 并发模型

- 全部状态由 `threading.Lock` 保护，API 为同步、线程安全
- MVP 无异步 API（`acquire_async` 已砍，后续按需扩展；扩展方案已定：`asyncio.to_thread` 包装，接口签名 `acquire_async(shared=False, timeout=None)`）
- 等待语义由调用方自行实现（轮询重试），池只保证 acquire 原子性与 None 语义

## 8. 错误处理汇总

| 场景 | 行为 |
|---|---|
| 单个订阅拉取失败 | 跳过 + 警告，计入 stats |
| 全部订阅失败 | 抛 `SubscriptionError` |
| 订阅节点数 < max_ips | 按实际数量建池，不报错 |
| mihomo 启动失败/就绪超时 | 抛 `MihomoError`（附日志尾部） |
| 池关闭后调用 | 抛 `PoolClosedError` |
| mihomo 中途崩溃 | acquire 时检测到，抛 `MihomoError` |
| 同进程重复建池 | 抛 `PoolAlreadyExistsError` |

## 9. 测试策略

- 单元测试（不依赖真实订阅和 mihomo 二进制）：
  - fetcher：base64 解码、YAML 解析、节点提取（fixture 订阅样本）
  - 配置生成：golden test 校验节点→端口→规则映射
  - PoolManager：纯内存状态机——独占/共享 acquire、归还计数、空池返回 None、release 幂等（controller 用 fake）
- 集成测试：`@pytest.mark.integration`，需真实订阅 + 真实 mihomo，默认跳过
- 运行方式：`uv run pytest`

## 10. 项目结构

```
clash-proxy-pool/
├── pyproject.toml        # deps: pyyaml, requests（最小化）；requires-python >= 3.10
├── uv.lock
├── README.md
├── src/clash_proxy_pool/
│   ├── __init__.py       # 导出 ProxyPool / PoolConfig / ProxyInfo
│   ├── pool.py           # ProxyPool 门面
│   ├── config.py         # 数据模型 + 异常
│   ├── fetcher.py        # SubscriptionFetcher
│   ├── mihomo.py         # MihomoController（下载/生成配置/启停）
│   └── manager.py        # PoolManager 状态机
└── tests/
    ├── test_fetcher.py
    ├── test_config_gen.py
    ├── test_manager.py
    └── test_integration.py  # @integration 标记
```

- 打包：`[project.scripts]` 入口 `clash-proxy-pool`；CLI 仅用于验证：启动池 → 打印代理列表 → 阻塞等 Ctrl+C → 清理退出
- 说明：库是进程内的，CLI 启动的服务其他进程无法共享——多进程共享是后续 HTTP 服务层的工作

## 11. MVP 边界（明确不做）

- `acquire_async`（后续扩展）
- 真实 IP 检测（`real_ip` 留空）
- 健康检查 / 失效节点标记 / 自动换节点
- 订阅自动刷新 / `refresh()`
- 多进程共享（HTTP 服务层）
- 持有超时自动回收
- Windows 平台

## 12. 后续演进（扩展点）

- `acquire_async`：`asyncio.to_thread` 包装，签名 `acquire_async(shared=False, timeout=None)`
- 健康检查 + 真实 IP 检测：出口 IP 探测（经代理访问外部接口），失败标记 DISABLED、从储备节点补位
- 订阅自动刷新：定期重拉 + mihomo 热重载（API `PUT /configs`）
- 多进程共享：在 ProxyPool 外交一层本地 HTTP 服务，接口不变
- 分配策略可配置：最少使用 / 轮询
