"""
5YearHigh Pro — Screening Engine
===================================
Dual-mode data fetcher:
  • PRIMARY  — Zerodha Kite Connect API (real-time, accurate)
  • FALLBACK — Yahoo Finance (free, ~15-min delayed)

Screening conditions:
  1. Price proximity to 5-year high (stepwise 5% → 4% → 3% → 2% → 1% → at/above)
  2. Volume filter: traded_value (volume_traded × CMP) >= MIN_TRADED_VALUE
"""

from __future__ import annotations
from .db import get_cached, set_cached, init_db, get_tradingsymbols_for_scrip  # noqa: F811
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd

from .config import (
    FIVE_YEAR_DAYS,
    PROXIMITY_THRESHOLDS,
    get_min_traded_value,
    get_lookback_days,
    is_liquidcase,
)
# (duplicate import removed — already imported on line 14)

logger = logging.getLogger("5yearhigh.engine")


# =============================================================================
# RATE LIMITER — Kite historical API: max 3 requests/second
# =============================================================================

class RateLimiter:
    """
    Token bucket rate limiter.
    Ensures we never exceed max_calls per period seconds.
    Thread-safe — shared across all worker threads.
    """
    def __init__(self, max_calls: int = 3, period: float = 1.0):
        self.max_calls = max_calls
        self.period = period
        self._lock = threading.Lock()
        self._calls: list[float] = []

    def wait(self):
        """Block until a request slot is available."""
        sleep_for = 0.0
        with self._lock:
            now = time.monotonic()
            # Remove calls outside the current window
            self._calls = [t for t in self._calls if now - t < self.period]

            if len(self._calls) >= self.max_calls:
                # Compute sleep time, but release the lock before sleeping
                sleep_for = self.period - (now - self._calls[0]) + 0.01

        # Sleep OUTSIDE the lock so other threads aren't blocked
        if sleep_for > 0:
            time.sleep(sleep_for)

        with self._lock:
            # Prune again after waking (other threads may have run)
            now = time.monotonic()
            self._calls = [t for t in self._calls if now - t < self.period]
            self._calls.append(now)


# Shared across all worker threads
_kite_rate_limiter = RateLimiter(max_calls=3, period=1.0)


# =============================================================================
# DATA PROVIDERS
# =============================================================================

