"""
5YearHigh Pro — Institutional Backtesting Engine (backtester.py)
================================================================
Backtests the 5-Year / Multi-Year High Breakout & Trailing Stop Loss Strategy
across the offline Parquet dataset in 4yeardata/cache.

Features:
- Fast parallel/vectorized multi-stock simulation using pyarrow and pandas
- Dynamic rolling lookback windows (52-Week, 2-Year, 3-Year, 5-Year)
- Monotonic trailing stop-loss ratcheting (never moves down)
- Realistic execution modeling (gap down/up handling, 0.15% roundtrip friction)
- Holding period analytics (MFE %, Drawdown %, Days Held)
- Parameter sensitivity grid (varying SL % and Lookback periods)
- Comprehensive trade logs and summary exports
"""

import os
import sys
import glob
import time
import argparse
import logging
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict

import pandas as pd
import numpy as np

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("5YearHigh.Backtester")


@dataclass
class Trade:
    symbol: str
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    highest_price: float
    lowest_price: float
    days_held: int
    gross_pnl_pct: float
    net_pnl_pct: float
    mfe_pct: float
    drawdown_pct: float
    exit_reason: str
    turnover_at_entry: float = 0.0
    data_split: str = ""   # "train" or "test"


@dataclass
class BacktestConfig:
    data_dir: str = "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh/4yeardata/cache"
    lookback_days: int = 250         # 250 = 52W (1 Year), 500 = 2Y, 750 = 3Y, 1250 = 5Y
    trailing_sl_pct: float = 0.10    # 10% trailing stop loss below highest price
    target_pct: Optional[float] = None # Optional fixed profit target e.g. 0.30 (+30%), None = pure trailing
    min_turnover: float = 10_00_000  # ₹10 Lakhs 20-day average turnover
    proximity_pct: float = 0.0       # 0.0 = exact breakout above high, 0.02 = within 2% of high
    friction_pct: float = 0.0015     # 0.15% base roundtrip costs
    tiered_slippage: bool = False    # Dynamic friction based on turnover tier
    start_date: Optional[str] = None # Optional inclusive start entry_date filter ("YYYY-MM-DD")
    end_date: Optional[str] = None   # Optional inclusive end entry_date filter ("YYYY-MM-DD")
    max_symbols: Optional[int] = None # Limit symbols for quick dry runs (None = all)


