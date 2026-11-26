import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from Backtest.signals import compute_signals


def _make_df(n, high_start=100.0, step=0.0, volume=1_000_000, close=None):
    idx = pd.bdate_range("2016-01-04", periods=n, name="Date")
    high = np.array([high_start + step * i for i in range(n)], dtype=float)
    low = high - 1.0
    open_ = high - 0.5
    close_arr = high if close is None else np.full(n, close, dtype=float)
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close_arr,
         "volume": np.full(n, volume, dtype=float)},
        index=idx,
    )


def test_no_signal_before_full_lookback():
    df = _make_df(50, step=1.0)  # rising highs but < lookback rows
    out = compute_signals(df, lookback=1250, min_turnover=0)
    assert out["is_signal"].sum() == 0


def test_breakout_with_volume_triggers_signal():
    # 1251 flat days at high=100, then one day breaking to 101 with big turnover.
    df = _make_df(1251, high_start=100.0, step=0.0, volume=1_000_000)
    df.iloc[-1, df.columns.get_loc("high")] = 101.0
    df.iloc[-1, df.columns.get_loc("close")] = 100.5
    df.iloc[-1, df.columns.get_loc("volume")] = 2_000_000  # turnover 100.5*2e6 = 2.01e8
    out = compute_signals(df, lookback=1250, min_turnover=100_000_000)
    assert bool(out["is_signal"].iloc[-1]) is True


def test_breakout_without_volume_is_filtered():
    df = _make_df(1251, high_start=100.0, step=0.0, volume=100)  # tiny turnover
    df.iloc[-1, df.columns.get_loc("high")] = 101.0
    out = compute_signals(df, lookback=1250, min_turnover=100_000_000)
    assert bool(out["is_signal"].iloc[-1]) is False


def test_no_lookahead_uses_prior_window():
    # A new all-time high on day t must compare against highs strictly before t.
    df = _make_df(1251, high_start=100.0, step=0.0, volume=2_000_000)
    df.iloc[-1, df.columns.get_loc("high")] = 100.0  # equals prior high, not above
    out = compute_signals(df, lookback=1250, min_turnover=0)
    # high == rolling_high(prior) -> counts as at/above -> signal True
    assert bool(out["is_signal"].iloc[-1]) is True