class KiteProvider:
    """Fetch historical data from Zerodha Kite Connect."""

    def __init__(self, kite_session):
        self.kite = kite_session

    def fetch_historical(
        self, symbol: str, exchange: str, instrument_token: int
    ) -> Optional[pd.DataFrame]:
        """
        Fetch 5-year daily candles for a single instrument.
        Rate-limited to 3 req/sec. Retries up to 3x on rate limit errors.
        """
        end = datetime.today()
        start = end - timedelta(days=FIVE_YEAR_DAYS)

        for attempt in range(3):
            try:
                _kite_rate_limiter.wait()

                records = self.kite.historical_data(
                    instrument_token=instrument_token,
                    from_date=start.strftime("%Y-%m-%d"),
                    to_date=end.strftime("%Y-%m-%d"),
                    interval="day",
                )
                if not records:
                    return None

                df = pd.DataFrame(records)
                df.rename(
                    columns={"date": "Date", "open": "Open", "high": "High",
                             "low": "Low", "close": "Close", "volume": "Volume"},
                    inplace=True,
                )
                return df

            except Exception as e:
                err = str(e).lower()
                if "too many requests" in err or "rate" in err:
                    wait_time = 2 ** attempt  # 1s, 2s, 4s backoff
                    logger.debug(
                        f"Rate limited on {symbol}, "
                        f"backing off {wait_time}s (attempt {attempt + 1}/3)"
                    )
                    time.sleep(wait_time)
                elif "invalid token" in err or "token" in err:
                    # Bad instrument token — not retryable
                    logger.debug(f"Invalid instrument token for {symbol}, skipping")
                    return None
                else:
                    logger.warning(f"Kite historical failed for {symbol}: {e}")
                    return None

        logger.warning(f"Kite rate limit retries exhausted for {symbol}")
        return None

    def fetch_ltp(self, exchange: str, symbols: list[str]) -> dict:
        """
        Fetch last traded prices. For BSE translates scrip codes to
        trading symbols before the API call, maps results back.
        Chunked at 500 per call.
        """
        CHUNK = 500
        result = {}
        scrip_to_ts = get_tradingsymbols_for_scrip(symbols, exchange) if exchange == "BSE" else {}
        chunks = [symbols[i:i+CHUNK] for i in range(0, len(symbols), CHUNK)]
        for chunk in chunks:
            if exchange == "BSE":
                api_syms    = [scrip_to_ts[s] for s in chunk if s in scrip_to_ts]
                ts_to_scrip = {v: k for k, v in scrip_to_ts.items() if k in chunk}
            else:
                api_syms    = chunk
                ts_to_scrip = {}
            if not api_syms:
                continue
            keys = [f"{exchange}:{s}" for s in api_syms]
            try:
                data = self.kite.ltp(keys)
                for api_sym in api_syms:
                    key = f"{exchange}:{api_sym}"
                    if key in data:
                        out_sym = ts_to_scrip.get(api_sym, api_sym)
                        result[out_sym] = data[key]["last_price"]
            except Exception as e:
                logger.warning(f"Kite LTP chunk failed: {e}")
        return result
    def fetch_quotes(self, exchange: str, symbols: list[str]) -> dict:
        """
        Batch fetch price + volume. For BSE translates scrip codes to
        trading symbols before the API call, maps results back.
        Chunked at 500 per call.
        Returns {symbol: {last_price, volume}}.
        """
        CHUNK = 500
        result = {}
        scrip_to_ts = get_tradingsymbols_for_scrip(symbols, exchange) if exchange == "BSE" else {}
        chunks = [symbols[i:i+CHUNK] for i in range(0, len(symbols), CHUNK)]
        for chunk in chunks:
            if exchange == "BSE":
                api_syms    = [scrip_to_ts[s] for s in chunk if s in scrip_to_ts]
                ts_to_scrip = {v: k for k, v in scrip_to_ts.items() if k in chunk}
            else:
                api_syms    = chunk
                ts_to_scrip = {}
            if not api_syms:
                continue
            keys = [f"{exchange}:{s}" for s in api_syms]
            try:
                data = self.kite.quote(keys)
                for api_sym in api_syms:
                    key = f"{exchange}:{api_sym}"
                    if key in data:
                        q       = data[key]
                        out_sym = ts_to_scrip.get(api_sym, api_sym)
                        result[out_sym] = {
                            "last_price": q["last_price"],
                            "volume":     q.get("volume", 0),
                        }
            except Exception as e:
                logger.warning(f"Kite quote chunk failed: {e}")
        return result
    def fetch_quote(self, exchange: str, symbol: str) -> Optional[dict]:
        """Single-stock quote — use fetch_quotes() for batch operations."""
        res = self.fetch_quotes(exchange, [symbol])
        return res.get(symbol)

class YFinanceProvider:
    """Fallback provider using Yahoo Finance (no API key needed)."""

    def fetch_historical(
        self, symbol: str, exchange: str, instrument_token: int = 0
    ) -> Optional[pd.DataFrame]:
        try:
            import yfinance as yf
        except ImportError:
            logger.error("yfinance not installed — run: pip install yfinance")
            return None

        ticker = symbol + (".NS" if exchange == "NSE" else ".BO")
        end = datetime.today()
        start = end - timedelta(days=FIVE_YEAR_DAYS)

        try:
            df = yf.download(
                ticker,
                start=start.strftime("%Y-%m-%d"),
                end=end.strftime("%Y-%m-%d"),
                progress=False,
                auto_adjust=True,
                threads=False,
            )
            if df.empty:
                return None
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            return df
        except Exception as e:
            logger.warning(f"yfinance failed for {symbol}: {e}")
            return None


# =============================================================================
# SCREENING LOGIC
# =============================================================================

