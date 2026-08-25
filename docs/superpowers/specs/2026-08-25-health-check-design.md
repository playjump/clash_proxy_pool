# 代理健康状态检查（Health Check）设计

日期：2026-08-25
状态：待评审
依赖：[2026-08-15-clash-proxy-pool-design.md](./2026-08-15-clash-proxy-pool-design.md)（MVP 设计）

## 1. 背景与目标

爬虫 acquire 代理时可能拿到已失效的节点：节点商限速、IP 被封、节点下线等。
目标：后台周期性检查每个代理的真实可用性，**连续失败标记 down 并从 acquire 排除，
恢复后自动重新加入**，无需重建池或重拉订阅。

非目标（本轮不做）：

- 不按延迟排序/选优（保持"最先使用优先"的分配策略）
- 不主动检查 in_use 代理（不打扰正在使用的调用者）
- 不引入 mihomo external-controller API
- 不自动移除节点（down 是临时状态，检查到恢复即回 available）

## 2. 检查方式：方案 A —— 经 listener 的 HTTP 204 探活（双目标并发）

对每个代理的 listener URL **并发**发起两个探测请求：

- `http://www.gstatic.com/generate_204` —— Google 探活端点（Chrome/mihomo 同款），
  验证境外出口
- `http://connect.rom.miui.com/generate_204` —— 小米网络检测端点（国内托管），
  验证国内出口

**先到 2xx 者胜**：任一目标返回 2xx 即健康，另一路结果丢弃。不做出口国内外判别，
境外出口节点走 gstatic、国内出口节点走 miui，两种都能覆盖。

理由：

- 池内每个 listener 通过 SpecialProxy 固定到单一节点（与 `probe_real_ip` 同一机制），
  经 listener 的请求验证的是**真实出网能力**——mihomo 进程、节点配置、节点出口一次测完
- 两个端点都是专为高频自动化探活设计的（Chrome/mihomo 默认探活、小米手机网络检测），
  无鉴权无风控；流量从节点出口出去，请求来源 IP 是节点而非池主机
- 已实测：gstatic 204 @ 0.15s（本机经代理）、miui 204 @ 0.07s（国内直连）
- 探测目标列表可配置（见 §5）

### 并发与取消语义（requests 的尽力而为取消）

- 每个代理的探测用 `ThreadPoolExecutor(len(targets))` 同时发起全部目标请求，
  `wait(FIRST_COMPLETED)` 取首个 2xx
- 胜出后其余 future 立即 `cancel()`：尚未真正发出的请求被取消；
  已在飞行中的请求无法从外部掐断 TCP（requests 语义），会自行运行至
  `health_check_timeout`（默认 5s）后被回收，结果丢弃
- 被丢弃的请求不影响本轮判定；代价是每轮至多一个界内后台线程多活 ≤5s，可接受

## 3. 架构

```
ProxyPool (pool.py)
 ├─ PoolManager (manager.py)        # 状态机，已有线程安全锁
 │    ├─ status: available / in_use / down   ← 新增 down
 │    ├─ mark_down(proxy_id) / mark_up(proxy_id)   ← 新增
 │    └─ stats() 增加 down 计数            ← 新增
 ├─ HealthChecker (health.py)       # 新增模块
 │    └─ daemon 线程，轮询循环，调用 PoolManager 方法
 └─ probe.py                        # 抽取公共请求 helper 供 health 复用
```

### 新模块 `health.py`

```python
class HealthChecker:
    def __init__(self, manager: PoolManager, is_mihomo_alive: Callable[[], bool],
                 config: PoolConfig): ...
    def start(self) -> None        # 启动 daemon 线程
    def stop(self) -> None         # 置停止事件并 join（最多等一轮超时上限）
```

轮询循环（单线程，无额外锁）：

```
每轮：
  1. is_mihomo_alive() 为假 → 本轮直接跳过（日志告警），不标记任何代理
  2. 取 status ∈ {available, down} 的代理快照（manager.list_proxies()）
  3. 并发限 max_concurrency，对每个代理并发探测全部目标（§2 的并发/取消语义）：
     任一目标 2xx → 本轮成功；全部失败 → 本轮失败
  4. 结果记入本检查器的连续失败计数（down 代理与 available 分开判断恢复/降级）：
     - available 且本轮失败 → 计数 +1；达到 max_failures → manager.mark_down(proxy_id)
     - down 且本轮成功 → manager.mark_up(proxy_id)（1 次即恢复），计数清零
     - 成功 → 计数清零
  5. 等待 interval 进入下一轮
```

### 与 probe.py 的复用

`probe.py` 中"经指定代理 URL 发 HTTP 请求"的部分抽取为公共 helper
（如 `request_through_proxy(url, proxy_url, timeout) -> requests.Response | None`），
`probe_real_ip` 与 `HealthChecker` 共用。`probe_real_ip` 的多服务切换逻辑保持不变；
HealthChecker 的"并发多目标先到者胜"逻辑（`probe_any(proxy_url, targets, timeout) -> bool`）
独立于 probe_real_ip 的顺序切换逻辑。

