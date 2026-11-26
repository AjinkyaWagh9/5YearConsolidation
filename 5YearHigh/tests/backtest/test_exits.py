import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from Backtest.exits import simulate_exit


def _arrays(rows):
    # rows: list of (open, high, low, close)
    idx = pd.bdate_range("2020-01-01", periods=len(rows), name="Date")
    o = np.array([r[0] for r in rows], float)
    h = np.array([r[1] for r in rows], float)
    l = np.array([r[2] for r in rows], float)
    c = np.array([r[3] for r in rows], float)
    return o, h, l, c, idx


def test_target_hit():
    o, h, l, c, d = _arrays([(100, 101, 99, 100), (100, 112, 100, 111)])
    r = simulate_exit(o, h, l, c, d, 0, 100.0, 0.05, 0.10, 30, 0.0015)
    assert r["exit_reason"] == "target"
    assert r["exit_price"] == 110.0          # tgt_level 100*1.10
    assert r["days_held"] == 1
    assert round(r["gross_pnl_pct"], 4) == 10.0
    assert round(r["net_pnl_pct"], 4) == 9.85


def test_stop_hit():
    o, h, l, c, d = _arrays([(100, 101, 94, 96)])
    r = simulate_exit(o, h, l, c, d, 0, 100.0, 0.05, 0.10, 30, 0.0015)
    assert r["exit_reason"] == "stop_loss"
    assert r["exit_price"] == 95.0           # sl_level 100*0.95
    assert round(r["gross_pnl_pct"], 4) == -5.0


def test_stop_priority_when_bar_spans_both():
    # Bar low <= SL and high >= target on the same day -> SL wins.
    o, h, l, c, d = _arrays([(100, 115, 90, 100)])
    r = simulate_exit(o, h, l, c, d, 0, 100.0, 0.05, 0.10, 30, 0.0015)
    assert r["exit_reason"] == "stop_loss"
    assert r["exit_price"] == 95.0


def test_gap_down_fills_at_open():
    o, h, l, c, d = _arrays([(100, 100, 100, 100), (90, 92, 88, 91)])
    r = simulate_exit(o, h, l, c, d, 0, 100.0, 0.05, 0.10, 30, 0.0015)
    assert r["exit_reason"] == "stop_loss"
    assert r["exit_price"] == 90.0           # opened below SL -> fill at open


def test_time_exit_at_close():
    # Never hits SL or target within holding cap of 2 -> exit at close of bar 2.
    o, h, l, c, d = _arrays([(100, 101, 99, 100), (100, 102, 99, 101), (100, 103, 99, 102)])
    r = simulate_exit(o, h, l, c, d, 0, 100.0, 0.05, 0.10, 2, 0.0015)
    assert r["exit_reason"] == "time"
    assert r["exit_idx"] == 2
    assert r["exit_price"] == 102.0
    assert r["days_held"] == 2
