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


def test_set_real_ip_updates_proxy():
    pool = make_pool(1)
    pool.set_real_ip("0", "1.2.3.4")
    assert pool.list_proxies()[0].real_ip == "1.2.3.4"


def test_set_real_ip_unknown_id_is_noop():
    pool = make_pool(1)
    pool.set_real_ip("nope", "1.2.3.4")  # 不抛
    assert pool.list_proxies()[0].real_ip is None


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


# --- 按使用时间选取（最先使用的优先，未使用过的最优先） + exclude_urls ---


def test_acquire_picks_earliest_used_proxy():
    pool = make_pool(2)
    a = pool.acquire()  # 全部未用 → 取第一个 "0"
    b = pool.acquire()  # "0" 被占 → 只能取 "1"
    pool.release(a)
    pool.release(b)
    # "0" 最早被使用 → 再次获取时应优先给 "0"
    assert pool.acquire().proxy_id == "0"


def test_acquire_prefers_never_used_proxy():
    pool = make_pool(2)
    a = pool.acquire()  # 未用优先 → "0"
    pool.release(a)
    # "1" 从未被使用 → 优先于用过的 "0"
    assert pool.acquire().proxy_id == "1"


def test_acquire_excludes_urls():
    pool = make_pool(3)  # 地址 7900/7901/7902
    p = pool.acquire(exclude_urls={"127.0.0.1:7902"})
    assert p is not None
    assert p.address not in {"127.0.0.1:7902"}


def test_acquire_exclude_all_returns_none():
    pool = make_pool(2)
    # 全部被排除 → None
    assert pool.acquire(exclude_urls={"127.0.0.1:7900", "127.0.0.1:7901"}) is None


def test_acquire_shared_excludes_urls():
    pool = make_pool(1)
    pool.acquire()  # 独占占用唯一代理
    # shared 同样要尊重 exclude_urls（旧实现会无视排除返回代理）
    assert pool.acquire(shared=True, exclude_urls={"127.0.0.1:7900"}) is None


def test_mark_down_excludes_from_acquire():
    pool = make_pool(2)
    pool.mark_down("0")
    assert pool.stats().down == 1
    assert pool.stats().available == 1
    got = {pool.acquire().proxy_id for _ in range(1)}
    assert "0" not in got  # down 的代理不会再被独占获取


def test_mark_down_only_acts_on_available():
    pool = make_pool(1)
    p = pool.acquire()  # 现在是 in_use
    pool.mark_down(p.proxy_id)  # no-op
    assert pool.stats().in_use == 1
    assert pool.stats().down == 0
    pool.mark_down("nope")  # 未知 id no-op，不抛
    pool.release(p)  # 回到 available，mark_down 才生效
    pool.mark_down("0")
    pool.mark_down("0")  # 已 down 再 mark_down 幂等
    assert pool.stats().down == 1


def test_mark_up_restores_available():
    pool = make_pool(1)
    pool.mark_down("0")
    pool.mark_up("0")
    assert pool.stats().down == 0
    assert pool.stats().available == 1
    assert pool.acquire() is not None
    pool.release("0")  # 回到 available，mark_up 才 no-op
    pool.mark_up("0")  # available 再 mark_up no-op
    pool.mark_up("nope")  # 未知 id no-op
    assert pool.stats().available == 1


def test_stats_down_counts():
    pool = make_pool(3)
    pool.mark_down("0")
    pool.mark_down("1")
    assert pool.stats().down == 2