## 4. 状态机与判定规则

状态流转：

```
                acquire (独占)
 available ────────────────────────► in_use
     ▲                                  │
     │  release                         ▼
     └──────────────────────────────────┘   （in_use 不参与检查）

 available ── 连续 max_failures 轮探测失败 ──► down
     ▲                                          │
     └── 探测成功 1 次（复查通过） ────────────────┘
```

判定规则：

- **降级**：连续 `max_failures`（默认 2）轮探测失败才标 down —— 防抖动。
  单次失败可能来自瞬时网络抖动（如本机 LAN 代理偶发拒连的既有怪癖），不立即降级
- **恢复**：探测成功 1 次即标回 available —— 快速回补可用代理
- **范围**：只探测 available 与 down 的代理；in_use 不探测（不打扰在用调用者；
  in_use 期间坏掉的代理 release 回 available 后由下一轮兜底降级）
- **mark_down / mark_up 幂等**：对非目标状态的调用是 no-op（mark_down 只作用于
  available，mark_up 只作用于 down），线程安全（复用 PoolManager 锁）

## 5. 配置（`PoolConfig` 新增字段）

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `health_check` | bool | `False` | 总开关，默认关闭（行为不变），显式开启 |
| `health_check_interval` | float | `30.0` | 轮询间隔（秒） |
| `health_check_timeout` | float | `5.0` | 单请求超时（秒） |
| `health_check_concurrency` | int | `8` | 单轮并发探测上限 |
| `health_check_targets` | list[str] | `["http://www.gstatic.com/generate_204", "http://connect.rom.miui.com/generate_204"]` | 并发探测目标列表，先到 2xx 者胜 |
| `health_check_max_failures` | int | `2` | 连续失败多少次标 down |

## 6. 公开 API 变化

- `ProxyPool`：无新增公开方法；`close()` 内部停止 HealthChecker 线程
- `PoolManager`：新增 `mark_down(proxy_id)` / `mark_up(proxy_id)`
- `PoolStats`：新增字段 `down: int = 0`
- `ProxyInfo.status`：取值新增 `"down"`（字符串，不新增枚举）
- CLI `pool list`（cli.py）：状态行追加 `status=down` 标记（available/in_use 不显示，保持现状）

## 7. 生命周期与错误处理

- **启动**：`ProxyPool.__init__` 末尾，若 `config.health_check` 为真则创建并
  `start()` HealthChecker（与 `probe_real_ip` 的后台线程同一模式）
- **关闭**：`close()` 置停止事件 → join 线程（最多等待 `timeout × 1` 的当前请求完成）
- **mihomo 崩溃**：每轮开始先查 `is_mihomo_alive()`；进程已死则跳过本轮并告警，
  绝不把全池误标 down（`acquire()` 本来就会抛 `MihomoError`）
- **请求异常**：超时、连接拒绝、非 2xx、HTTP 层异常一律计为本轮失败；
  探测函数绝不抛出，异常在 HealthChecker 内捕获
- **配置关闭时**：不创建线程，行为与现状完全一致

## 8. 测试计划（TDD）

health.py（用本地假 HTTP 服务器，可返回 204 / 500 / 挂起）：

- available 代理探测成功 → 保持 available，计数清零
- 双目标先到者胜：一端返回 204 即通过，另一端（挂起）被取消、结果丢弃
- 两端都失败 → 计本轮失败；连续 2 轮 → mark_down；随后 `acquire()` 返回 None（被排除）
- down 代理探测成功 1 次 → 恢复 available，`acquire()` 可取到
- 1 次失败不降级（防抖），计数在成功后清零
- mihomo 进程死 → 本轮跳过，无任何状态变化
- in_use 代理不参与探测（不被打扰、不被降级）
- 并发上限生效（假服务器记录同时活跃连接数）
- 配置单目标列表（1 个元素）时退化为单目标探测，行为不变

manager.py：

- `mark_down`/`mark_up` 状态流转与幂等（no-op 分支）
- `stats().down` 计数正确
- `acquire()` 对 down 代理天然排除（现有 available 过滤逻辑）

pool.py / cli.py：

- `health_check=False`（默认）不创建检查线程
- `health_check=True` 创建线程，`close()` 后线程退出
- CLI list 显示 down 状态

## 9. 依赖与风险

- **探测流量成本**：每代理每轮最多 2 个 204 请求（双目标并发），默认 30s/轮，
  对节点商无感
- **双目标覆盖**：gstatic 覆盖境外出口、miui 覆盖国内出口，节点最终出口在国内/国外
  均不会误判；仅当两种端点都不可达（如出口网络同时屏蔽 Google 与国内直连的极端情况）
  才判 down，此时该节点对本池用途也基本不可用，接受该偏差
- **尽力而为取消**：飞行中的请求会自行运行至超时（≤5s）后回收，每轮至多一个
  界内后台线程多存活 ≤5s，有界且不影响判定
- **LAN Clash 怪癖**（本机环境代理偶发拒连）：探测请求显式传 `proxies` 参数
  覆盖环境代理（沿用 probe.py 已有做法），探测流量只走池内 listener