class StrategyBacktester:
    def __init__(self, config: BacktestConfig):
        self.cfg = config
        self.trades: List[Trade] = []

    def load_symbol_data(self, file_path: str) -> Optional[pd.DataFrame]:
        try:
            df = pd.read_parquet(file_path)
            if df.empty or len(df) < self.cfg.lookback_days:
                return None
            
            # Ensure standard column names
            df.columns = [c.lower() for c in df.columns]
            required = {'open', 'high', 'low', 'close', 'volume'}
            if not required.issubset(set(df.columns)):
                return None
                
            # Ensure chronological sort by DatetimeIndex
            df = df.sort_index()
            # Drop duplicates if any
            df = df[~df.index.duplicated(keep='first')]
            return df
        except Exception as e:
            logger.debug(f"Failed to read {file_path}: {e}")
            return None

    def run_on_stock(self, symbol: str, df: pd.DataFrame) -> List[Trade]:
        stock_trades: List[Trade] = []
        lookback = self.cfg.lookback_days
        sl_pct = self.cfg.trailing_sl_pct
        target_pct = self.cfg.target_pct
        min_turnover = self.cfg.min_turnover
        prox = self.cfg.proximity_pct

        if len(df) <= lookback:
            return []

        # Compute rolling lookback high of past N days (shifted by 1 to prevent lookahead bias; full window required)
        df['rolling_high'] = df['high'].shift(1).rolling(window=lookback, min_periods=lookback).max()
        # 20-day average turnover in ₹ (shifted by 1 to eliminate same-day turnover look-ahead)
        df['turnover_20d'] = (df['close'] * df['volume']).rolling(20).mean().shift(1)

        dates = df.index
        opens = df['open'].values
        highs = df['high'].values
        lows = df['low'].values
        rolling_highs = df['rolling_high'].values
        turnovers = df['turnover_20d'].values
        n = len(df)

        in_pos = False
        entry_idx = 0
        entry_price = 0.0
        highest_price = 0.0
        lowest_price = 0.0
        current_sl = 0.0
        entry_turnover = 0.0
        trade_friction = self.cfg.friction_pct

        for i in range(lookback, n):
            # Check for exits if currently in a trade
            if in_pos:
                curr_open = opens[i]
                curr_high = highs[i]
                curr_low = lows[i]

                # Update extremes during holding period
                if curr_high > highest_price:
                    highest_price = curr_high
                    # Ratchet trailing SL up (never down)
                    new_sl = highest_price * (1.0 - sl_pct)
                    if new_sl > current_sl:
                        current_sl = new_sl

                if curr_low < lowest_price:
                    lowest_price = curr_low

                # Check Exit 1: Profit Target (if configured)
                target_hit = False
                target_price = entry_price * (1.0 + target_pct) if target_pct else None
                if target_pct and curr_high >= target_price:
                    exit_price = max(curr_open, target_price) # Gap up handled
                    exit_reason = "Profit Target"
                    target_hit = True
                    
                # Check Exit 2: Trailing Stop Loss
                sl_hit = curr_low <= current_sl

                if target_hit or sl_hit:
                    if target_hit:
                        pass
                    else:
                        # Realistic execution: if opened below SL (gap down), exit at open; otherwise exit at SL
                        exit_price = min(curr_open, current_sl)
                        exit_reason = "Trailing SL"

                    entry_date_str = dates[entry_idx].strftime("%Y-%m-%d")
                    exit_date_str = dates[i].strftime("%Y-%m-%d")

                    # Date range filter check if configured
                    if self.cfg.start_date and entry_date_str < self.cfg.start_date:
                        in_pos = False
                        continue
                    if self.cfg.end_date and entry_date_str > self.cfg.end_date:
                        in_pos = False
                        continue

                    data_split = "train" if entry_date_str <= "2024-06-30" else "test"
                    days_held = (dates[i] - dates[entry_idx]).days
                    gross_pnl = (exit_price - entry_price) / entry_price
                    net_pnl = gross_pnl - trade_friction
                    mfe = (highest_price - entry_price) / entry_price
                    drawdown = (lowest_price - entry_price) / entry_price

                    stock_trades.append(Trade(
                        symbol=symbol,
                        entry_date=entry_date_str,
                        exit_date=exit_date_str,
                        entry_price=round(entry_price, 2),
                        exit_price=round(exit_price, 2),
                        highest_price=round(highest_price, 2),
                        lowest_price=round(lowest_price, 2),
                        days_held=days_held,
                        gross_pnl_pct=round(gross_pnl * 100, 2),
                        net_pnl_pct=round(net_pnl * 100, 2),
                        mfe_pct=round(mfe * 100, 2),
                        drawdown_pct=round(drawdown * 100, 2),
                        exit_reason=exit_reason,
                        turnover_at_entry=round(entry_turnover, 2),
                        data_split=data_split
                    ))
                    in_pos = False
                    continue

            # Check for entry if not in position
            if not in_pos:
                r_high = rolling_highs[i]
                if np.isnan(r_high) or r_high <= 0:
                    continue

                # Turnover filter
                to = turnovers[i]
                if np.isnan(to) or to < min_turnover:
                    continue

                curr_open = opens[i]
                curr_high = highs[i]

                # Threshold price for entry
                entry_threshold = r_high * (1.0 - prox)

                # Entry trigger: High touched/exceeded threshold
                if curr_high >= entry_threshold:
                    entry_date_str = dates[i].strftime("%Y-%m-%d")
                    # If config filters by entry date at scan time
                    if self.cfg.start_date and entry_date_str < self.cfg.start_date:
                        continue
                    if self.cfg.end_date and entry_date_str > self.cfg.end_date:
                        continue

                    in_pos = True
                    entry_idx = i
                    entry_turnover = float(to)
                    if self.cfg.tiered_slippage:
                        base_cost = 0.0015
                        slippage = 0.0025 if entry_turnover < 50_000_000 else 0.0010
                        trade_friction = base_cost + slippage
                    else:
                        trade_friction = self.cfg.friction_pct

                    # Realistic fill:
                    # If open was already above threshold (gap up), buy at open; else buy at threshold
                    entry_price = max(curr_open, entry_threshold)
                    highest_price = max(entry_price, curr_high)
                    lowest_price = min(entry_price, lows[i])
                    current_sl = highest_price * (1.0 - sl_pct)

        return stock_trades

    def run(self) -> pd.DataFrame:
        pattern = os.path.join(self.cfg.data_dir, "*_daily.parquet")
        files = sorted(glob.glob(pattern))
        logger.info(f"Found {len(files)} daily parquet files in {self.cfg.data_dir}")

        if self.cfg.max_symbols:
            files = files[:self.cfg.max_symbols]
            logger.info(f"Limiting to {len(files)} symbols for test run")

        all_trades = []
        start_t = time.time()
        processed = 0

        for f in files:
            sym = Path(f).stem.replace("_daily", "")
            df = self.load_symbol_data(f)
            if df is not None:
                t_list = self.run_on_stock(sym, df)
                all_trades.extend(t_list)
                processed += 1

        elapsed = time.time() - start_t
        logger.info(f"Processed {processed} stocks in {elapsed:.2f}s. Generated {len(all_trades)} trades.")

        self.trades = all_trades
        if not all_trades:
            return pd.DataFrame()

        trades_df = pd.DataFrame([asdict(t) for t in all_trades])
        return trades_df


