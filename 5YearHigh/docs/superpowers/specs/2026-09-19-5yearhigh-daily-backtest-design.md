# 5-Year-High Breakout — Daily Backtest Design

**Date:** 2026-09-19
**Status:** Approved
**Author:** Backtest planning session

## 1. Objective

Backtest a 5-year-high breakout strategy on ~10.7 years of Zerodha OHLC data,
sweeping a grid of holding-period and profit-target parameters to measure which
combination produces the best risk-adjusted outcome. Entry, volume filtering,
and exits are all evaluated on **daily** bars.

## 2. Data

### Source
- Root: `/Users/ajinkyawagh/Desktop/STARTUP/Inside Box Strategy/data`
- Use **`historical/`** only — it holds the full 10.7-year set (2016 → 2026).
  Do **not** use `cache/` (a recent, truncated duplicate).
- File pattern: `SYMBOL_daily.parquet`.
- Schema (confirmed): `Date` `DatetimeIndex` + columns `open, high, low, close, volume`.

### Intervals used
- **daily only.** The 5Y high is computed from daily highs. No week/month/quarter
  or intraday (5min/15min) files are needed for this backtest.

### Universe
- Equities only. Drop indices, ETFs, and bonds (e.g. `NIFTY *`, `*BETF`,
  bond/ISIN-style codes such as `971SCL28I-BC`, `IIFLZC26-NN`). A symbol filter
  produces the tradeable universe.
- Signals require ~5 years of prior daily history for the rolling 5Y high, so
  the effective signal window is roughly **2021 → 2026** for symbols listed in
  2016, and later for newer listings.

### Excluded from any upload / sharing
- `access_token.json`, `index_token.json` (live Zerodha credentials).
- `*.db`, `*.db-shm`, `*.db-wal` SQLite files.
- The `cache/` folder.

## 3. Strategy Rules

### Entry
- **Signal (evaluated on daily bar `t`):**
  1. `high[t] >= rolling_5Y_high[t]`, where `rolling_5Y_high[t]` = max of daily
     `high` over the prior ~1250 trading sessions, **shifted by 1 day** (uses
     data strictly before `t`, no look-ahead).
  2. Signal-day turnover filter: `close[t] * volume[t] >= ₹10,00,00,000` (₹10 cr).
- **Execution:** enter at the **next trading day's open** (`open[t+1]`). The
  signal — including the full-day ₹10 cr volume — is only known at `t`'s close,
  so entry on `t+1` open avoids look-ahead.
- **One position per symbol** at a time. New signals are ignored while a position
  in that symbol is open. **Re-entry is allowed** on a later fresh breakout after
  the position closes.

### Exit — daily bars, first-hit, **stop-loss priority**
- **Stop loss:** −5% from entry price.
- **Target:** two separate runs → **+10%** (RR 1:2) and **+12%** (RR 1:2.4).
- **Holding cap:** 10 / 15 / 20 / 30 **trading days**. If neither SL nor target
  is hit within the cap, exit at the close of the capped day.
- **Intra-bar tie rule:** if a single day's `[low, high]` spans both the SL and
  target levels, assume the **SL is hit first** (conservative).
- Fill assumptions:
  - SL hit if `low <= entry * 0.95` → fill at `entry * 0.95` (gap-downs fill at
    that day's open if it opens below the SL level).
  - Target hit if `high >= entry * (1 + target)` → fill at the target level
    (gap-ups fill at that day's open if it opens above the target level).

### Costs
- **0.15% roundtrip friction** applied to net PnL (matches the existing engine).

## 4. Parameter Grid

| Parameter | Values |
|-----------|--------|
| Stop loss | 5% (fixed) |
| Holding period | 10, 15, 20, 30 trading days |
| Target | 10%, 12% |

= **8 combinations.** All 8 reuse the same Phase-1 entry set; only the exit
simulation varies.

## 5. Position Model

- **Per-trade, signal-level.** Every qualifying signal that results in a fill is
  one independent trade. No capital cap, no position sizing, no concurrent-position
  limit. Results are aggregate trade statistics, not a portfolio equity curve.

## 6. Architecture

Two-phase engine (chosen for speed and low memory):

**Phase 1 — Signal detection (daily):**
1. Load the equities universe list.
2. For each symbol: load `SYMBOL_daily.parquet`, sort by date, drop duplicate
   dates.
3. Compute `rolling_5Y_high = high.shift(1).rolling(1250, min_periods=1250).max()`.
4. Compute `turnover = close * volume`.
5. Signal days = rows where `high >= rolling_5Y_high` AND `turnover >= 10cr`.
6. Collapse overlapping signals per the one-position-per-symbol rule.

**Phase 2 — Exit simulation:**
- For each entry (fill at next-day open), walk forward up to 30 trading days and,
  for each of the 8 combos, determine the exit (SL / target / time) using the
  daily H/L and the tie rule. Record the trade.

Loading one symbol at a time keeps peak memory well under 1 GB.

## 7. Outputs

- **Per-combo trade log** (CSV): symbol, entry_date, entry_price, exit_date,
  exit_price, days_held, gross_pnl_pct, net_pnl_pct, mfe_pct, mae_pct, exit_reason.
- **Summary comparison table** (CSV) across the 8 combos: n_trades, win_rate,
  avg_win, avg_loss, avg_pnl, median_pnl, expectancy, profit_factor,
  avg_days_held, exit-reason split (% SL / % target / % time).

## 8. Deliverables

1. `prepare_kaggle_data.py` (local) — builds the equities-only **daily** subset,
   excludes tokens/db/cache, zips it for optional Kaggle upload.
2. `backtest.py` (and/or notebook) — the two-phase daily engine above; runs
   locally on an M4 Air (16 GB) in ~1–3 minutes.
3. This spec.

## 9. Execution Environment

- **Primary:** local (M4 MacBook Air, 16 GB). Daily dataset ~123 MB; trivial.
- **Optional:** Kaggle — only needed if intraday (15min/5min) data is added later.
  If uploaded, ship a single zip of the equities-only daily subset (~≤123 MB),
  never the credential/db files.

## 10. Open Items / Future Extensions (out of scope for v1)

- Intraday (15min) exit fills for higher realism (data already available).
- Portfolio model with capital, sizing, and concurrent-position caps + equity curve.
- Proximity-based entry (within X% of 5Y high) instead of strict breakout.
- Tiered slippage by liquidity.
