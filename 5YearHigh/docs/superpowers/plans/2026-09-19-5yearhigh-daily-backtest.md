# 5-Year-High Daily Backtest Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a daily-bar backtest of the 5-year-high breakout strategy that sweeps holding-period × profit-target combos and outputs per-combo trade logs plus a summary comparison table.

**Architecture:** A two-phase engine. Phase 1 computes the rolling 5Y high, turnover, and boolean signal flags per symbol (shared across combos). Phase 2 walks each symbol chronologically for each parameter combo, entering flat positions at the next day's open and simulating daily-bar exits (SL-priority, first-hit) until stop, target, or the holding cap. Results aggregate into per-combo statistics.

**Tech Stack:** Python 3.13, pandas 2.3, pyarrow 21, numpy 2.3, pytest 9.

## Global Constraints

- Data source: `historical/` only (full 10.7y); never `cache/`. Root: `/Users/ajinkyawagh/Desktop/STARTUP/Inside Box Strategy/data`
- Interval: daily only. File pattern `SYMBOL_daily.parquet`, `Date` DatetimeIndex, columns `open, high, low, close, volume`.
- 5Y-high lookback: **1250** trading sessions, `.shift(1)` (no look-ahead).
- Volume gate: signal-day `close * volume >= 100_000_000` (₹10 cr).
- Entry: **next trading day's open** after a signal.
- Stop loss: **5%** fixed. Targets: **0.10 and 0.12**. Holding caps: **10, 15, 20, 30** trading sessions after entry.
- Exit priority: within a bar, **stop loss before target** (conservative tie rule).
- Friction: **0.15%** roundtrip → subtract 0.15 percentage points from gross PnL%.
- Position model: per-trade, one position per symbol at a time, re-entry allowed after exit.
- Universe: equities only (drop indices/ETFs/bonds).
- **No git** in this project — the "Checkpoint" step runs tests instead of committing.
- Tests: pytest, place under `tests/backtest/`, import package via `sys.path` insertion of project root.

---

### Task 1: Package scaffold + config + equity universe filter

**Files:**
- Create: `Backtest/__init__.py` (empty)
- Create: `Backtest/config.py`
- Create: `Backtest/universe.py`
- Test: `tests/backtest/test_universe.py`

**Interfaces:**
- Produces:
  - `config.HISTORICAL_DIR: Path`, `config.MIN_TURNOVER: int` (100_000_000), `config.LOOKBACK_SESSIONS: int` (1250), `config.SL_PCT: float` (0.05), `config.FRICTION_PCT: float` (0.0015), `config.HOLDING_PERIODS: list[int]` ([10,15,20,30]), `config.TARGETS: list[float]` ([0.10, 0.12])
  - `universe.is_tradeable_equity(symbol: str) -> bool`
  - `universe.list_equity_symbols(data_dir: Path) -> list[str]` — scans `*_daily.parquet`, strips the `_daily` suffix, returns sorted symbols where `is_tradeable_equity` is True.

- [x] **Step 1: Write the failing test**

```python
# tests/backtest/test_universe.py
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from Backtest.universe import is_tradeable_equity


def test_accepts_plain_equity_symbols():
    for sym in ["SAIL", "RELIANCE", "INFY", "TCS", "COCHINSHIP"]:
        assert is_tradeable_equity(sym) is True


def test_rejects_indices():
    for sym in ["NIFTY MIDSML 400", "NIFTY CPSE", "NIFTY FINSRV25 50", "SENSEX", "INDIA VIX"]:
        assert is_tradeable_equity(sym) is False


def test_rejects_etfs():
    for sym in ["BANK10BETF", "GOLDBEES", "LIQUIDCASE"]:
        assert is_tradeable_equity(sym) is False


def test_rejects_bonds_and_numeric_codes():
    for sym in ["971SCL28I-BC", "IIFLZC26-NN", "531301", "504176"]:
        assert is_tradeable_equity(sym) is False
```

- [x] **Step 2: Run test to verify it fails**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_universe.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'Backtest'`

- [x] **Step 3: Write minimal implementation**

```python
# Backtest/__init__.py
```

```python
# Backtest/config.py
from pathlib import Path

