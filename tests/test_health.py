from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from clash_proxy_pool import health

from fake_listener import BAD, HANG, OK, SLOW_OK, FakeListener


def test_probe_any_first_success_wins():
    l = FakeListener()
    try:
        # 一个挂起、一个立即 204：应快速返回 True，挂起目标被取消
        import time
        t0 = time.monotonic()
        ok = health.probe_any(l.url, [f"{l.url}{HANG}", f"{l.url}{OK}"], timeout=5.0)
        assert ok is True
        assert time.monotonic() - t0 < 1.0
    finally:
        l.close()


def test_probe_any_waits_for_slow_success_after_fast_failure():
    l = FakeListener()
    try:
        # 先完成的是失败，但要等慢的成功目标 → True
        ok = health.probe_any(l.url, [f"{l.url}{BAD}", f"{l.url}{SLOW_OK}"], timeout=5.0)
        assert ok is True
    finally:
        l.close()


def test_probe_any_all_fail_returns_false():
    l = FakeListener()
    try:
        assert health.probe_any(l.url, [f"{l.url}{BAD}", f"{l.url}{BAD}"], timeout=2.0) is False
    finally:
        l.close()


def test_probe_any_hang_respects_timeout():
    l = FakeListener()
    try:
        assert health.probe_any(l.url, [f"{l.url}{HANG}"], timeout=0.5) is False
    finally:
        l.close()


def test_probe_any_empty_targets_returns_false():
    assert health.probe_any("http://127.0.0.1:1", [], 1.0) is False
