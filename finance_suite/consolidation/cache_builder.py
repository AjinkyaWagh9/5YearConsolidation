"""
Consolidation — Historical Cache Builder (cache_builder.py)
===========================================================
Incremental daily historical candle builder using Zerodha Kite Connect API.
- Leverages existing 5-year local parquet files in data/Daily.
- For existing stocks: fetches only missing daily delta candles up to today.
- For new stocks: downloads full 5-year historical daily bars.
- Enforces Zerodha 3 req/sec rate limiting with exponential backoff.
- Updates local parquet files and in-memory cache directly.
- Emits fine-grained Qt progress signals to the UI.
"""

from __future__ import annotations
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Dict, Optional, Tuple, Any

import pandas as pd
from PySide6.QtCore import QThread, Signal

from .config import (
    KITE_API_KEY,
    KITE_HISTORICAL_RATE_LIMIT,
    KITE_WORKERS,
    DAILY_DIR,
    DATA_DIR,
    load_access_token,
    is_valid_nse_equity,
)
from .db import (
    init_db,
    save_stock_parquet,
    get_daily_parquet_files,
    extract_symbol_from_path,
    get_instrument_tokens,
    get_all_symbols_from_db,
    set_meta,
    get_meta,
)

logger = logging.getLogger("consolidation.cache_builder")


# =============================================================================
# RATE LIMITER
# =============================================================================

class RateLimiter:
    """
    Token-bucket rate limiter enforcing Kite Connect API limits (default 3 calls/sec).
    Thread-safe and shared across parallel historical fetch workers.
    """
    def __init__(self, max_calls: int = 3, period: float = 1.0):
        self.max_calls = max_calls
        self.period = period
        self.lock = threading.Lock()
        self._calls: List[float] = []

    def wait(self):
        """Block until an execution slot is available."""
        with self.lock:
            now = time.monotonic()
            self._calls = [t for t in self._calls if t > now - self.period]
            if len(self._calls) >= self.max_calls:
                scheduled = max(now, self._calls[-self.max_calls] + self.period)
            else:
                scheduled = now
            self._calls.append(scheduled)
            sleep_for = max(0.0, scheduled - now)

        if sleep_for > 0:
            time.sleep(sleep_for)


_rate_limiter = RateLimiter(max_calls=KITE_HISTORICAL_RATE_LIMIT, period=1.0)


# =============================================================================
# Single Stock Kite Fetcher & Updater
# =============================================================================

