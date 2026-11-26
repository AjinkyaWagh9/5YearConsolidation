"""
Process-wide rate limiting for the Zerodha Kite REST API.

Kite caps historical-data requests at 3/second per API key. Both apps use the
same key, so every historical_data() call in the suite must draw from the ONE
limiter below (KITE_HISTORICAL). Separate limiters would each allow 3/s and
together exceed the cap (HTTP 429).

Note: this coordinates threads within one process. Two separately launched
apps are two processes and are not coordinated; that is solved by running
both screeners in the single combined app (Phase 4).
"""

from __future__ import annotations

import threading
import time
from typing import List

KITE_HISTORICAL_RATE_LIMIT = 3   # max Kite historical API requests per second


class RateLimiter:
    """
    Sliding-window limiter that *reserves* a slot under the lock.

    Each caller is assigned a start time no earlier than `period + margin`
    after the call `max_calls` positions before it, so no `period`-long window
    ever holds more than `max_calls` starts, even when many threads call at
    once. `margin` absorbs thread wake-up and network jitter so the server,
    which measures arrival times, never sees max_calls + 1 inside a period.
    Thread-safe; sleeping happens outside the lock.
    """

    def __init__(self, max_calls: int = KITE_HISTORICAL_RATE_LIMIT, period: float = 1.0,
                 margin: float = 0.05):
        self.max_calls = max_calls
        self.period = period
        self.margin = margin
        self._lock = threading.Lock()
        self._calls: List[float] = []   # reserved start times, ascending

    def wait(self) -> None:
        """Block until this caller's reserved slot arrives."""
        with self._lock:
            now = time.monotonic()
            self._calls = [t for t in self._calls if t > now - self.period - self.margin]
            if len(self._calls) >= self.max_calls:
                scheduled = max(now, self._calls[-self.max_calls] + self.period + self.margin)
            else:
                scheduled = now
            self._calls.append(scheduled)
            sleep_for = scheduled - now

        if sleep_for > 0:
            time.sleep(sleep_for)


# The one limiter for every Kite historical_data() call in the process.
KITE_HISTORICAL = RateLimiter(max_calls=KITE_HISTORICAL_RATE_LIMIT, period=1.0)