HISTORICAL_DIR = Path(
    "/Users/ajinkyawagh/Desktop/STARTUP/Inside Box Strategy/data/historical"
)
MIN_TURNOVER = 100_000_000        # ₹10 crore signal-day turnover
LOOKBACK_SESSIONS = 1250          # ~5 years of trading days
SL_PCT = 0.05                     # 5% stop loss
FRICTION_PCT = 0.0015             # 0.15% roundtrip
HOLDING_PERIODS = [10, 15, 20, 30]
TARGETS = [0.10, 0.12]
```

```python
# Backtest/universe.py
from pathlib import Path

# Substrings that mark a non-equity instrument (indices, ETFs, cash funds).
_BLOCK_SUBSTRINGS = ("NIFTY", "SENSEX", "VIX", "ETF", "BEES", "LIQUID")


def is_tradeable_equity(symbol: str) -> bool:
    s = symbol.upper()
    if any(tok in s for tok in _BLOCK_SUBSTRINGS):
        return False
    if "-" in s:              # bond/series codes e.g. 971SCL28I-BC
        return False
    if s.replace(" ", "").isdigit():   # BSE numeric scrip codes e.g. 531301
        return False
    return True


def list_equity_symbols(data_dir: Path) -> list[str]:
    symbols = []
    for f in Path(data_dir).glob("*_daily.parquet"):
        sym = f.name[: -len("_daily.parquet")]
        if is_tradeable_equity(sym):
            symbols.append(sym)
    return sorted(symbols)
```

- [x] **Step 4: Run test to verify it passes**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_universe.py -v`
Expected: PASS (4 tests)

- [x] **Step 5: Checkpoint**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/ -v`
Expected: all passing.

---

### Task 2: Trade model + signal computation

**Files:**
- Create: `Backtest/models.py`
- Create: `Backtest/signals.py`
- Test: `tests/backtest/test_signals.py`

**Interfaces:**
- Consumes: `config.LOOKBACK_SESSIONS`, `config.MIN_TURNOVER`
- Produces:
  - `models.Trade` dataclass with fields: `symbol: str, entry_date: str, entry_price: float, exit_date: str, exit_price: float, days_held: int, gross_pnl_pct: float, net_pnl_pct: float, mfe_pct: float, mae_pct: float, exit_reason: str`
  - `signals.compute_signals(df: pd.DataFrame, lookback: int, min_turnover: float) -> pd.DataFrame` — returns a copy sorted by index with duplicate dates dropped, adding columns `rolling_high`, `turnover`, `is_signal` (bool). `is_signal[t]` is True when `high[t] >= rolling_high[t]` AND `turnover[t] >= min_turnover`. `rolling_high[t] = high.shift(1).rolling(lookback, min_periods=lookback).max()`. Rows without a full lookback window have `is_signal = False`.

- [x] **Step 1: Write the failing test**

```python
# tests/backtest/test_signals.py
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
```

- [x] **Step 2: Run test to verify it fails**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_signals.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'Backtest.signals'`

- [x] **Step 3: Write minimal implementation**

```python
# Backtest/models.py
from dataclasses import dataclass


@dataclass
class Trade:
    symbol: str
    entry_date: str
    entry_price: float
    exit_date: str
    exit_price: float
    days_held: int
    gross_pnl_pct: float
    net_pnl_pct: float
    mfe_pct: float
    mae_pct: float
    exit_reason: str
```

```python
# Backtest/signals.py
import pandas as pd


def compute_signals(df: pd.DataFrame, lookback: int, min_turnover: float) -> pd.DataFrame:
    out = df.sort_index()
    out = out[~out.index.duplicated(keep="first")].copy()
    out["rolling_high"] = (
        out["high"].shift(1).rolling(window=lookback, min_periods=lookback).max()
    )
    out["turnover"] = out["close"] * out["volume"]
    out["is_signal"] = (
        (out["high"] >= out["rolling_high"])
        & (out["turnover"] >= min_turnover)
        & out["rolling_high"].notna()
    )
    return out
```

- [x] **Step 4: Run test to verify it passes**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_signals.py -v`
Expected: PASS (4 tests)

- [x] **Step 5: Checkpoint**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/ -v`
Expected: all passing.

---

### Task 3: Single-trade exit simulation

**Files:**
- Create: `Backtest/exits.py`
- Test: `tests/backtest/test_exits.py`