def update_single_stock_kite(
    kite: Any,
    symbol: str,
    token: int,
    existing_file: Optional[Path],
    today: datetime,
) -> Tuple[str, int]:
    """
    Updates or creates a single stock's parquet data using Zerodha Kite API.

    Returns:
        (status, new_bars_count)
        status is one of: "UP_TO_DATE", "UPDATED", "CREATED", "FAILED", "NO_DATA"
    """
    clean_sym = symbol.replace(".NS", "").replace(".BO", "").strip().upper()
    existing_df = None
    last_date = None

    # 1. Inspect existing parquet data if available
    if existing_file and existing_file.exists():
        try:
            existing_df = pd.read_parquet(existing_file)
            if not isinstance(existing_df.index, pd.DatetimeIndex):
                dcol = "Date" if "Date" in existing_df.columns else ("date" if "date" in existing_df.columns else None)
                if dcol:
                    existing_df[dcol] = pd.to_datetime(existing_df[dcol])
                    existing_df.set_index(dcol, inplace=True)
                else:
                    existing_df.index = pd.to_datetime(existing_df.index)

            if len(existing_df) > 0:
                last_date = existing_df.index.max().date()
        except Exception as e:
            logger.debug(f"Could not read existing parquet for {clean_sym}: {e}")
            existing_df = None

    # Check if existing data is already up to date
    today_date = today.date()
    if last_date is not None and last_date >= today_date:
        return "UP_TO_DATE", 0

    # Determine query date range
    if last_date is not None:
        from_date = last_date + timedelta(days=1)
        if from_date > today_date:
            return "UP_TO_DATE", 0
    else:
        # Full 5 years for brand new stock
        from_date = today_date - timedelta(days=1825)

    to_date = today_date

    # Fetch from Zerodha Kite Connect API
    records = None
    for attempt in range(3):
        try:
            _rate_limiter.wait()
            records = kite.historical_data(
                instrument_token=token,
                from_date=from_date.strftime("%Y-%m-%d"),
                to_date=to_date.strftime("%Y-%m-%d"),
                interval="day",
            )
            break
        except Exception as e:
            err_str = str(e).lower()
            if "too many requests" in err_str or "429" in err_str:
                time.sleep(2 ** (attempt + 1))
            elif "tokenexception" in err_str or "incorrect `api_key` or `access_token`" in err_str:
                logger.error(f"Kite session expired or invalid login access token: {e}")
                return "FAILED", 0
            elif "invalid token" in err_str or "inputexception" in err_str:
                logger.warning(f"Kite instrument token {token} for {clean_sym} is invalid or delisted: {e}")
                return "FAILED", 0
            else:
                logger.debug(f"Attempt {attempt+1} failed for {clean_sym}: {e}")
                time.sleep(0.5)

    if records is None:
        return "FAILED", 0

    if not records:
        # No trading activity in the query window
        return "UP_TO_DATE", 0

    # Convert records to normalized DataFrame
    new_df = pd.DataFrame(records)
    new_df.columns = [c.capitalize() for c in new_df.columns]

    new_df["Date"] = pd.to_datetime(new_df["Date"])
    # Strip timezone for consistency
    if hasattr(new_df["Date"].dt, "tz") and new_df["Date"].dt.tz is not None:
        new_df["Date"] = new_df["Date"].dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    new_df.set_index("Date", inplace=True)

    # Standard columns
    for col in ["Open", "High", "Low", "Close", "Volume"]:
        if col in new_df.columns:
            new_df[col] = pd.to_numeric(new_df[col], errors="coerce")

    new_df.dropna(subset=["High", "Low", "Close", "Volume"], inplace=True)
    if new_df.empty:
        return "NO_DATA", 0

    # 2. Merge with existing data
    if existing_df is not None and not existing_df.empty:
        # Ensure column standard casing
        existing_df.columns = [c.capitalize() for c in existing_df.columns]
        combined = pd.concat([existing_df, new_df])
        # Deduplicate index
        combined = combined[~combined.index.duplicated(keep="last")].sort_index()
        status = "UPDATED"
    else:
        combined = new_df.sort_index()
        status = "CREATED"

    # 3. Save merged dataframe back to parquet in data/Daily
    save_stock_parquet(clean_sym, combined)
    return status, len(new_df)


# =============================================================================
# Cache Builder Worker Thread
# =============================================================================

