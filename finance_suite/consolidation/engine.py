"""
Consolidation — Quantitative Engine (engine.py)
==============================================
Implements the core quantitative pipeline described in logic.md:
1. Liquidity filter (30-day average volume)
2. Macro peak & drawdown check (Lookback 1Y-5Y, drop threshold, recovery guard)
3. Base consolidation window (30/60/90 trading days)
4. Corridor construction (±20% around mean) & >=95% close-price tolerance
5. Technical indicators (10 DMA vs 21 DMA crossover, % to breakout)
"""

from __future__ import annotations

import logging
from typing import Optional, Dict, Any, List
import pandas as pd
import numpy as np

logger = logging.getLogger("consolidation.engine")


def evaluate_base_candidate(
    df: pd.DataFrame,
    symbol: str = "",
    lookback_days: int = 756,      # 1Y=252, 2Y=504, 3Y=756, 5Y=1260
    min_drop_pct: float = 0.50,    # 30% - 70%
    base_window_days: int = 60,    # 30, 60, 90 trading days
    band_pct: float = 0.20,        # ±20% corridor
    tolerance_pct: float = 0.95,   # 95% closes within corridor
    min_avg_turnover: float = 0.0, # 30D average turnover threshold (₹: Close * Volume)
    min_avg_volume: int = 0,       # Optional 30D average share volume threshold
    min_price: float = 50.0,       # Floor price filter: no stocks below ₹50
    recovery_guard_ratio: float = 1.0, # Guard: current_drop >= min_drop_pct * recovery_guard_ratio
) -> Optional[Dict[str, Any]]:
    """
    Evaluates whether an equity historical DataFrame qualifies as a consolidating Fallen Giant.
    Expects df to have DatetimeIndex or datetime column and columns: ['High', 'Low', 'Close', 'Volume']
    (optionally 'Open').
    """
    if df is None or len(df) < base_window_days or len(df) < min(lookback_days, 252):
        return None

    # Ensure columns exist
    required_cols = {"High", "Low", "Close", "Volume"}
    if not required_cols.issubset(set(df.columns)):
        return None

    # Ensure index is datetime-like for idxmax / sorting
    if not isinstance(df.index, pd.DatetimeIndex):
        if "Date" in df.columns or "date" in df.columns:
            date_col = "Date" if "Date" in df.columns else "date"
            df = df.copy()
            df[date_col] = pd.to_datetime(df[date_col])
            df = df.set_index(date_col)
        else:
            df = df.copy()
            df.index = pd.to_datetime(df.index)

    # 1. Liquidity & Turnover Pre-filter
    vol_series = df["Volume"].dropna()
    close_series = df["Close"].dropna()
    common_idx = vol_series.index.intersection(close_series.index)

    if len(vol_series) < 30:
        avg_vol_30 = float(vol_series.mean()) if len(vol_series) > 0 else 0.0
    else:
        avg_vol_30 = float(vol_series.iloc[-30:].mean())

    turnover_series = (close_series.loc[common_idx] * vol_series.loc[common_idx]).dropna()
    if len(turnover_series) < 30:
        avg_turnover_30 = float(turnover_series.mean()) if len(turnover_series) > 0 else 0.0
    else:
        avg_turnover_30 = float(turnover_series.iloc[-30:].mean())

    if min_avg_turnover > 0 and avg_turnover_30 < min_avg_turnover:
        return None
    if min_avg_volume > 0 and avg_vol_30 < min_avg_volume:
        return None

    # 2. Slice Lookback Period for Macro Peak
    lookback_df = df.iloc[-lookback_days:]
    if lookback_df.empty:
        return None

    peak_high = float(lookback_df["High"].max())
    if peak_high <= 0:
        return None
    peak_date = lookback_df["High"].idxmax()

    # Calculate post-peak trough
    post_peak_df = lookback_df.loc[peak_date:]
    trough_low = float(post_peak_df["Low"].min())
    if trough_low <= 0:
        return None

    max_drop = (peak_high - trough_low) / peak_high

    cmp = float(df["Close"].iloc[-1])
    if cmp <= 0:
        return None
    # Price floor filter: reject stocks trading below ₹50
    if min_price > 0 and cmp < min_price:
        return None

    current_drop = (peak_high - cmp) / peak_high

    # Macro conditions: Both max drop and current drop must satisfy the minimum drop threshold
    min_current_drop = min_drop_pct * recovery_guard_ratio
    if max_drop < min_drop_pct or current_drop < min_current_drop:
        return None

    # 3. Base Window Extraction & Corridor Construction
    base_df = df.iloc[-base_window_days:]
    mean_close = float(base_df["Close"].mean())
    if mean_close <= 0:
        return None

    lower_boundary = mean_close * (1.0 - band_pct)
    upper_boundary = mean_close * (1.0 + band_pct)

    # 4. Outlier Tolerance Check (Only Close prices evaluated)
    closes = base_df["Close"]
    min_close = float(closes.min())
    max_close = float(closes.max())
    in_range_count = int(((closes >= lower_boundary) & (closes <= upper_boundary)).sum())
    in_range_ratio = in_range_count / float(base_window_days)

    if in_range_ratio < tolerance_pct:
        return None

    # CMP must be actively within the base corridor
    if not (lower_boundary <= cmp <= upper_boundary):
        return None

    # 5. Technical Indicators
    # 10 DMA & 21 DMA
    dma_10 = float(df["Close"].rolling(10).mean().iloc[-1])
    dma_21 = float(df["Close"].rolling(21).mean().iloc[-1])
    dma_bullish = bool(dma_10 > dma_21)

    # Distance to upper breakout boundary
    pct_to_boundary = ((upper_boundary - cmp) / cmp) * 100.0

    # Distance of CMP to Max Close (Max C) of base window
    pct_to_max_c = ((max_close - cmp) / cmp) * 100.0

    # Distance of CMP to Peak price
    pct_to_peak = ((peak_high - cmp) / cmp) * 100.0

    peak_date_str = peak_date.strftime("%Y-%m-%d") if hasattr(peak_date, "strftime") else str(peak_date)[:10]

    stage = "Buy Trigger 🟢" if cmp >= max_close else "Consolidating"

    return {
        "Symbol": symbol.replace(".NS", "").replace(".BO", "").strip(),
        "RawSymbol": symbol,
        "Peak High": round(peak_high, 2),
        "Peak Date": peak_date_str,
        "CMP": round(cmp, 2),
        "Drop %": round(current_drop * 100.0, 1),
        "Max Drop %": round(max_drop * 100.0, 1),
        "Base Mean": round(mean_close, 2),
        "Base Low": round(lower_boundary, 2),
        "Base High": round(upper_boundary, 2),
        "Base Range": f"₹{lower_boundary:.2f} – ₹{upper_boundary:.2f}",
        "Min Close": round(min_close, 2),
        "Max Close": round(max_close, 2),
        "In-Range %": round(in_range_ratio * 100.0, 1),
        "To Breakout %": round(pct_to_boundary, 1),
        "To Max C %": round(pct_to_max_c, 1),
        "To Peak %": round(pct_to_max_c, 1),
        "Peak Distance %": round(pct_to_peak, 1),
        "30D Avg Vol": int(avg_vol_30),
        "30D Avg Turnover": round(avg_turnover_30, 2),
        "DMA 10 > 21": "✅" if dma_bullish else "❌",
        "DMA 10": round(dma_10, 2),
        "DMA 21": round(dma_21, 2),
        "Stage": stage,
    }