**Interfaces:**
- Consumes: nothing from other tasks (pure numpy arrays in).
- Produces:
  - `exits.simulate_exit(opens, highs, lows, closes, dates, entry_idx, entry_price, sl_pct, target_pct, holding_days, friction_pct) -> dict`
  - Returns dict keys: `exit_idx: int, exit_date: str, exit_price: float, days_held: int, gross_pnl_pct: float, net_pnl_pct: float, mfe_pct: float, mae_pct: float, exit_reason: str`.
  - `dates` is an array-like of `Timestamp`; output dates are ISO `YYYY-MM-DD` strings.
  - Rules: evaluate bars `i` from `entry_idx` to `min(entry_idx + holding_days, n-1)`.
    `sl_level = entry_price*(1-sl_pct)`, `tgt_level = entry_price*(1+target_pct)`.
    Per bar, **check SL before target**:
      - if `lows[i] <= sl_level`: exit_reason `"stop_loss"`, `exit_price = min(opens[i], sl_level)` (gap-down fills at open).
      - elif `highs[i] >= tgt_level`: exit_reason `"target"`, `exit_price = max(opens[i], tgt_level)` (gap-up fills at open).
    If neither triggers by the last allowed bar: exit_reason `"time"`, `exit_price = closes[last]`.
    `days_held = exit_idx - entry_idx`.
    `mfe_pct = (max(highs[entry_idx..exit_idx])/entry_price - 1)*100`.
    `mae_pct = (min(lows[entry_idx..exit_idx])/entry_price - 1)*100`.
    `gross_pnl_pct = (exit_price/entry_price - 1)*100`.
    `net_pnl_pct = gross_pnl_pct - friction_pct*100`.

- [x] **Step 1: Write the failing test**

```python
# tests/backtest/test_exits.py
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
```

- [x] **Step 2: Run test to verify it fails**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_exits.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'Backtest.exits'`

- [x] **Step 3: Write minimal implementation**

```python
# Backtest/exits.py
def simulate_exit(opens, highs, lows, closes, dates, entry_idx, entry_price,
                  sl_pct, target_pct, holding_days, friction_pct) -> dict:
    n = len(closes)
    last = min(entry_idx + holding_days, n - 1)
    sl_level = entry_price * (1 - sl_pct)
    tgt_level = entry_price * (1 + target_pct)

    run_high = highs[entry_idx]
    run_low = lows[entry_idx]
    exit_idx = last
    exit_price = closes[last]
    exit_reason = "time"

    for i in range(entry_idx, last + 1):
        run_high = max(run_high, highs[i])
        run_low = min(run_low, lows[i])
        if lows[i] <= sl_level:
            exit_idx = i
            exit_price = min(opens[i], sl_level)
            exit_reason = "stop_loss"
            break
        if highs[i] >= tgt_level:
            exit_idx = i
            exit_price = max(opens[i], tgt_level)
            exit_reason = "target"
            break

    gross = (exit_price / entry_price - 1) * 100
    return {
        "exit_idx": exit_idx,
        "exit_date": dates[exit_idx].strftime("%Y-%m-%d"),
        "exit_price": float(exit_price),
        "days_held": exit_idx - entry_idx,
        "gross_pnl_pct": gross,
        "net_pnl_pct": gross - friction_pct * 100,
        "mfe_pct": (run_high / entry_price - 1) * 100,
        "mae_pct": (run_low / entry_price - 1) * 100,
        "exit_reason": exit_reason,
    }
```

- [x] **Step 4: Run test to verify it passes**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_exits.py -v`
Expected: PASS (5 tests)

- [x] **Step 5: Checkpoint**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/ -v`
Expected: all passing.

---

### Task 4: Per-symbol combo engine (chronological walk)

**Files:**
- Create: `Backtest/engine.py`
- Test: `tests/backtest/test_engine.py`

**Interfaces:**
- Consumes: `signals.compute_signals` output columns, `exits.simulate_exit`, `models.Trade`, `config`.
- Produces:
  - `engine.run_symbol(symbol, df_signals, sl_pct, target_pct, holding_days, friction_pct) -> list[Trade]` — walks chronologically. Uses `df_signals` (already has `is_signal`). For each signal at index `s` where the position is flat and `s+1 < n`: enter at `entry_idx = s+1`, `entry_price = open[s+1]`, call `simulate_exit`, build a `Trade`, then skip all signals until after `exit_idx` (one position per symbol). `entry_date = date[s+1]`.
  - `engine.run_symbol_all_combos(symbol, df_signals, combos, sl_pct, friction_pct) -> dict[tuple, list[Trade]]` where `combos` is a list of `(holding_days, target_pct)` tuples; key = that tuple.

- [x] **Step 1: Write the failing test**

```python
# tests/backtest/test_engine.py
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
```

- [x] **Step 2: Run test to verify it fails**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_engine.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'Backtest.engine'`