def compute_performance_metrics(trades_df: pd.DataFrame) -> Dict:
    if trades_df.empty:
        return {"error": "No trades generated"}

    total_trades = len(trades_df)
    winners = trades_df[trades_df['net_pnl_pct'] > 0]
    losers = trades_df[trades_df['net_pnl_pct'] <= 0]

    win_count = len(winners)
    loss_count = len(losers)
    win_rate = (win_count / total_trades) * 100 if total_trades > 0 else 0.0

    avg_gain = winners['net_pnl_pct'].mean() if win_count > 0 else 0.0
    avg_loss = losers['net_pnl_pct'].mean() if loss_count > 0 else 0.0
    
    total_gains = winners['net_pnl_pct'].sum() if win_count > 0 else 0.0
    total_losses = abs(losers['net_pnl_pct'].sum()) if loss_count > 0 else 0.0001
    profit_factor = total_gains / total_losses if total_losses > 0 else float('inf')

    avg_pnl = trades_df['net_pnl_pct'].mean()
    median_pnl = trades_df['net_pnl_pct'].median()
    max_gain = trades_df['net_pnl_pct'].max()
    max_loss = trades_df['net_pnl_pct'].min()

    avg_days_held = trades_df['days_held'].mean()
    win_days_held = winners['days_held'].mean() if win_count > 0 else 0.0
    loss_days_held = losers['days_held'].mean() if loss_count > 0 else 0.0

    avg_mfe = trades_df['mfe_pct'].mean()
    avg_drawdown = trades_df['drawdown_pct'].mean()

    return {
        "Total Trades": total_trades,
        "Winning Trades": win_count,
        "Losing Trades": loss_count,
        "Win Rate (%)": round(win_rate, 2),
        "Profit Factor": round(profit_factor, 2),
        "Avg Trade Return (%)": round(avg_pnl, 2),
        "Median Trade Return (%)": round(median_pnl, 2),
        "Avg Winner Gain (%)": round(avg_gain, 2),
        "Avg Loser Loss (%)": round(avg_loss, 2),
        "Max Single Gain (%)": round(max_gain, 2),
        "Max Single Loss (%)": round(max_loss, 2),
        "Avg Holding Period (Days)": round(avg_days_held, 1),
        "Avg Winner Days Held": round(win_days_held, 1),
        "Avg Loser Days Held": round(loss_days_held, 1),
        "Avg MFE (Peak Profit %)": round(avg_mfe, 2),
        "Avg In-Trade Drawdown (%)": round(avg_drawdown, 2),
    }