def update_candidate_live(
    candidate: Dict[str, Any],
    live_cmp: float,
    proximity_alert_pct: float = 2.0,
) -> tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """
    Updates a qualifying candidate with real-time CMP from Zerodha Kite tick.
    Returns:
        (updated_candidate, alert_dict_or_None)
    """
    updated = dict(candidate)
    if live_cmp <= 0:
        return updated, None

    updated["CMP"] = round(float(live_cmp), 2)
    peak_high = float(updated["Peak High"])
    base_high = float(updated["Base High"])
    base_low = float(updated["Base Low"])
    max_close = float(updated.get("Max Close", base_high))

    # Update drop % from peak
    current_drop = ((peak_high - live_cmp) / peak_high) * 100.0
    updated["Drop %"] = round(current_drop, 1)

    # Update % to breakout boundary
    pct_to_boundary = ((base_high - live_cmp) / live_cmp) * 100.0
    updated["To Breakout %"] = round(pct_to_boundary, 1)

    # Update % distance to Max Close (Max C)
    pct_to_max_c = ((max_close - live_cmp) / live_cmp) * 100.0
    updated["To Max C %"] = round(pct_to_max_c, 1)
    updated["To Peak %"] = round(pct_to_max_c, 1)

    # Update % distance to peak price
    pct_to_peak = ((peak_high - live_cmp) / live_cmp) * 100.0
    updated["Peak Distance %"] = round(pct_to_peak, 1)

    alert_info = None

    if live_cmp > base_high:
        updated["Stage"] = "Breakout! 🚀"
        alert_info = {
            "symbol": updated["Symbol"],
            "type": "BREAKOUT",
            "title": f"🚀 Breakout Alert: {updated['Symbol']}",
            "message": f"{updated['Symbol']} breached Upper Base (₹{base_high:.2f}) at CMP ₹{live_cmp:.2f} (+{abs(pct_to_boundary):.1f}%)",
            "cmp": live_cmp,
            "boundary": base_high,
        }
    elif live_cmp >= max_close:
        updated["Stage"] = "Buy Trigger 🟢"
        alert_info = {
            "symbol": updated["Symbol"],
            "type": "BUY_TRIGGER",
            "title": f"🟢 Buy Trigger: {updated['Symbol']}",
            "message": f"{updated['Symbol']} reached Max Close (₹{max_close:.2f}) at CMP ₹{live_cmp:.2f}",
            "cmp": live_cmp,
            "boundary": max_close,
        }
    elif live_cmp < base_low:
        updated["Stage"] = "Breakdown 🔻"
    else:
        updated["Stage"] = "Consolidating"
        if 0.0 <= pct_to_boundary <= proximity_alert_pct:
            alert_info = {
                "symbol": updated["Symbol"],
                "type": "APPROACHING_BREAKOUT",
                "title": f"⚡ Near Breakout: {updated['Symbol']}",
                "message": f"{updated['Symbol']} is {pct_to_boundary:.1f}% from Upper Base (₹{base_high:.2f}) at CMP ₹{live_cmp:.2f}",
                "cmp": live_cmp,
                "boundary": base_high,
            }

    return updated, alert_info