- [x] **Step 3: Write minimal implementation**

```python
# Backtest/engine.py
import numpy as np

from Backtest.exits import simulate_exit
from Backtest.models import Trade


def run_symbol(symbol, df_signals, sl_pct, target_pct, holding_days, friction_pct) -> list[Trade]:
    opens = df_signals["open"].values
    highs = df_signals["high"].values
    lows = df_signals["low"].values
    closes = df_signals["close"].values
    dates = df_signals.index
    is_signal = df_signals["is_signal"].values
    n = len(df_signals)

    trades: list[Trade] = []
    next_free = 0  # earliest index at which a new position may be opened

    for s in range(n):
        if not is_signal[s]:
            continue
        entry_idx = s + 1
        if entry_idx >= n or entry_idx < next_free:
            continue
        entry_price = float(opens[entry_idx])
        r = simulate_exit(opens, highs, lows, closes, dates, entry_idx,
                          entry_price, sl_pct, target_pct, holding_days, friction_pct)
        trades.append(Trade(
            symbol=symbol,
            entry_date=dates[entry_idx].strftime("%Y-%m-%d"),
            entry_price=entry_price,
            exit_date=r["exit_date"],
            exit_price=r["exit_price"],
            days_held=r["days_held"],
            gross_pnl_pct=r["gross_pnl_pct"],
            net_pnl_pct=r["net_pnl_pct"],
            mfe_pct=r["mfe_pct"],
            mae_pct=r["mae_pct"],
            exit_reason=r["exit_reason"],
        ))
        next_free = r["exit_idx"] + 1

    return trades


def run_symbol_all_combos(symbol, df_signals, combos, sl_pct, friction_pct) -> dict:
    return {
        (holding, target): run_symbol(symbol, df_signals, sl_pct, target, holding, friction_pct)
        for (holding, target) in combos
    }
```

- [x] **Step 4: Run test to verify it passes**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_engine.py -v`
Expected: PASS (3 tests)

- [x] **Step 5: Checkpoint**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/ -v`
Expected: all passing.

---

### Task 5: Summary metrics

**Files:**
- Create: `Backtest/metrics.py`
- Test: `tests/backtest/test_metrics.py`

**Interfaces:**
- Consumes: `models.Trade`.
- Produces:
  - `metrics.summarize(trades: list[Trade]) -> dict` with keys: `n_trades, win_rate, avg_win, avg_loss, avg_pnl, median_pnl, expectancy, profit_factor, avg_days_held, pct_stop_loss, pct_target, pct_time`. Uses `net_pnl_pct`; a win is `net_pnl_pct > 0`. `profit_factor = sum(wins) / abs(sum(losses))` (`float("inf")` if no losing PnL, `0.0` if no trades). Empty input returns all-zero dict with `n_trades = 0`.
  - `metrics.build_summary_table(results: dict[tuple, list[Trade]]) -> pd.DataFrame` — one row per combo with columns `holding_days, target_pct` plus every `summarize` key, sorted by `holding_days, target_pct`.

- [x] **Step 1: Write the failing test**

