"""
5YearHigh Pro — Volume Spike Tracker (volume_spike.py)
======================================================
Tracks intraday cumulative volume spike percentage compared to the previous
trading session at the exact same time of day:

    Spike % = ((Today's Vol at T - Prev Day Vol at T) / Prev Day Vol at T) * 100

Features:
  - Fetches 1-minute intraday candles from Zerodha Kite Connect for the previous
    trading session on-demand (only for stocks that pass screening conditions).
  - Automatically identifies the most recent completed trading session
    (correctly handling weekends, Mondays, and exchange holidays).
  - Precomputes cumulative volume profiles in memory so real-time lookups
    at any time T take < 1 microsecond (O(log N) via binary search).
  - Emits Qt signals when a spike percentage is calculated or updated.
  - Rate-limited to Kite API limits (max 3 req/sec) using background thread queue.
"""

from __future__ import annotations

import bisect
import logging
import queue
import threading
import time
from datetime import datetime, timedelta, time as dtime
from typing import Optional

from PySide6.QtCore import QObject, Signal

from .db import get_instrument_token

logger = logging.getLogger("5yearhigh.volume_spike")


class PrevDayVolumeTracker(QObject):
    """
    Asynchronous tracker that fetches and caches previous-session intraday volume profiles.
    Calculates volume spike percentage in real time.

    Signals
    -------
    spike_calculated(symbol, spike_pct, prev_day_vol, today_vol)
    fetch_failed(symbol, error_msg)
    """

    spike_calculated = Signal(str, float, float, float)
    fetch_failed = Signal(str, str)

    def __init__(self, kite_session=None, parent=None):
        super().__init__(parent)
        self.kite = kite_session
        self._cache: dict[str, tuple[list[dtime], list[float], str]] = {}
        # symbol -> (sorted_times, cum_volumes, prev_date_str)

        self._pending_queue: queue.Queue[tuple[str, str, float]] = queue.Queue()
        self._in_flight: set[str] = set()
        self._failed_symbols: dict[str, float] = {}  # symbol -> last_attempt_epoch
        # RLock (reentrant): request_symbol() holds the lock and then calls
        # calculate_spike_pct() -> get_prev_volume_at_time(), which re-acquires
        # it on the same thread. A plain Lock would self-deadlock the caller
        # (the GUI thread), freezing the app ("Python not responding").
        self._lock = threading.RLock()

        self._running = True
        self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        self._worker_thread.start()

    def set_kite_session(self, kite_session):
        self.kite = kite_session

    def request_symbol(self, symbol: str, exchange: str, today_volume: float = 0.0):
        """
        Request previous day volume profile for symbol if not already cached.
        If already cached, immediately calculates and emits the spike signal.
        """
        if not symbol:
            return

        with self._lock:
            if symbol in self._cache:
                # Already have the profile, compute immediately
                spike_data = self.calculate_spike_pct(symbol, today_volume)
                if spike_data is not None:
                    spike_pct, prev_vol = spike_data
                    self.spike_calculated.emit(symbol, spike_pct, prev_vol, today_volume)
                return

            if symbol in self._in_flight:
                return

            # Cooldown on failed symbols (retry after 3 minutes)
            last_fail = self._failed_symbols.get(symbol, 0.0)
            if time.time() - last_fail < 180.0:
                return

            self._in_flight.add(symbol)
            self._pending_queue.put((symbol, exchange, today_volume))

    def get_prev_volume_at_time(self, symbol: str, target_time: Optional[dtime] = None) -> Optional[float]:
        """
        Return the previous trading session's cumulative volume up to target_time (default: now).
        """
        with self._lock:
            cached = self._cache.get(symbol)
        if not cached:
            return None

        times, cum_vols, _ = cached
        if not times:
            return 0.0

        if target_time is None:
            target_time = datetime.now().time()

        # Before market open (09:15)
        if target_time < times[0]:
            return 0.0

        # After market close (15:30)
        if target_time >= times[-1]:
            return cum_vols[-1]

        idx = bisect.bisect_right(times, target_time)
        if idx == 0:
            return 0.0
        return cum_vols[idx - 1]

    def calculate_spike_pct(
        self,
        symbol: str,
        today_volume: float,
        target_time: Optional[dtime] = None,
    ) -> Optional[tuple[float, float]]:
        """
        Calculates: ((today_volume - prev_vol_at_t) / prev_vol_at_t) * 100
        Returns (spike_pct, prev_vol_at_t) or None if prev day profile is unavailable.
        """
        prev_vol = self.get_prev_volume_at_time(symbol, target_time)
        if prev_vol is None:
            return None

        if prev_vol <= 0:
            # If previous day had 0 volume at this time, any positive volume today is an infinite spike
            spike_pct = 999.0 if today_volume > 0 else 0.0
            return (spike_pct, 0.0)

        spike_pct = ((today_volume - prev_vol) / prev_vol) * 100.0
        return (spike_pct, prev_vol)

    def has_symbol(self, symbol: str) -> bool:
        with self._lock:
            return symbol in self._cache

    def clear(self):
        with self._lock:
            self._cache.clear()
            self._in_flight.clear()
            self._failed_symbols.clear()

    # ── Background Worker ────────────────────────────────────────────────────
    def _worker_loop(self):
        while self._running:
            try:
                item = self._pending_queue.get(timeout=1.0)
            except queue.Empty:
                continue

            symbol, exchange, today_vol = item
            try:
                self._fetch_and_cache(symbol, exchange, today_vol)
            except Exception as e:
                logger.warning(f"Error fetching prev-day volume for {symbol}: {e}")
                with self._lock:
                    self._failed_symbols[symbol] = time.time()
                self.fetch_failed.emit(symbol, str(e))
            finally:
                with self._lock:
                    self._in_flight.discard(symbol)
                self._pending_queue.task_done()

    def _fetch_and_cache(self, symbol: str, exchange: str, today_vol: float):
        if not self.kite:
            logger.debug(f"Cannot fetch volume profile for {symbol}: Kite session not available")
            return

        token = get_instrument_token(symbol, exchange)
        if not token:
            logger.debug(f"Instrument token not found for {symbol} ({exchange})")
            return

        # Fetch last 7 days of 1-minute data to cover weekends and holidays
        now = datetime.now()
        to_date = now - timedelta(days=1)
        from_date = to_date - timedelta(days=7)

        # Rate limiter wait (3 req/sec Kite limit)
        from .engine import _kite_rate_limiter
        _kite_rate_limiter.wait()

        records = self.kite.historical_data(
            instrument_token=token,
            from_date=from_date.strftime("%Y-%m-%d"),
            to_date=to_date.strftime("%Y-%m-%d"),
            interval="minute",
        )

        if not records:
            logger.debug(f"No historical intraday candles returned for {symbol}")
            with self._lock:
                self._failed_symbols[symbol] = time.time()
            return

        # The last candle belongs to the most recent completed trading session
        last_date = records[-1]["date"]
        prev_session_date = last_date.date() if hasattr(last_date, "date") else last_date

        prev_candles = [
            c for c in records
            if (c["date"].date() if hasattr(c["date"], "date") else c["date"]) == prev_session_date
        ]

        if not prev_candles:
            with self._lock:
                self._failed_symbols[symbol] = time.time()
            return

        # Build cumulative volume profile
        times: list[dtime] = []
        cum_vols: list[float] = []
        total_vol = 0.0

        for c in prev_candles:
            candle_dt = c["date"]
            c_time = candle_dt.time() if hasattr(candle_dt, "time") else candle_dt
            vol = float(c.get("volume", 0))
            total_vol += vol
            times.append(c_time)
            cum_vols.append(total_vol)

        date_str = str(prev_session_date)
        with self._lock:
            self._cache[symbol] = (times, cum_vols, date_str)
            self._failed_symbols.pop(symbol, None)

        logger.debug(   # one per symbol: hundreds a session, too noisy for INFO
            f"Cached prev-day volume profile for {symbol} ({date_str}): "
            f"{len(times)} candles, total vol {total_vol:,.0f}"
        )

        # Compute initial spike with current volume
        spike_data = self.calculate_spike_pct(symbol, today_vol)
        if spike_data is not None:
            spike_pct, prev_vol = spike_data
            self.spike_calculated.emit(symbol, spike_pct, prev_vol, today_vol)
