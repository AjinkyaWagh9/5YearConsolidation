import sys
import os
from pathlib import Path
from datetime import datetime, timedelta
import pandas as pd
import pytest

# Make the finance_suite package importable
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root -> finance_suite

from finance_suite.five_year_high.config import get_lookback_days, set_lookback_days, DEFAULT_LOOKBACK_DAYS
from finance_suite.five_year_high.engine import compute_metrics, check_proximity
from finance_suite.five_year_high.db import (
    init_db, bulk_save_stock_history, recompute_cached_highs,
    get_cached, get_all_cached_for_exchange
)


def test_config_lookback_days():
    # Test setting and getting lookback days
    set_lookback_days(200)
    assert get_lookback_days() == 200

    set_lookback_days(30)
    assert get_lookback_days() == 30

    # Test clamping minimum to 1
    set_lookback_days(-5)
    assert get_lookback_days() == 1

    # Reset
    set_lookback_days(DEFAULT_LOOKBACK_DAYS)


def test_compute_metrics_dynamic_lookback():
    # Create synthetic OHLCV dataframe covering 400 days
    today = datetime.today()
    dates = [today - timedelta(days=i) for i in reversed(range(400))]
    
    # Let price have an old high at 300 days ago (price=500), and recent high at 15 days ago (price=350)
    highs = []
    for d in dates:
        days_ago = (today - d).days
        if days_ago == 300:
            highs.append(500.0)
        elif days_ago == 15:
            highs.append(350.0)
        else:
            highs.append(200.0)

    df = pd.DataFrame({
        "Date": dates,
        "Open": highs,
        "High": highs,
        "Low": [h - 10 for h in highs],
        "Close": highs,
        "Volume": [10000] * len(highs),
    })

    # Test with 30 days lookback -> high should be 350.0
    metrics_30 = compute_metrics(df, lookback_days=30)
    assert metrics_30 is not None
    assert metrics_30["high_5y"] == 350.0

    # Test with 365 days lookback -> high should be 500.0
    metrics_365 = compute_metrics(df, lookback_days=365)
    assert metrics_365 is not None
    assert metrics_365["high_5y"] == 500.0


def test_db_recompute_cached_highs():
    init_db()
    today = datetime.today()
    
    # Construct synthetic candle series: [date_str, high, close, volume]
    candles_test = []
    for i in reversed(range(500)):
        d_str = (today - timedelta(days=i)).strftime("%Y-%m-%d")
        if i == 350:
            h = 800.0
        elif i == 45:
            h = 600.0
        elif i == 10:
            h = 400.0
        else:
            h = 250.0
        candles_test.append([d_str, h, h - 5, 50000])

    # Save to history
    bulk_save_stock_history([{
        "symbol": "TEST_STOCK",
        "exchange": "NSE",
        "candles": candles_test,
    }])

    # Recompute for 30 days lookback (includes day 10 with high 400, but not day 45)
    res_30 = recompute_cached_highs(lookback_days=30, exchange="NSE")
    assert "TEST_STOCK" in res_30
    assert res_30["TEST_STOCK"]["high_5y"] == 400.0

    cached_30 = get_cached("TEST_STOCK", "NSE")
    assert cached_30 is not None
    assert cached_30["high_5y"] == 400.0

    # Recompute for 100 days lookback (includes day 45 with high 600)
    res_100 = recompute_cached_highs(lookback_days=100, exchange="NSE")
    assert res_100["TEST_STOCK"]["high_5y"] == 600.0
    cached_100 = get_cached("TEST_STOCK", "NSE")
    assert cached_100["high_5y"] == 600.0

    # Recompute for 400 days lookback (includes day 350 with high 800)
    res_400 = recompute_cached_highs(lookback_days=400, exchange="NSE")
    assert res_400["TEST_STOCK"]["high_5y"] == 800.0
    cached_400 = get_cached("TEST_STOCK", "NSE")
    assert cached_400["high_5y"] == 800.0


def test_check_proximity():
    # Test CMP at or above period high
    res_at = check_proximity(100.0, 100.0)
    assert res_at["passed"] is True
    assert res_at["tag"] == "new_high"

    # Test CMP within 2% of period high
    res_near = check_proximity(98.5, 100.0)
    assert res_near["passed"] is True
    assert res_near["tag"] == "within_2"

    # Test CMP below 5% of period high
    res_below = check_proximity(90.0, 100.0)
    assert res_below["passed"] is False
    assert res_below["tag"] == "below"
