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

from .config import FIVE_YEAR_DAYS, SCAN_WORKERS, get_lookback_days, is_liquidcase
from .db import (
    get_cached, bulk_set_cached, bulk_save_stock_history, set_meta,
    log_build_start, log_build_finish,
    force_clear_cache, get_cache_coverage,
    init_db, get_all_stocks_from_db,
    close_thread_conn,
)

logger = logging.getLogger("5yearhigh.cache_builder")

# Suppress yfinance "possibly delisted" errors for bonds/ETFs
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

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
    Returns a dict ready for bulk_set_cached and bulk_save_stock_history, or None on failure.
    Skips if already cached today (unless force=True).
    """
    # Skip if already fresh (and not forced)
    if not force and get_cached(symbol, exchange):
        return "SKIPPED"   # sentinel — already done today

    try:
        import yfinance as yf
    except ImportError:
        logger.error("yfinance not installed — run: pip install yfinance")
        return None

    ticker_sym = symbol + (".NS" if exchange == "NSE" else ".BO")
    end   = datetime.today()
    start = end - timedelta(days=FIVE_YEAR_DAYS)

    try:
        df = yf.download(
            ticker_sym,
            start=start.strftime("%Y-%m-%d"),
            end=end.strftime("%Y-%m-%d"),
            progress=False,
            auto_adjust=True,
            threads=False,
        )
    except Exception as e:
        logger.debug(f"yfinance download failed for {symbol}: {e}")
        return None

    if df is None:
        logger.debug(f"{symbol} failed: df is None")
        return None
    if df.empty:
        logger.debug(f"{symbol} failed: df is empty")
        return None

    # Flatten MultiIndex if present
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    required = {"High", "Close", "Volume"}
    if not required.issubset(set(df.columns)):
        logger.debug(f"{symbol} failed: missing columns {required - set(df.columns)}")
        return None

    high_col  = df["High"].squeeze()
    close_col = df["Close"].squeeze()
    vol_col   = df["Volume"].squeeze()

    # squeeze() collapses a single-row frame to a 0-d numpy scalar (which has
    # no len()/iloc/idxmax). Some tickers — e.g. ETF iNAV feeds (*INAV) — return
    # a single data point; they lack real history, so skip them cleanly.
    if not all(isinstance(c, pd.Series) for c in (high_col, close_col, vol_col)):
        logger.debug(f"{symbol} failed: columns are not pd.Series. high_col is {type(high_col)}")
        return None

    if len(close_col.dropna()) < 5:
        logger.debug(f"{symbol} failed: less than 5 valid rows")
        return None

    import math

    def _safe(val, fallback=0.0):
        """Convert to float, replacing NaN/Inf with fallback."""
        try:
            v = float(val)
            return fallback if (math.isnan(v) or math.isinf(v)) else v
        except (TypeError, ValueError):
            return fallback

    # Extract clean candle list for history storage: [date_str, high, close, volume]
    candles = []
    for idx_val, row_data in df.iterrows():
        d_str = str(idx_val.date() if hasattr(idx_val, "date") else str(idx_val)[:10])
        h_v = _safe(row_data.get("High"))
        c_v = _safe(row_data.get("Close"))
        v_v = _safe(row_data.get("Volume"))
        if h_v > 0:
            candles.append([d_str, h_v, c_v, v_v])

    # Dynamic lookback high
    lookback_days = get_lookback_days()
    try:
        cutoff_lb = pd.Timestamp(end - timedelta(days=lookback_days)).tz_localize(
            high_col.index.tz) if getattr(high_col.index, "tz", None) \
            else pd.Timestamp(end - timedelta(days=lookback_days))
        window_highs = high_col[high_col.index >= cutoff_lb]
        if window_highs.empty:
            window_highs = high_col
    except Exception:
        window_highs = high_col

    high_period = _safe(window_highs.max())
    high_idx    = window_highs.idxmax()
    high_date   = str(high_idx.date() if hasattr(high_idx, "date") else high_idx)

    # 52-week high — basis for the stop loss (SL = high_52w − 10%)
    try:
        cutoff   = pd.Timestamp(end - timedelta(days=365)).tz_localize(
            high_col.index.tz) if getattr(high_col.index, "tz", None) \
            else pd.Timestamp(end - timedelta(days=365))
        high_52w = _safe(high_col[high_col.index >= cutoff].max())
    except Exception:
        high_52w = _safe(high_col.tail(250).max())   # ~1 trading year
    if high_52w <= 0:
        high_52w = high_period
    last_close  = _safe(close_col.dropna().iloc[-1])
    vol_valid = vol_col.dropna()
    vol_avg_10d = _safe(
        vol_valid.tail(10).mean()
        if len(vol_valid) >= 10
        else vol_valid.mean()
    )

    # Skip stocks with no meaningful price/volume data at all
    if high_period <= 0 or last_close <= 0 or vol_avg_10d <= 0:
        logger.debug(f"{symbol} failed: zero value detected. high_period={high_period}, last_close={last_close}, vol_avg_10d={vol_avg_10d}")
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
        "cache": {
            "symbol":      symbol,
            "exchange":    exchange,
            "high_5y":     high_period,
            "high_date":   high_date,
            "high_52w":    high_52w,
            "vol_avg_10d": vol_avg_10d,
            "last_close":  last_close,
            "std_20d_pct": std_20d_pct,
            "std_20d_pts": std_20d_pts,
            "source":      "yfinance",
        },
        "history": {
            "symbol":      symbol,
            "exchange":    exchange,
            "candles":     candles,
        }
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

        stocks = get_all_stocks_from_db(self.exchange)
        if not stocks:
            from .stocks import NSE_STOCKS, BSE_STOCKS
            stocks = NSE_STOCKS if self.exchange == "NSE" else BSE_STOCKS

        # Drop ETF iNAV (indicative NAV) feeds — e.g. ABGSECINAV, AOGOLDINAV,
        # and cash/liquid ETFs like LIQUIDCASE which hit 5Y highs daily.
        stocks = [(sym, co) for sym, co in stocks if not sym.endswith("INAV") and not is_liquidcase(sym, co)]

        # Filter out bonds and NCDs (which almost always contain hyphens like 728AP36-SG)
        # while keeping valid hyphenated equities.
        if self.exchange == "NSE":
            HYPHEN_WHITELIST = {
                "BAJAJ-AUTO", "BOSCH-HCIL", "HCL-INSYS", 
                "KLBRENG-B", "MCCHRLS-B", "NAM-INDIA", "UMIYA-MRO"
            }
            stocks = [
                (sym, co) for sym, co in stocks 
                if "-" not in sym or sym in HYPHEN_WHITELIST
            ]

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
        cache_batch   = []      # Accumulate cache rows before bulk write
        history_batch = []      # Accumulate history rows before bulk write

        def flush_batch():
            nonlocal succeeded
            if cache_batch:
                bulk_set_cached(cache_batch)
                if history_batch:
                    bulk_save_stock_history(history_batch)
                succeeded += len(cache_batch)
                self.batch_written.emit(succeeded)
                cache_batch.clear()
                history_batch.clear()

        with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as executor:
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
                    failed += 1
                elif result == "SKIPPED":
                    skipped += 1
                elif isinstance(result, dict) and "cache" in result:
                    cache_batch.append(result["cache"])
                    if "history" in result:
                        history_batch.append(result["history"])
                elif isinstance(result, dict):
                    cache_batch.append(result)

                # Flush batch every _BATCH_SIZE stocks
                if len(cache_batch) >= _BATCH_SIZE:
                    flush_batch()

                self.progress.emit(done, total, symbol, skipped)

        # Final flush
        flush_batch()

        # Clean up thread-local DB connections from the worker pool
        # (the pool threads are about to be reaped — close their SQLite handles)
        close_thread_conn()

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
            f"{succeeded} ok, {skipped} skipped, {failed} invalid/failed, "
            f"{duration:.1f}s"
        )
        self.finished.emit(succeeded, failed, skipped, duration)