class CacheBuilderWorker(QThread):
    """
    Background worker thread for building and updating historical daily candles
    via Zerodha Kite Connect API.
    """
    # Signals
    progress = Signal(int, int, str, int, int) # done, total, current_symbol, updated_count, skipped_count
    batch_written = Signal(int)                # cumulative updated
    finished = Signal(int, int, int, float, list) # updated, skipped, failed, duration_sec, failed_symbols
    error = Signal(str)

    def __init__(self, kite_session=None, symbols: Optional[List[str]] = None, parent=None):
        super().__init__(parent)
        self.kite = kite_session
        self.symbols = symbols or []
        self._running = True
        self.failed_symbols: List[str] = []

    def stop(self):
        self._running = False

    def run(self):
        t_start = time.monotonic()
        init_db()

        # Verify or initialize Kite session
        if not self.kite:
            token = load_access_token()
            if not token:
                self.error.emit(
                    "No active Zerodha Kite access token found.\n"
                    "Please connect to Kite first using your daily access token."
                )
                return
            try:
                from kiteconnect import KiteConnect
                self.kite = KiteConnect(api_key=KITE_API_KEY)
                self.kite.set_access_token(token)
            except Exception as e:
                self.error.emit(f"Failed to initialize Kite Connect: {e}")
                return

        # 1. Map existing parquet files
        existing_files = get_daily_parquet_files()
        existing_map: Dict[str, Path] = {
            extract_symbol_from_path(p): p for p in existing_files
        }

        # 2. Resolve universe & instrument tokens
        # Target all symbols in existing parquet folder + all cached NSE instruments
        token_map: Dict[str, int] = {}

        # Fetch from SQLite instrument_map
        from .db import _db_pool
        with _db_pool.get() as conn:
            rows = conn.execute(
                "SELECT symbol, inst_token FROM instrument_map WHERE exchange = 'NSE'"
            ).fetchall()
            for r in rows:
                token_map[r["symbol"].upper().strip()] = int(r["inst_token"])

        # If instrument_map is empty or not synced today, sync from Kite API directly
        today_str = datetime.now().strftime("%Y-%m-%d")
        last_sync = get_meta("last_instrument_sync_date")
        if not token_map or last_sync != today_str:
            try:
                logger.info("Syncing active NSE instruments from Kite API...")
                instruments = self.kite.instruments("NSE")
                from .db import save_instruments
                save_instruments(instruments, "NSE")
                set_meta("last_instrument_sync_date", today_str)
                with _db_pool.get() as conn:
                    rows = conn.execute(
                        "SELECT symbol, inst_token FROM instrument_map WHERE exchange = 'NSE'"
                    ).fetchall()
                    token_map = {r["symbol"].upper().strip(): int(r["inst_token"]) for r in rows}
            except Exception as e:
                logger.warning(f"Failed to sync instruments from Kite API: {e}")

        # Build list of symbols to update (strictly genuine NSE equities)
        if self.symbols:
            target_symbols = [
                s.upper().strip() for s in self.symbols
                if s.upper().strip() in token_map and is_valid_nse_equity(s)
            ]
        else:
            all_syms = set(existing_map.keys()) | set(token_map.keys())
            target_symbols = sorted([
                s for s in all_syms
                if s in token_map and is_valid_nse_equity(s)
            ])

        total = len(target_symbols)
        if total == 0:
            self.error.emit("No valid NSE equity symbols found with Kite instrument tokens.")
            return

        logger.info(f"Starting incremental Kite update for {total} stocks ({len(existing_map)} existing)...")

        today = datetime.now()
        done = 0
        updated = 0
        skipped = 0
        failed = 0
        failed_symbols: List[str] = []

        with ThreadPoolExecutor(max_workers=KITE_WORKERS) as executor:
            future_to_sym = {
                executor.submit(
                    update_single_stock_kite,
                    self.kite,
                    sym,
                    token_map[sym],
                    existing_map.get(sym),
                    today,
                ): sym
                for sym in target_symbols
            }

            for future in as_completed(future_to_sym):
                if not self._running:
                    executor.shutdown(wait=False, cancel_futures=True)
                    break

                sym = future_to_sym[future]
                done += 1

                try:
                    status, count = future.result()
                    if status in ("UPDATED", "CREATED"):
                        updated += 1
                        self.batch_written.emit(updated)
                    elif status == "UP_TO_DATE":
                        skipped += 1
                    else:
                        failed += 1
                        failed_symbols.append(sym)
                except Exception as ex:
                    failed += 1
                    failed_symbols.append(sym)
                    logger.debug(f"Error updating {sym}: {ex}")

                self.progress.emit(done, total, sym, updated, skipped)

        duration = time.monotonic() - t_start
        self.failed_symbols = failed_symbols
        set_meta("last_cache_update", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        set_meta("total_cached_stocks", str(len(get_daily_parquet_files())))
        set_meta("last_failed_symbols", json.dumps(failed_symbols))

        logger.info(
            f"Kite cache update finished in {duration:.1f}s: "
            f"{updated} updated, {skipped} up-to-date, {failed} failed."
        )
        self.finished.emit(updated, skipped, failed, duration, failed_symbols)