```python
# tests/backtest/test_metrics.py
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from Backtest.models import Trade
from Backtest.metrics import summarize, build_summary_table


def _trade(net, reason, days=5):
    return Trade("S", "2020-01-02", 100.0, "2020-01-09", 100 + net, days,
                 net, net, max(net, 0), min(net, 0), reason)


def test_summarize_basic():
    trades = [_trade(10, "target"), _trade(-5, "stop_loss"), _trade(2, "time")]
    s = summarize(trades)
    assert s["n_trades"] == 3
    assert round(s["win_rate"], 4) == round(2 / 3, 4)
    assert round(s["avg_pnl"], 4) == round((10 - 5 + 2) / 3, 4)
    assert round(s["profit_factor"], 4) == round(12 / 5, 4)
    assert round(s["pct_stop_loss"], 4) == round(1 / 3, 4)


def test_summarize_empty():
    s = summarize([])
    assert s["n_trades"] == 0
    assert s["profit_factor"] == 0.0


def test_build_summary_table_one_row_per_combo():
    results = {
        (10, 0.10): [_trade(10, "target")],
        (30, 0.12): [_trade(-5, "stop_loss")],
    }
    df = build_summary_table(results)
    assert len(df) == 2
    assert list(df.columns[:2]) == ["holding_days", "target_pct"]
    assert set(zip(df["holding_days"], df["target_pct"])) == {(10, 0.10), (30, 0.12)}
```

- [x] **Step 2: Run test to verify it fails**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_metrics.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'Backtest.metrics'`

- [x] **Step 3: Write minimal implementation**

```python
# Backtest/metrics.py
import statistics

import pandas as pd

_KEYS = ["n_trades", "win_rate", "avg_win", "avg_loss", "avg_pnl", "median_pnl",
         "expectancy", "profit_factor", "avg_days_held", "pct_stop_loss",
         "pct_target", "pct_time"]


