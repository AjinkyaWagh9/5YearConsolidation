import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from Backtest.run_backtest import load_symbol, run


def _write_symbol(data_dir: Path, symbol: str, n: int):
    idx = pd.bdate_range("2016-01-04", periods=n, name="Date")
    high = np.full(n, 100.0)
    high[-1] = 130.0  # breakout on the last day
    df = pd.DataFrame(
        {"open": np.full(n, 99.0), "high": high, "low": np.full(n, 98.0),
         "close": high, "volume": np.full(n, 3_000_000.0)},
        index=idx,
    )
    # ensure a next-day bar exists so the breakout can be entered
    extra = pd.DataFrame(
        {"open": [130.0], "high": [145.0], "low": [129.0], "close": [144.0],
         "volume": [3_000_000.0]},
        index=pd.bdate_range(idx[-1] + pd.offsets.BDay(1), periods=1, name="Date"),
    )
    df = pd.concat([df, extra])
    df.to_parquet(data_dir / f"{symbol}_daily.parquet")


def test_load_symbol_missing_returns_none(tmp_path):
    assert load_symbol(tmp_path, "NOPE") is None


def test_run_writes_outputs(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    out_dir = tmp_path / "out"
    _write_symbol(data_dir, "TESTCO", 1252)
    summary = run(
        data_dir=data_dir, out_dir=out_dir,
        combos=[(10, 0.10), (30, 0.12)],
        sl_pct=0.05, min_turnover=100_000_000, lookback=1250, friction_pct=0.0015,
    )
    assert (out_dir / "summary.csv").exists()
    assert (out_dir / "trades_h10_t10.csv").exists()
    assert (out_dir / "trades_h30_t12.csv").exists()
    assert len(summary) == 2
    assert summary["n_trades"].sum() >= 1