def print_markdown_report(metrics: Dict, title: str = "Backtest Results"):
    print(f"\n{'='*70}")
    print(f"  {title.upper()}")
    print(f"{'='*70}")
    print(f"| {'Metric':<32} | {'Value':<30} |")
    print(f"|{'-'*34}|{'-'*32}|")
    for k, v in metrics.items():
        if isinstance(v, float):
            val_str = f"{v:,.2f}"
        else:
            val_str = str(v)
        print(f"| {k:<32} | {val_str:<30} |")
    print(f"{'='*70}\n")


def run_parameter_grid(data_dir: str):
    """Run sensitivity grid across trailing SL % and lookback windows."""
    sl_options = [0.05, 0.08, 0.10, 0.12, 0.15, 0.20]
    lookback_options = [
        (250, "52-Week (1Y)"),
        (500, "2-Year"),
        (750, "3-Year"),
        (1250, "5-Year"),
    ]

    results = []
    print("\n🔍 Running Parameter Sensitivity Grid...")

    for lb_days, lb_name in lookback_options:
        for sl in sl_options:
            cfg = BacktestConfig(
                data_dir=data_dir,
                lookback_days=lb_days,
                trailing_sl_pct=sl,
            )
            bt = StrategyBacktester(cfg)
            df = bt.run()
            if not df.empty:
                m = compute_performance_metrics(df)
                results.append({
                    "Lookback": lb_name,
                    "SL %": f"{int(sl*100)}%",
                    "Trades": m["Total Trades"],
                    "Win Rate (%)": m["Win Rate (%)"],
                    "Profit Factor": m["Profit Factor"],
                    "Avg Return (%)": m["Avg Trade Return (%)"],
                    "Avg Win (%)": m["Avg Winner Gain (%)"],
                    "Avg Loss (%)": m["Avg Loser Loss (%)"],
                    "Avg Days": m["Avg Holding Period (Days)"],
                })

    grid_df = pd.DataFrame(results)
    grid_path = os.path.join(Path(data_dir).parent, "backtest_grid_results.csv")
    grid_df.to_csv(grid_path, index=False)
    print(f"\nSaved Grid Results to: {grid_path}")
    print("\n" + grid_df.to_markdown(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="5-Year High Strategy Backtest Engine")
    parser.add_argument("--data-dir", default="/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh/4yeardata/cache", help="Path to daily parquet files")
    parser.add_argument("--lookback", type=int, default=250, help="Lookback days (250=52W, 500=2Y, 750=3Y, 1250=5Y)")
    parser.add_argument("--sl", type=float, default=0.10, help="Trailing stop loss fraction (default 0.10 = 10%)")
    parser.add_argument("--target", type=float, default=None, help="Fixed profit target (e.g. 0.30 for +30%%)")
    parser.add_argument("--grid", action="store_true", help="Run full parameter sensitivity grid")
    args = parser.parse_args()

    if args.grid:
        run_parameter_grid(args.data_dir)
    else:
        cfg = BacktestConfig(
            data_dir=args.data_dir,
            lookback_days=args.lookback,
            trailing_sl_pct=args.sl,
            target_pct=args.target,
        )
        bt = StrategyBacktester(cfg)
        trades_df = bt.run()

        if not trades_df.empty:
            metrics = compute_performance_metrics(trades_df)
            print_markdown_report(metrics, title=f"5-Year High Backtest ({args.lookback}d Lookback, {int(args.sl*100)}% Trailing SL)")

            # Export trades
            out_csv = os.path.join(Path(args.data_dir).parent, "backtest_trades.csv")
            trades_df.to_csv(out_csv, index=False)
            logger.info(f"Detailed trade logs exported to: {out_csv}")
            print(f"\nTop 10 Winning Trades:")
            print(trades_df.sort_values(by="net_pnl_pct", ascending=False)[['symbol', 'entry_date', 'exit_date', 'entry_price', 'exit_price', 'net_pnl_pct', 'days_held', 'mfe_pct']].head(10).to_markdown(index=False))