def summarize(trades) -> dict:
    if not trades:
        return {k: 0.0 for k in _KEYS} | {"n_trades": 0}
    pnls = [t.net_pnl_pct for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    n = len(trades)
    loss_sum = abs(sum(losses))
    return {
        "n_trades": n,
        "win_rate": len(wins) / n,
        "avg_win": (sum(wins) / len(wins)) if wins else 0.0,
        "avg_loss": (sum(losses) / len(losses)) if losses else 0.0,
        "avg_pnl": sum(pnls) / n,
        "median_pnl": statistics.median(pnls),
        "expectancy": sum(pnls) / n,
        "profit_factor": (sum(wins) / loss_sum) if loss_sum > 0 else float("inf"),
        "avg_days_held": sum(t.days_held for t in trades) / n,
        "pct_stop_loss": sum(t.exit_reason == "stop_loss" for t in trades) / n,
        "pct_target": sum(t.exit_reason == "target" for t in trades) / n,
        "pct_time": sum(t.exit_reason == "time" for t in trades) / n,
    }


def build_summary_table(results) -> pd.DataFrame:
    rows = []
    for (holding, target) in sorted(results.keys()):
        row = {"holding_days": holding, "target_pct": target}
        row.update(summarize(results[(holding, target)]))
        rows.append(row)
    return pd.DataFrame(rows)
```

- [x] **Step 4: Run test to verify it passes**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_metrics.py -v`
Expected: PASS (3 tests)

- [x] **Step 5: Checkpoint**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/ -v`
Expected: all passing.

---

### Task 6: CLI runner (load data → run grid → write CSVs)

**Files:**
- Create: `Backtest/run_backtest.py`
- Test: `tests/backtest/test_run_backtest.py`

**Interfaces:**
- Consumes: `config`, `universe.list_equity_symbols`, `signals.compute_signals`, `engine.run_symbol_all_combos`, `metrics.build_summary_table`, `models.Trade`.
- Produces:
  - `run_backtest.load_symbol(data_dir: Path, symbol: str) -> pd.DataFrame | None` — reads `SYMBOL_daily.parquet`, lowercases columns, returns None if the file is missing/empty or lacks OHLCV columns.
  - `run_backtest.run(data_dir, out_dir, combos, sl_pct, min_turnover, lookback, friction_pct, max_symbols=None) -> pd.DataFrame` — iterates the equity universe, computes signals once per symbol, runs all combos, writes one `trades_h{H}_t{TT}.csv` per combo and a `summary.csv` into `out_dir`, and returns the summary DataFrame.
  - `run_backtest.main()` — argparse CLI wrapping `run` with config defaults; flags `--data-dir`, `--out-dir` (default `Backtest/output`), `--max-symbols`.

- [x] **Step 1: Write the failing test**

```python
# tests/backtest/test_run_backtest.py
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
```

- [x] **Step 2: Run test to verify it fails**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_run_backtest.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'Backtest.run_backtest'`

- [x] **Step 3: Write minimal implementation**

```python
# Backtest/run_backtest.py
import argparse
from dataclasses import asdict
from pathlib import Path

import pandas as pd

from Backtest import config
from Backtest.engine import run_symbol_all_combos
from Backtest.metrics import build_summary_table
from Backtest.signals import compute_signals
from Backtest.universe import list_equity_symbols

_OHLCV = {"open", "high", "low", "close", "volume"}


def load_symbol(data_dir: Path, symbol: str):
    f = Path(data_dir) / f"{symbol}_daily.parquet"
    if not f.exists():
        return None
    df = pd.read_parquet(f)
    if df.empty:
        return None
    df.columns = [c.lower() for c in df.columns]
    if not _OHLCV.issubset(df.columns):
        return None
    return df


def run(data_dir, out_dir, combos, sl_pct, min_turnover, lookback, friction_pct,
        max_symbols=None) -> pd.DataFrame:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    symbols = list_equity_symbols(data_dir)
    if max_symbols is not None:
        symbols = symbols[:max_symbols]

    results = {combo: [] for combo in combos}
    for sym in symbols:
        df = load_symbol(data_dir, sym)
        if df is None or len(df) <= lookback:
            continue
        df_sig = compute_signals(df, lookback, min_turnover)
        per_combo = run_symbol_all_combos(sym, df_sig, combos, sl_pct, friction_pct)
        for combo, trades in per_combo.items():
            results[combo].extend(trades)

    for (holding, target), trades in results.items():
        tag = f"h{holding}_t{int(round(target * 100))}"
        rows = [asdict(t) for t in trades]
        pd.DataFrame(rows).to_csv(out_dir / f"trades_{tag}.csv", index=False)

    summary = build_summary_table(results)
    summary.to_csv(out_dir / "summary.csv", index=False)
    return summary


def main():
    p = argparse.ArgumentParser(description="5-Year-High daily backtest")
    p.add_argument("--data-dir", default=str(config.HISTORICAL_DIR))
    p.add_argument("--out-dir", default="Backtest/output")
    p.add_argument("--max-symbols", type=int, default=None)
    args = p.parse_args()

    combos = [(h, t) for h in config.HOLDING_PERIODS for t in config.TARGETS]
    summary = run(
        data_dir=Path(args.data_dir), out_dir=Path(args.out_dir), combos=combos,
        sl_pct=config.SL_PCT, min_turnover=config.MIN_TURNOVER,
        lookback=config.LOOKBACK_SESSIONS, friction_pct=config.FRICTION_PCT,
        max_symbols=args.max_symbols,
    )
    print(summary.to_string(index=False))


if __name__ == "__main__":
    main()
```

- [x] **Step 4: Run test to verify it passes**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_run_backtest.py -v`
Expected: PASS (2 tests)

- [x] **Step 5: Smoke-run on real data (subset)**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m Backtest.run_backtest --max-symbols 50 --out-dir Backtest/output_smoke`
Expected: prints an 8-row summary table; `Backtest/output_smoke/summary.csv` + 8 `trades_*.csv` files created. Sanity-check that `pct_stop_loss + pct_target + pct_time ≈ 1.0` per row.

- [x] **Step 6: Checkpoint**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/ -v`
Expected: all passing.

---

### Task 7: Kaggle data-prep script

**Files:**
- Create: `Backtest/prepare_kaggle_data.py`
- Test: `tests/backtest/test_prepare_kaggle_data.py`

**Interfaces:**
- Consumes: `universe.list_equity_symbols`, `config.HISTORICAL_DIR`.
- Produces:
  - `prepare_kaggle_data.build_subset(src_dir: Path, dst_dir: Path) -> list[str]` — copies every equity `SYMBOL_daily.parquet` from `src_dir` into `dst_dir` (creating it). Returns the copied symbols. Skips non-equities and any non-`_daily` files. Never touches token/db files.
  - `prepare_kaggle_data.zip_subset(dst_dir: Path, zip_path: Path) -> Path` — zips `dst_dir` into `zip_path`.
  - `prepare_kaggle_data.main()` — CLI: `--src` (default `config.HISTORICAL_DIR`), `--out` (default `Backtest/kaggle_daily`), `--zip` (default `Backtest/kaggle_daily.zip`).

- [x] **Step 1: Write the failing test**

```python
# tests/backtest/test_prepare_kaggle_data.py
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from Backtest.prepare_kaggle_data import build_subset, zip_subset


def _df():
    idx = pd.bdate_range("2016-01-04", periods=5, name="Date")
    return pd.DataFrame(
        {"open": np.ones(5), "high": np.ones(5), "low": np.ones(5),
         "close": np.ones(5), "volume": np.ones(5)},
        index=idx,
    )


def test_build_subset_filters_and_copies(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _df().to_parquet(src / "SAIL_daily.parquet")
    _df().to_parquet(src / "NIFTY CPSE_daily.parquet")   # index -> excluded
    _df().to_parquet(src / "SAIL_15minute.parquet")      # wrong interval -> excluded
    dst = tmp_path / "dst"
    copied = build_subset(src, dst)
    assert copied == ["SAIL"]
    assert (dst / "SAIL_daily.parquet").exists()
    assert not (dst / "NIFTY CPSE_daily.parquet").exists()


def test_zip_subset_creates_archive(tmp_path):
    dst = tmp_path / "dst"
    dst.mkdir()
    _df().to_parquet(dst / "SAIL_daily.parquet")
    zp = zip_subset(dst, tmp_path / "out.zip")
    assert zp.exists()
    with zipfile.ZipFile(zp) as z:
        assert any(name.endswith("SAIL_daily.parquet") for name in z.namelist())
```

- [x] **Step 2: Run test to verify it fails**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_prepare_kaggle_data.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'Backtest.prepare_kaggle_data'`

- [x] **Step 3: Write minimal implementation**

```python
# Backtest/prepare_kaggle_data.py
import argparse
import shutil
import zipfile
from pathlib import Path

from Backtest import config
from Backtest.universe import list_equity_symbols


def build_subset(src_dir: Path, dst_dir: Path) -> list[str]:
    src_dir = Path(src_dir)
    dst_dir = Path(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    symbols = list_equity_symbols(src_dir)
    for sym in symbols:
        shutil.copy2(src_dir / f"{sym}_daily.parquet", dst_dir / f"{sym}_daily.parquet")
    return symbols


def zip_subset(dst_dir: Path, zip_path: Path) -> Path:
    dst_dir = Path(dst_dir)
    zip_path = Path(zip_path)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(dst_dir.glob("*_daily.parquet")):
            z.write(f, arcname=f.name)
    return zip_path


def main():
    p = argparse.ArgumentParser(description="Build Kaggle daily equity subset")
    p.add_argument("--src", default=str(config.HISTORICAL_DIR))
    p.add_argument("--out", default="Backtest/kaggle_daily")
    p.add_argument("--zip", default="Backtest/kaggle_daily.zip")
    args = p.parse_args()
    copied = build_subset(Path(args.src), Path(args.out))
    zp = zip_subset(Path(args.out), Path(args.zip))
    print(f"Copied {len(copied)} equity symbols -> {args.out}")
    print(f"Zipped -> {zp}")


if __name__ == "__main__":
    main()
```

- [x] **Step 4: Run test to verify it passes**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/test_prepare_kaggle_data.py -v`
Expected: PASS (2 tests)

- [x] **Step 5: Checkpoint (full suite + optional full run)**

Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m pytest tests/backtest/ -v`
Expected: all passing.

Optional full backtest on all equities (should finish in ~1–3 min on the M4 Air):
Run: `cd "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh" && python3 -m Backtest.run_backtest`
Expected: 8-row summary printed; `Backtest/output/summary.csv` + 8 trade CSVs written.

---

## Notes for the implementer

- The heavy source data lives at `config.HISTORICAL_DIR`; the backtest reads it directly (no copy needed to run locally). `prepare_kaggle_data.py` is only for producing an upload bundle.
- Do not read/copy `cache/`, `*.db*`, `access_token.json`, or `index_token.json` anywhere.
- Symbols with fewer than `lookback + 1` daily rows are skipped (can't form a 5Y high) — this is expected, not an error.
- The `is_tradeable_equity` filter is heuristic; if the summary shows obviously non-equity symbols in the trade logs, tighten `_BLOCK_SUBSTRINGS` in `Backtest/universe.py`.
