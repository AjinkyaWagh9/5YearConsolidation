"""Shared Kite historical-API limiter: never exceed the cap, even under a thread burst."""

import threading
import time

from finance_suite.core.ratelimit import RateLimiter, KITE_HISTORICAL


def _burst(limiter, n):
    starts, lock, go = [], threading.Lock(), threading.Event()

    def worker():
        go.wait()
        limiter.wait()
        with lock:
            starts.append(time.monotonic())

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    t0 = time.monotonic()
    go.set()
    for t in threads:
        t.join()
    return t0, sorted(starts)


def _max_in_window(starts, period):
    return max(sum(1 for s in starts if a <= s < a + period) for a in starts)


def test_burst_never_exceeds_cap():
    # 40 threads at once ~ 5YearHigh's SCAN_WORKERS; scaled-down period keeps the test fast
    limiter = RateLimiter(max_calls=3, period=0.2, margin=0.02)
    _, starts = _burst(limiter, 15)
    assert _max_in_window(starts, 0.2) <= 3


def test_throughput_matches_the_cap():
    limiter = RateLimiter(max_calls=3, period=0.2, margin=0.02)
    t0, starts = _burst(limiter, 9)          # 3 batches -> ~2 periods of waiting
    elapsed = starts[-1] - t0
    assert 0.40 <= elapsed < 0.80, elapsed


def test_first_calls_are_not_delayed():
    limiter = RateLimiter(max_calls=3, period=5.0)
    t0 = time.monotonic()
    for _ in range(3):
        limiter.wait()
    assert time.monotonic() - t0 < 0.1


def test_default_is_kite_cap_with_jitter_margin():
    assert (KITE_HISTORICAL.max_calls, KITE_HISTORICAL.period) == (3, 1.0)
    assert KITE_HISTORICAL.margin > 0


def test_both_apps_share_one_limiter_instance():
    from finance_suite.five_year_high import engine
    from finance_suite.consolidation import cache_builder
    assert engine._kite_rate_limiter is KITE_HISTORICAL
    assert cache_builder._rate_limiter is KITE_HISTORICAL
