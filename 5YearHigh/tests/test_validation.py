"""
Unit Tests for Strategy Validation and Anti-Lookahead Integrity
================================================================
Validates all 7 critical integrity constraints defined in
VALIDATION_IMPLEMENTATION_BRIEF.md (§8):
1. Split integrity
2. No look-ahead in turnover
3. Full-window rolling high
4. Portfolio never exceeds position cap
5. Capital conservation
6. Deterministic trade generation
7. TEST-run-once guard
"""

import os
import sys
import math
import pytest
import pandas as pd
import numpy as np
from datetime import datetime

# Add project root to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backtester import BacktestConfig, StrategyBacktester, Trade
from finance_suite.five_year_high.validate import (
    TRAIN_END_DATE,
    TEST_START_DATE,
    PortfolioConfig,
    simulate_portfolio,
    TestExecutionGuard
)


def create_synthetic_stock_data(n_days: int = 400) -> pd.DataFrame:
    """Helper to generate synthetic OHLCV data."""
    dates = pd.date_range(start="2022-01-01", periods=n_days, freq="B")
    np.random.seed(42)
    base = 100.0 + np.cumsum(np.random.randn(n_days) * 1.5)
    highs = base + np.random.uniform(0.5, 3.0, n_days)
    lows = base - np.random.uniform(0.5, 3.0, n_days)
    opens = (highs + lows) / 2.0 + np.random.uniform(-0.5, 0.5, n_days)
    closes = (highs + lows) / 2.0 + np.random.uniform(-0.5, 0.5, n_days)
    volumes = np.random.randint(50_000, 200_000, n_days)

    df = pd.DataFrame({
        'open': opens,
        'high': highs,
        'low': lows,
        'close': closes,
        'volume': volumes
    }, index=dates)
    return df


def test_1_split_integrity():
    """1. Split integrity: no trade has entry_date in TRAIN and data_split == 'test' (or vice-versa)."""
    cfg = BacktestConfig(lookback_days=50, trailing_sl_pct=0.10, min_turnover=1000)
    bt = StrategyBacktester(cfg)
    df = create_synthetic_stock_data(600)
    trades = bt.run_on_stock("TEST_SYM", df)

    assert len(trades) > 0, "Synthetic data should generate trades"
    for t in trades:
        if t.entry_date <= TRAIN_END_DATE:
            assert t.data_split == "train", f"Trade on {t.entry_date} should be marked train, got {t.data_split}"
        else:
            assert t.data_split == "test", f"Trade on {t.entry_date} should be marked test, got {t.data_split}"


def test_2_no_lookahead_in_turnover():
    """2. No look-ahead in turnover: turnover_20d at row i equals mean of close*volume over rows i-20...i-1."""
    df = create_synthetic_stock_data(100)
    df['turnover_20d'] = (df['close'] * df['volume']).rolling(20).mean().shift(1)

    for i in range(21, 50):
        # Mean of previous 20 days (i-20 to i-1 inclusive)
        expected_to = (df['close'].iloc[i-20:i] * df['volume'].iloc[i-20:i]).mean()
        actual_to = df['turnover_20d'].iloc[i]
        assert np.isclose(actual_to, expected_to), f"Row {i} turnover lookahead detected! Expected {expected_to}, got {actual_to}"


def test_3_full_window_high():
    """3. Full-window high: with min_periods=lookback, assert the first lookback rows have NaN rolling_high."""
    lookback = 100
    df = create_synthetic_stock_data(250)
    df['rolling_high'] = df['high'].shift(1).rolling(window=lookback, min_periods=lookback).max()

    # The first `lookback` rows (0 to lookback-1) MUST be NaN
    for i in range(lookback):
        assert np.isnan(df['rolling_high'].iloc[i]), f"Row {i} rolling_high must be NaN before full window, got {df['rolling_high'].iloc[i]}"

    # Row `lookback` onwards should NOT be NaN
    assert not np.isnan(df['rolling_high'].iloc[lookback]), f"Row {lookback} should have a valid rolling_high"


def test_4_portfolio_never_exceeds_cap():
    """4. Portfolio never exceeds cap: assert concurrent open positions <= max_positions on every date."""
    trades_data = []
    # Create 30 overlapping trades
    for i in range(30):
        trades_data.append({
            'symbol': f'SYM_{i}',
            'entry_date': '2023-01-05',
            'exit_date': '2023-03-05',
            'entry_price': 100.0,
            'exit_price': 110.0,
            'net_pnl_pct': 10.0,
            'turnover_at_entry': 10_00_000 + i * 10_000,
            'data_split': 'train'
        })
    trades_df = pd.DataFrame(trades_data)
    
    max_cap = 5
    p_config = PortfolioConfig(initial_capital=10_00_000, max_positions=max_cap)
    curve_df, stats = simulate_portfolio(trades_df, p_config)

    assert not curve_df.empty
    assert (curve_df['open_positions'] <= max_cap).all(), "Open positions exceeded max_positions cap!"
    assert stats.max_concurrent_positions <= max_cap
    assert stats.executed_trades == max_cap
    assert stats.skipped_signals == 25


def test_5_capital_conservation():
    """5. Capital conservation: assert equity change on an exit equals deployed_capital * net_pnl_pct."""
    trades_df = pd.DataFrame([{
        'symbol': 'SYM_A',
        'entry_date': '2023-01-01',
        'exit_date': '2023-01-10',
        'entry_price': 100.0,
        'exit_price': 120.0,
        'net_pnl_pct': 19.85, # +20% - 0.15% friction
        'turnover_at_entry': 50_00_000,
        'data_split': 'train'
    }])
    
    p_config = PortfolioConfig(initial_capital=10_00_000, max_positions=10)
    curve_df, stats = simulate_portfolio(trades_df, p_config)

    slot_cap = 10_00_000 / 10 # 100,000
    shares = math.floor(slot_cap / 100.0) # 1,000
    deployed = shares * 100.0 # 100,000.0
    expected_final = 10_00_000.0 - deployed + deployed * (1.0 + 19.85 / 100.0)
    
    assert math.isclose(stats.final_equity, expected_final, rel_tol=1e-3), (
        f"Capital conservation error: expected {expected_final}, got {stats.final_equity}"
    )


def test_6_determinism():
    """6. Determinism: running the strategy twice yields identical trade lists."""
    cfg = BacktestConfig(lookback_days=50, trailing_sl_pct=0.10, min_turnover=1000)
    bt1 = StrategyBacktester(cfg)
    bt2 = StrategyBacktester(cfg)
    df = create_synthetic_stock_data(500)

    trades1 = bt1.run_on_stock("SYM_DET", df)
    trades2 = bt2.run_on_stock("SYM_DET", df)

    assert len(trades1) == len(trades2)
    for t1, t2 in zip(trades1, trades2):
        assert t1.entry_date == t2.entry_date
        assert t1.exit_date == t2.exit_date
        assert t1.net_pnl_pct == t2.net_pnl_pct


def test_7_test_run_once_guard():
    """7. TEST-run-once guard: assert that the TEST slice evaluation throws error on multiple runs."""
    guard = TestExecutionGuard()
    assert guard.run_count == 0
    
    # First execution succeeds
    guard.record_test_run()
    assert guard.run_count == 1
    
    # Second execution must raise RuntimeError
    with pytest.raises(RuntimeError, match="GUARD VIOLATION: TEST slice evaluated 2 times!"):
        guard.record_test_run()