def compute_metrics(df: pd.DataFrame, lookback_days: int | None = None) -> Optional[dict]:
    """
    From a OHLCV DataFrame compute:
    - Period max high + date (based on lookback_days)
    - Current price (latest close)
    - Latest volume + 10-day average volume
    """
    required = {"High", "Close", "Volume"}
    if not required.issubset(set(df.columns)):
        return None

    high_col  = df["High"].squeeze()
    close_col = df["Close"].squeeze()
    vol_col   = df["Volume"].squeeze()

    if len(close_col) < 2:
        return None

    if lookback_days is None:
        lookback_days = get_lookback_days()

    # Dynamic lookback window
    high_period = float(high_col.max())
    high_idx = high_col.idxmax()
    try:
        cutoff = pd.Timestamp(datetime.today() - timedelta(days=lookback_days))
        if "Date" in df.columns:
            dates = pd.to_datetime(df["Date"]).dt.tz_localize(None)
            mask = dates >= cutoff
            if mask.any():
                window_highs = high_col[mask.values]
                high_period = float(window_highs.max())
                high_idx = window_highs.idxmax()
        elif isinstance(df.index, pd.DatetimeIndex):
            idx = df.index.tz_localize(None) if df.index.tz is not None else df.index
            mask = idx >= cutoff
            if mask.any():
                window_highs = high_col[mask]
                high_period = float(window_highs.max())
                high_idx = window_highs.idxmax()
    except Exception:
        pass

    high_date = high_idx.date() if hasattr(high_idx, "date") else str(high_idx)

    # 52-week high — stop-loss basis (SL = high_52w − 10%)
    high_52w = 0.0
    try:
        cutoff_52 = pd.Timestamp(datetime.today() - timedelta(days=365))
        if "Date" in df.columns:                       # Kite: Date column
            dates  = pd.to_datetime(df["Date"]).dt.tz_localize(None)
            mask   = dates >= cutoff_52
            high_52w = float(high_col[mask.values].max())
        elif isinstance(df.index, pd.DatetimeIndex):   # yfinance: date index
            idx = df.index.tz_localize(None) if df.index.tz is not None else df.index
            high_52w = float(high_col[idx >= cutoff_52].max())
    except Exception:
        pass
    if not high_52w or high_52w <= 0:
        high_52w = float(high_col.tail(250).max())     # ~1 trading year

    cmp            = float(close_col.iloc[-1])
    latest_volume  = float(vol_col.iloc[-1])
    vol_avg_10d    = float(
        vol_col.tail(10).mean()
        if len(vol_col) >= 10
        else vol_col.mean()
    )

    recent_closes = close_col.dropna().tail(21)
    std_20d_pct = 0.0
    std_20d_pts = 0.0
    if len(recent_closes) >= 2:
        pct_changes = recent_closes.pct_change().dropna()
        diff_changes = recent_closes.diff().dropna()
        if len(pct_changes) >= 1:
            std_20d_pct = float(pct_changes.std() * 100) if len(pct_changes) > 1 else 0.0
            std_20d_pts = float(diff_changes.std()) if len(diff_changes) > 1 else 0.0

    return {
        "high_5y":       high_period,
        "high_date":     str(high_date),
        "high_52w":      high_52w,
        "cmp":           cmp,
        "latest_volume": latest_volume,
        "vol_avg_10d":   vol_avg_10d,
        "std_20d_pct":   std_20d_pct,
        "std_20d_pts":   std_20d_pts,
    }


def check_proximity(cmp: float, high_val: float) -> dict:
    """
    Stepwise proximity check against period high.

    Checks in order: AT/ABOVE → within 1% → within 2% → within 3% → within 4% → within 5%

    Returns dict with:
      passed, tag, distance_pct, label, threshold_passed
    """
    import math
    if (not math.isfinite(cmp)) or (not math.isfinite(high_val)) or high_val <= 0 or cmp <= 0:
        return {"passed": False, "tag": "below", "distance_pct": 0,
                "label": "Invalid", "threshold_passed": None}

    distance_pct = ((high_val - cmp) / high_val) * 100   # positive = below high

    # Condition 1: AT or ABOVE period high
    if cmp >= high_val:
        excess_pct = ((cmp - high_val) / high_val) * 100
        return {
            "passed": True,
            "tag": "new_high",
            "distance_pct": -excess_pct,
            "label": f"NEW HIGH (+{excess_pct:.2f}%)" if excess_pct > 0 else "AT PERIOD HIGH",
            "threshold_passed": 0.0,
        }

    # Condition 2: Stepwise — tightest first (1% → 2% → 3% → 4% → 5%)
    for threshold in sorted(PROXIMITY_THRESHOLDS):
        if cmp >= high_val * (1 - threshold):
            pct = threshold * 100
            return {
                "passed": True,
                "tag": f"within_{int(pct)}",
                "distance_pct": distance_pct,
                "label": f"WITHIN {pct:.0f}% (₹{high_val - cmp:,.0f} away)",
                "threshold_passed": threshold,
            }

    return {
        "passed": False,
        "tag": "below",
        "distance_pct": distance_pct,
        "label": f"{distance_pct:.1f}% below target high",
        "threshold_passed": None,
    }


