"""
5YearHigh Pro — Historical Cache Builder (cache_builder.py)
=============================================================
Builds the 5-year high / volume cache using yfinance with 40 parallel
workers. Designed to run once daily before market open (or on demand via
the "Build Cache" button in the UI).

Key design decisions
---------------------
- Uses yfinance for historical data (no rate limit, ~3-4 min for full NSE)
- Batches DB writes (every 50 stocks) to reduce I/O overhead
- Skips stocks already cached today unless force=True
- Emits fine-grained Qt signals so the UI can show a live progress bar
- Separate QThread so it never blocks the GUI
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd
from PySide6.QtCore import QThread, Signal

from .config import FIVE_YEAR_DAYS, SCAN_WORKERS, get_lookback_days
from .db import (
    get_cached, bulk_set_cached, bulk_save_stock_history, set_meta,
    log_build_start, log_build_finish,
    force_clear_cache, get_cache_coverage,
    init_db,
)

logger = logging.getLogger("5yearhigh.cache_builder")

# How many stocks to accumulate before a bulk DB write
_BATCH_SIZE = 50


# =============================================================================
# yfinance fetch (one stock)
# =============================================================================

def _fetch_one(
    symbol: str,
    exchange: str,
    force: bool,
) -> Optional[dict]:
    """
    Fetch 5Y candles for one stock via yfinance.
    Returns a dict ready for bulk_set_cached, or None on failure.
    Skips if already cached today (unless force=True).
    """
    # Skip if already fresh (and not forced)
    if not force and get_cached(symbol, exchange):
        return None   # Already done today

    try:
        import yfinance as yf
    except ImportError:
        logger.error("yfinance not installed — run: pip install yfinance")
        return None

    ticker_sym = symbol + (".NS" if exchange == "NSE" else ".BO")
    end   = datetime.today()
    start = end - timedelta(days=FIVE_YEAR_DAYS)

    def _is_rate_limit_err(e: Exception) -> bool:
        """Detect rate limit across all the ways yfinance signals it."""
        s = str(e).lower()
        return any(x in s for x in [
            "rate limit", "too many requests", "yfratelimit",
            "expecting value",          # empty JSON body = HTTP throttle
            "line 1 column 1",          # same empty body parse failure
            "connection reset",
            "timed out", "timeout",
        ])

    last_exc = None
    df       = None
    for attempt in range(4):
        try:
            df = yf.download(
                ticker_sym,
                start=start.strftime("%Y-%m-%d"),
                end=end.strftime("%Y-%m-%d"),
                progress=False,
                auto_adjust=True,
                threads=False,
            )
            last_exc = None
            break   # success
        except Exception as e:
            last_exc = e
            if _is_rate_limit_err(e):
                wait = 10 * (2 ** attempt)  # 10s, 20s, 40s, 80s
                logger.debug(
                    f"yfinance throttled on {symbol}, "
                    f"waiting {wait}s (attempt {attempt+1}/4)"
                )
                time.sleep(wait)
            else:
                break   # genuine failure — don't retry

    if last_exc is not None:
        logger.debug(f"yfinance failed for {symbol}: {last_exc}")
        return None

    if df is None or df.empty:
        return None

    # Flatten MultiIndex if present
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    required = {"High", "Close", "Volume"}
    if not required.issubset(set(df.columns)):
        return None

    high_col  = df["High"].squeeze()
    close_col = df["Close"].squeeze()
    vol_col   = df["Volume"].squeeze()

    if len(close_col) < 5:
        return None

    import math

    def _safe(val, fallback=0.0):
        """Convert to float, replacing NaN/Inf with fallback."""
        try:
            v = float(val)
            return fallback if (math.isnan(v) or math.isinf(v)) else v
        except (TypeError, ValueError):
            return fallback

    high_5y     = _safe(high_col.max())
    high_idx    = high_col.idxmax()
    high_date   = str(high_idx.date() if hasattr(high_idx, "date") else high_idx)
    last_close  = _safe(close_col.iloc[-1])
    vol_avg_10d = _safe(
        vol_col.tail(10).mean()
        if len(vol_col) >= 10
        else vol_col.mean()
    )

    # Skip stocks with no meaningful price data at all
    if high_5y <= 0 or last_close <= 0:
        return None

    # 20-day standard deviation (% return volatility and absolute point distance)
    recent_closes = close_col.dropna().tail(21)
    std_20d_pct = 0.0
    std_20d_pts = 0.0
    if len(recent_closes) >= 2:
        pct_changes = recent_closes.pct_change().dropna()
        diff_changes = recent_closes.diff().dropna()
        if len(pct_changes) >= 1:
            std_20d_pct = _safe(pct_changes.std() * 100) if len(pct_changes) > 1 else 0.0
            std_20d_pts = _safe(diff_changes.std()) if len(diff_changes) > 1 else 0.0

    return {
        "symbol":      symbol,
        "exchange":    exchange,
        "high_5y":     high_5y,
        "high_date":   high_date,
        "vol_avg_10d": vol_avg_10d,
        "last_close":  last_close,
        "std_20d_pct": std_20d_pct,
        "std_20d_pts": std_20d_pts,
        "source":      "yfinance",
    }


# =============================================================================
# Cache Builder QThread
# =============================================================================

class CacheBuilderWorker(QThread):
    """
    Qt worker thread that builds/refreshes the historical cache.

    Signals
    -------
    progress(done, total, symbol, skipped)
        Emitted after each stock is processed.
    batch_written(count)
        Emitted after each batch of records is flushed to DB.
    finished(succeeded, failed, skipped, duration_sec)
        Emitted when the full build completes.
    error(message)
        Emitted on fatal error.
    """

    progress      = Signal(int, int, str, int)   # done, total, symbol, skipped
    batch_written  = Signal(int)                  # cumulative count written to DB
    finished       = Signal(int, int, int, float) # succeeded, failed, skipped, secs
    error          = Signal(str)

    def __init__(self, exchange: str, force: bool = False, parent=None):
        super().__init__(parent)
        self.exchange  = exchange
        self.force     = force
        self._running  = True

    def stop(self):
        self._running = False

    def run(self):
        init_db()  # Ensure schema exists in this thread's connection

        from .stocks import NSE_STOCKS, BSE_STOCKS
        stocks = NSE_STOCKS if self.exchange == "NSE" else BSE_STOCKS
        total  = len(stocks)

        # If force-refresh, wipe today's cache first
        if self.force:
            cleared = force_clear_cache(self.exchange)
            logger.info(f"Force refresh: cleared {cleared} existing cache rows")

        log_id    = log_build_start(self.exchange, "yfinance", total, self.force)
        t_start   = time.monotonic()

        done      = 0
        succeeded = 0
        failed    = 0
        skipped   = 0
        batch     = []      # Accumulate rows before bulk write

        def flush_batch():
            nonlocal succeeded
            if batch:
                bulk_set_cached(batch)
                succeeded += len(batch)
                self.batch_written.emit(succeeded)
                batch.clear()

        with ThreadPoolExecutor(max_workers=_YFINANCE_WORKERS) as executor:
            futures = {
                executor.submit(_fetch_one, symbol, self.exchange, self.force): symbol
                for symbol, _ in stocks
            }

            for future in as_completed(futures):
                if not self._running:
                    executor.shutdown(wait=False, cancel_futures=True)
                    break

                done   += 1
                symbol  = futures[future]

                try:
                    result = future.result()
                except Exception as e:
                    logger.error(f"Future error for {symbol}: {e}")
                    failed += 1
                    result  = None

                if result is None:
                    # Either skipped (already cached) or fetch failed
                    if not self.force and get_cached(symbol, self.exchange):
                        skipped += 1
                    else:
                        failed += 1
                else:
                    batch.append(result)

                # Flush batch every _BATCH_SIZE stocks
                if len(batch) >= _BATCH_SIZE:
                    flush_batch()

                self.progress.emit(done, total, symbol, skipped)

        # Final flush
        flush_batch()

        duration = time.monotonic() - t_start
        log_build_finish(log_id, succeeded, failed, duration)

        # Save build timestamp to meta
        set_meta(
            f"last_build_{self.exchange.lower()}",
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
        set_meta(
            f"last_build_count_{self.exchange.lower()}",
            str(succeeded),
        )

        logger.info(
            f"Cache build complete — {self.exchange}: "
            f"{succeeded} ok, {failed} failed, {skipped} skipped, "
            f"{duration:.1f}s"
        )
        self.finished.emit(succeeded, failed, skipped, duration)