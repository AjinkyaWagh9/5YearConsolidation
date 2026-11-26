import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from Backtest.engine import run_symbol, run_symbol_all_combos


def _signals_df(rows, signal_days):
    # rows: list of (open, high, low, close); signal_days: set of int indices
    idx = pd.bdate_range("2020-01-01", periods=len(rows), name="Date")
    df = pd.DataFrame(
        {"open": [r[0] for r in rows], "high": [r[1] for r in rows],
         "low": [r[2] for r in rows], "close": [r[3] for r in rows],
         "volume": [1_000_000] * len(rows)},
        index=idx,
    )
    df["is_signal"] = [i in signal_days for i in range(len(rows))]
    return df


def test_single_trade_enters_next_day_open():
    # signal on day 0 -> enter day 1 open (100), target +10% hit day 2.
    rows = [(50, 55, 49, 54), (100, 101, 99, 100), (100, 112, 100, 111)]
    df = _signals_df(rows, {0})
    trades = run_symbol("TEST", df, sl_pct=0.05, target_pct=0.10, holding_days=30, friction_pct=0.0015)
    assert len(trades) == 1
    t = trades[0]
    assert t.entry_price == 100.0
    assert t.entry_date == "2020-01-02"
    assert t.exit_reason == "target"
    assert t.symbol == "TEST"


def test_no_overlapping_positions():
    # signals on day 0 and day 1; the day-0 trade is still open on day 1 -> day-1 signal ignored.
    rows = [(50, 55, 49, 54), (100, 101, 99, 100), (100, 101, 99, 100),
            (100, 101, 99, 100), (100, 112, 100, 111)]
    df = _signals_df(rows, {0, 1})
    trades = run_symbol("TEST", df, sl_pct=0.05, target_pct=0.10, holding_days=30, friction_pct=0.0015)
    assert len(trades) == 1  # only one position at a time


def test_all_combos_returns_keyed_dict():
    rows = [(50, 55, 49, 54), (100, 101, 99, 100), (100, 112, 100, 111)]
    df = _signals_df(rows, {0})
    combos = [(10, 0.10), (30, 0.12)]
    res = run_symbol_all_combos("TEST", df, combos, sl_pct=0.05, friction_pct=0.0015)
    assert set(res.keys()) == {(10, 0.10), (30, 0.12)}
    assert all(len(v) == 1 for v in res.values())


def test_all_combos_with_3tuples():
    rows = [(50, 55, 49, 54), (100, 101, 99, 100), (100, 112, 100, 111)]
    df = _signals_df(rows, {0})
    combos = [(10, 0.10, 0.04), (30, 0.12, 0.08)]
    res = run_symbol_all_combos("TEST", df, combos, friction_pct=0.0015)
    assert set(res.keys()) == {(10, 0.10, 0.04), (30, 0.12, 0.08)}
    assert all(len(v) == 1 for v in res.values())