def check_volume(volume_traded: float, cmp: float) -> dict:
    """
    Volume filter using traded value:
        traded_value = volume_traded × CMP

    volume_traded — cumulative shares traded today (real-time from Kite tick).
    cmp           — current market price.

    Passes if traded_value >= MIN_TRADED_VALUE (₹1 Crore default).
    Returns "Live only" if volume_traded is 0 (snapshot/yfinance mode).
    """
    import math
    if (not math.isfinite(volume_traded)) or (not math.isfinite(cmp)) or volume_traded <= 0:
        return {
            "passed":       False,
            "traded_value": 0,
            "label":        "Live only",
        }

    traded_value = volume_traded * cmp
    passed       = traded_value >= get_min_traded_value()

    # Always display the actual traded value clearly
    lakh = traded_value / 1e5
    if lakh >= 10_000:          # ≥ ₹100 crore
        label = f"₹{lakh/100:.0f} Cr"
    elif lakh >= 100:           # ₹1 crore – ₹100 crore
        label = f"₹{lakh/100:.1f} Cr"
    elif lakh >= 1:             # ₹1 lakh – ₹1 crore
        label = f"₹{lakh:.1f} L"
    else:
        label = f"₹{traded_value:,.0f}"

    if passed:
        label += "  ✓"

    return {
        "passed":       passed,
        "traded_value": traded_value,
        "label":        label,
    }


def screen_stock(
    symbol: str,
    company: str,
    exchange: str,
    provider,
    instrument_token: int = 0,
    live_price: float | None = None,
    live_volume: float | None = None,
) -> Optional[dict]:
    """
    Full screening pipeline for one stock.

    1. Use cached 5Y high if available, else fetch from provider
    2. Stepwise proximity check
    3. Volume confirmation
    4. Return result dict or None if stock doesn't pass both conditions
    """
    if is_liquidcase(symbol, company):
        return None

    try:
        cached = get_cached(symbol, exchange)

        if cached and live_price is not None:
            high_5y       = cached["high_5y"]
            high_date     = cached["high_date"]
            vol_avg_10d   = cached["vol_avg_10d"]
            std_20d_pct   = cached.get("std_20d_pct", 0.0) or 0.0
            std_20d_pts   = cached.get("std_20d_pts", 0.0) or 0.0
            cmp           = live_price
            latest_volume = live_volume or 0.0
        else:
            df = provider.fetch_historical(symbol, exchange, instrument_token)
            if df is None or df.empty:
                return None

            metrics = compute_metrics(df)
            if metrics is None:
                return None

            high_5y       = metrics["high_5y"]
            high_date     = metrics["high_date"]
            vol_avg_10d   = metrics["vol_avg_10d"]
            std_20d_pct   = metrics.get("std_20d_pct", 0.0) or 0.0
            std_20d_pts   = metrics.get("std_20d_pts", 0.0) or 0.0
            cmp           = live_price if live_price is not None else metrics["cmp"]
            latest_volume = live_volume if live_volume is not None else metrics["latest_volume"]

            set_cached(symbol, exchange, high_5y, high_date, vol_avg_10d,
                       high_52w=metrics.get("high_52w", 0.0),
                       std_20d_pct=std_20d_pct, std_20d_pts=std_20d_pts)

        # Minimum traded value filter
        if latest_volume <= 0:
            return None
        traded_value = latest_volume * cmp
        if traded_value < get_min_traded_value():
            return None

        # Condition 1 — proximity
        proximity = check_proximity(cmp, high_5y)
        if not proximity["passed"]:
            return None

        # Condition 2 — volume
        volume_check = check_volume(latest_volume, cmp)
        if not volume_check["passed"]:
            return None

        tag = "alert" if proximity["tag"] == "new_high" else "near"
        diff_pct = ((cmp - high_5y) / high_5y) * 100

        return {
            "exchange":          exchange,
            "symbol":            symbol,
            "company":           company,
            "cmp":               cmp,
            "high_5y":           high_5y,
            "high_date":         high_date,
            "diff_pct":          diff_pct,
            "turnover":          traded_value,
            "tag":               tag,
            "proximity_tag":     proximity["tag"],
            "proximity_label":   proximity["label"],
            "proximity_threshold": proximity["threshold_passed"],
            "distance_pct":      proximity["distance_pct"],
            "volume_passed":     volume_check["passed"],
            "volume_ratio":      volume_check.get("traded_value", 0),
            "volume_label":      volume_check["label"],
            "latest_volume":     latest_volume,
            "vol_avg_10d":       vol_avg_10d,
            "std_20d_pct":       std_20d_pct,
            "std_20d_pts":       std_20d_pts,
        }

    except Exception as e:
        logger.error(f"Screen failed for {symbol}: {e}")
        return None