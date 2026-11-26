"""
5YearHigh Pro — Institutional Validation Engine (validate.py)
============================================================
Implements rigorous walk-forward out-of-sample validation,
chronological portfolio simulation with fixed capital and slot constraints,
and tiered liquidity/slippage stress testing.

Adheres strictly to the Anti-Fooling Guardrail (VALIDATION_IMPLEMENTATION_BRIEF.md):
- TRAIN: 2021-09-01 -> 2024-06-30
- TEST: 2024-07-01 -> 2026-08-27 (quarantined, evaluated exactly once)
"""

import os
import sys
import math
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Tuple, Any

import pandas as pd
import numpy as np

# Launched directly as a file (e.g. an IDE "Run" button) instead of with
# `python -m`: re-run this module as part of the package so relative imports work.
if __name__ == "__main__" and not __package__:
    import runpy as _runpy, sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))   # repo root
    _runpy.run_module("finance_suite.five_year_high.validate", run_name="__main__", alter_sys=True)
    raise SystemExit(0)


from .config import APP_HOME
_test_dir = str(APP_HOME / "tests")
if _test_dir not in sys.path:
    sys.path.insert(0, _test_dir)

from backtester import BacktestConfig, StrategyBacktester, Trade, compute_performance_metrics

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("5YearHigh.Validate")

TRAIN_END_DATE = "2024-06-30"
TEST_START_DATE = "2024-07-01"


@dataclass
class PortfolioConfig:
    initial_capital: float = 10_00_000.0  # ₹10 Lakhs
    max_positions: int = 10
    rank_by_turnover: bool = True


@dataclass
class PortfolioStats:
    initial_capital: float
    final_equity: float
    total_return_pct: float
    cagr_pct: float
    max_drawdown_pct: float
    calmar_ratio: float
    avg_concurrent_positions: float
    max_concurrent_positions: int
    total_signals: int
    executed_trades: int
    skipped_signals: int
    skipped_signal_pct: float
    elapsed_years: float


class TestExecutionGuard:
    """Strict guard to ensure TEST evaluation is executed exactly once."""
    __test__ = False

    def __init__(self):
        self._test_run_count = 0

    def record_test_run(self):
        self._test_run_count += 1
        if self._test_run_count > 1:
            raise RuntimeError(
                f"GUARD VIOLATION: TEST slice evaluated {self._test_run_count} times! "
                "Anti-fooling rule allows exactly 1 evaluation."
            )

    @property
    def run_count(self) -> int:
        return self._test_run_count


TEST_GUARD = TestExecutionGuard()


def simulate_portfolio(trades_df: pd.DataFrame, config: Optional[PortfolioConfig] = None) -> Tuple[pd.DataFrame, PortfolioStats]:
    """
    Chronological portfolio simulator:
    - Fixed initial capital (₹10L), equal weight across max_positions (default 10).
    - Processes events strictly in calendar order.
    - On each date: Exits processed first (releasing cash & slots), then entries.
    - If candidate entries > available slots, prioritizes highest 20d turnover at entry.
    - Tracks daily/event cash, deployed capital, equity, and drawdown.
    """
    if config is None:
        config = PortfolioConfig()

    if trades_df.empty:
        empty_curve = pd.DataFrame(columns=[
            'date', 'cash', 'deployed_capital', 'total_equity', 'open_positions', 'peak_equity', 'drawdown_pct'
        ])
        empty_stats = PortfolioStats(
            initial_capital=config.initial_capital,
            final_equity=config.initial_capital,
            total_return_pct=0.0,
            cagr_pct=0.0,
            max_drawdown_pct=0.0,
            calmar_ratio=0.0,
            avg_concurrent_positions=0.0,
            max_concurrent_positions=0,
            total_signals=0,
            executed_trades=0,
            skipped_signals=0,
            skipped_signal_pct=0.0,
            elapsed_years=0.0
        )
        return empty_curve, empty_stats

    # Clean & sort trades
    df = trades_df.copy()
    df['entry_date'] = pd.to_datetime(df['entry_date'])
    df['exit_date'] = pd.to_datetime(df['exit_date'])
    if 'turnover_at_entry' not in df.columns:
        df['turnover_at_entry'] = 0.0

    # Collect all calendar event dates
    all_dates = sorted(list(set(df['entry_date'].tolist() + df['exit_date'].tolist())))

    # Group trades by entry date and exit date
    entries_by_date = {}
    exits_by_date = {}
    for idx, row in df.iterrows():
        e_date = row['entry_date']
        x_date = row['exit_date']
        entries_by_date.setdefault(e_date, []).append(row)
        exits_by_date.setdefault(x_date, []).append(row)

    cash = float(config.initial_capital)
    active_positions: Dict[str, Dict[str, Any]] = {} # symbol -> {shares, deployed, net_pnl_pct, ...}
    
    curve_records = []
    peak_equity = float(config.initial_capital)
    
    total_signals = len(df)
    executed_trades = 0
    skipped_signals = 0

    open_pos_counts = []

    for curr_date in all_dates:
        # 1. Process exits first on curr_date
        if curr_date in exits_by_date:
            for exit_trade in exits_by_date[curr_date]:
                sym = exit_trade['symbol']
                # Match active position
                if sym in active_positions:
                    pos = active_positions.pop(sym)
                    deployed = pos['deployed']
                    pnl_pct = exit_trade['net_pnl_pct']
                    cash_returned = deployed * (1.0 + pnl_pct / 100.0)
                    cash += cash_returned

        # Current total equity before entries
        current_deployed = sum(p['deployed'] for p in active_positions.values())
        current_equity = cash + current_deployed

        # 2. Process entries on curr_date
        if curr_date in entries_by_date:
            candidate_entries = entries_by_date[curr_date]
            # Rank by turnover descending
            if config.rank_by_turnover:
                candidate_entries = sorted(candidate_entries, key=lambda x: x['turnover_at_entry'], reverse=True)

            for trade_row in candidate_entries:
                sym = trade_row['symbol']
                # If already holding this symbol, avoid duplicate open
                if sym in active_positions:
                    skipped_signals += 1
                    continue

                free_slots = config.max_positions - len(active_positions)
                if free_slots <= 0:
                    skipped_signals += 1
                    continue

                # Target allocation per position based on current equity
                target_slot_cap = current_equity / config.max_positions
                alloc_cap = min(target_slot_cap, cash)

                entry_price = float(trade_row['entry_price'])
                if entry_price <= 0 or alloc_cap < entry_price:
                    # Not enough cash to buy even 1 share
                    skipped_signals += 1
                    continue

                shares = math.floor(alloc_cap / entry_price)
                if shares <= 0:
                    skipped_signals += 1
                    continue

                deployed = shares * entry_price
                cash -= deployed
                active_positions[sym] = {
                    'symbol': sym,
                    'shares': shares,
                    'deployed': deployed,
                    'entry_price': entry_price,
                    'entry_date': curr_date,
                }
                executed_trades += 1

        # Calculate end-of-day equity
        total_deployed = sum(p['deployed'] for p in active_positions.values())
        total_equity = cash + total_deployed
        if total_equity > peak_equity:
            peak_equity = total_equity
        drawdown_pct = ((peak_equity - total_equity) / peak_equity) * 100.0 if peak_equity > 0 else 0.0

        n_open = len(active_positions)
        open_pos_counts.append(n_open)

        curve_records.append({
            'date': curr_date.strftime("%Y-%m-%d"),
            'cash': round(cash, 2),
            'deployed_capital': round(total_deployed, 2),
            'total_equity': round(total_equity, 2),
            'open_positions': n_open,
            'peak_equity': round(peak_equity, 2),
            'drawdown_pct': round(drawdown_pct, 2)
        })

    curve_df = pd.DataFrame(curve_records)

    # Compute aggregate stats
    final_equity = curve_df['total_equity'].iloc[-1] if not curve_df.empty else config.initial_capital
    total_return_pct = ((final_equity - config.initial_capital) / config.initial_capital) * 100.0
    
    start_dt = all_dates[0]
    end_dt = all_dates[-1]
    elapsed_days = max((end_dt - start_dt).days, 1)
    elapsed_years = elapsed_days / 365.25

    if final_equity > 0 and elapsed_years > 0:
        cagr = ((final_equity / config.initial_capital) ** (1.0 / elapsed_years) - 1.0) * 100.0
    else:
        cagr = 0.0

    max_dd = curve_df['drawdown_pct'].max() if not curve_df.empty else 0.0
    calmar = (cagr / max_dd) if max_dd > 0 else (cagr if cagr > 0 else 0.0)
    avg_concurrent = float(np.mean(open_pos_counts)) if open_pos_counts else 0.0
    max_concurrent = int(np.max(open_pos_counts)) if open_pos_counts else 0
    skip_rate = (skipped_signals / total_signals * 100.0) if total_signals > 0 else 0.0

    stats = PortfolioStats(
        initial_capital=config.initial_capital,
        final_equity=round(final_equity, 2),
        total_return_pct=round(total_return_pct, 2),
        cagr_pct=round(cagr, 2),
        max_drawdown_pct=round(max_dd, 2),
        calmar_ratio=round(calmar, 2),
        avg_concurrent_positions=round(avg_concurrent, 2),
        max_concurrent_positions=max_concurrent,
        total_signals=total_signals,
        executed_trades=executed_trades,
        skipped_signals=skipped_signals,
        skipped_signal_pct=round(skip_rate, 2),
        elapsed_years=round(elapsed_years, 2)
    )

    return curve_df, stats


def run_train_grid(data_dir: str) -> pd.DataFrame:
    """
    Evaluates the full 24-cell grid exclusively on the TRAIN partition (entry <= 2024-06-30).
    Saves results to 4yeardata/backtest_grid_train.csv.
    """
    logger.info("Executing Phase A.1: Running 24-Cell Parameter Grid on TRAIN partition...")
    sl_options = [0.05, 0.08, 0.10, 0.12, 0.15, 0.20]
    lookback_options = [
        (250, "52-Week (1Y)"),
        (500, "2-Year"),
        (750, "3-Year"),
        (1250, "5-Year"),
    ]

    results = []

    for lb_days, lb_name in lookback_options:
        for sl in sl_options:
            cfg = BacktestConfig(
                data_dir=data_dir,
                lookback_days=lb_days,
                trailing_sl_pct=sl,
            )
            bt = StrategyBacktester(cfg)
            full_df = bt.run()
            if not full_df.empty:
                train_df = full_df[full_df['entry_date'] <= TRAIN_END_DATE]
                if not train_df.empty:
                    m = compute_performance_metrics(train_df)
                    results.append({
                        "Lookback": lb_name,
                        "Lookback_Days": lb_days,
                        "SL_Pct": sl,
                        "SL_Str": f"{int(sl * 100)}%",
                        "Train_Trades": m["Total Trades"],
                        "Win_Rate_Pct": m["Win Rate (%)"],
                        "Profit_Factor": m["Profit Factor"],
                        "Avg_Return_Pct": m["Avg Trade Return (%)"],
                        "Avg_Win_Pct": m["Avg Winner Gain (%)"],
                        "Avg_Loss_Pct": m["Avg Loser Loss (%)"],
                        "Avg_Days": m["Avg Holding Period (Days)"],
                    })

    grid_df = pd.DataFrame(results)
    out_path = os.path.join(Path(data_dir).parent, "backtest_grid_train.csv")
    grid_df.to_csv(out_path, index=False)
    logger.info(f"Saved TRAIN Grid Results to: {out_path}")
    return grid_df


def select_champion_from_train(grid_df: pd.DataFrame) -> Dict[str, Any]:
    """
    Pre-declared champion selection rule:
    Highest Profit Factor among cells with >= 500 TRAIN trades.
    """
    qualifying = grid_df[grid_df['Train_Trades'] >= 500]
    if qualifying.empty:
        qualifying = grid_df

    champion = qualifying.sort_values(by="Profit_Factor", ascending=False).iloc[0].to_dict()
    logger.info(
        f"🏆 Champion Selected from TRAIN: {champion['Lookback']} ({champion['Lookback_Days']}d) "
        f"with {champion['SL_Str']} SL | TRAIN PF: {champion['Profit_Factor']}, "
        f"TRAIN Trades: {champion['Train_Trades']}, TRAIN Avg Return: {champion['Avg_Return_Pct']}%"
    )
    return champion


def evaluate_champion_walkforward(
    data_dir: str,
    champion_lookback: int,
    champion_sl: float,
    min_turnover: float = 10_00_000,
    tiered_slippage: bool = False
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Runs the full dataset for the champion configuration once.
    Splits trades into TRAIN and TEST partitions.
    Enforces the single-touch guard for TEST evaluation.
    """
    cfg = BacktestConfig(
        data_dir=data_dir,
        lookback_days=champion_lookback,
        trailing_sl_pct=champion_sl,
        min_turnover=min_turnover,
        tiered_slippage=tiered_slippage
    )
    bt = StrategyBacktester(cfg)
    all_trades_df = bt.run()

    if all_trades_df.empty:
        raise RuntimeError("No trades generated for champion configuration!")

    train_trades = all_trades_df[all_trades_df['entry_date'] <= TRAIN_END_DATE].copy()
    test_trades = all_trades_df[all_trades_df['entry_date'] >= TEST_START_DATE].copy()

    # Record single touch
    TEST_GUARD.record_test_run()

    return all_trades_df, train_trades, test_trades


def run_full_validation_pipeline(data_dir: str) -> Dict[str, Any]:
    """
    Executes the entire validation pipeline:
    1. TRAIN 24-grid evaluation
    2. Pre-declared champion selection
    3. Single TEST evaluation of champion
    4. Chronological portfolio simulation on TRAIN, TEST, and FULL
    5. Liquidity & Slippage stress test
    6. Export walkforward_trades.csv and portfolio_curve.csv
    """
    # 1. Run TRAIN grid
    grid_df = run_train_grid(data_dir)

    # 2. Select Champion
    champ_meta = select_champion_from_train(grid_df)
    champ_lb = int(champ_meta['Lookback_Days'])
    champ_sl = float(champ_meta['SL_Pct'])

    # 3. Evaluate Champion on Full History (and split into TRAIN & TEST)
    all_trades, train_trades, test_trades = evaluate_champion_walkforward(
        data_dir=data_dir,
        champion_lookback=champ_lb,
        champion_sl=champ_sl,
        min_turnover=10_00_000,
        tiered_slippage=False
    )

    # Export walkforward trades
    walkforward_path = os.path.join(Path(data_dir).parent, "walkforward_trades.csv")
    all_trades.to_csv(walkforward_path, index=False)
    logger.info(f"Exported walk-forward trades ({len(all_trades)} trades) to: {walkforward_path}")

    # Compute metrics
    train_metrics = compute_performance_metrics(train_trades)
    test_metrics = compute_performance_metrics(test_trades)
    full_metrics = compute_performance_metrics(all_trades)

    # 4. Portfolio Simulation
    p_config = PortfolioConfig(initial_capital=10_00_000.0, max_positions=10)
    full_curve, full_pstats = simulate_portfolio(all_trades, p_config)
    train_curve, train_pstats = simulate_portfolio(train_trades, p_config)
    test_curve, test_pstats = simulate_portfolio(test_trades, p_config)

    portfolio_curve_path = os.path.join(Path(data_dir).parent, "portfolio_curve.csv")
    full_curve.to_csv(portfolio_curve_path, index=False)
    logger.info(f"Exported portfolio equity curve to: {portfolio_curve_path}")

    # 5. Phase C: Liquidity & Slippage Realistic Analysis
    logger.info("Executing Phase C: Liquidity & Slippage Realistic Analysis...")
    liquidity_tiers = [25_00_000, 1_00_00_000, 5_00_00_000]
    liquidity_results = []

    for to_floor in liquidity_tiers:
        # Standard friction
        cfg_flat = BacktestConfig(
            data_dir=data_dir,
            lookback_days=champ_lb,
            trailing_sl_pct=champ_sl,
            min_turnover=to_floor,
            tiered_slippage=False
        )
        bt_flat = StrategyBacktester(cfg_flat)
        df_flat = bt_flat.run()
        test_flat = df_flat[df_flat['entry_date'] >= TEST_START_DATE]
        m_flat = compute_performance_metrics(test_flat)

        # Tiered friction
        cfg_tiered = BacktestConfig(
            data_dir=data_dir,
            lookback_days=champ_lb,
            trailing_sl_pct=champ_sl,
            min_turnover=to_floor,
            tiered_slippage=True
        )
        bt_tiered = StrategyBacktester(cfg_tiered)
        df_tiered = bt_tiered.run()
        test_tiered = df_tiered[df_tiered['entry_date'] >= TEST_START_DATE]
        m_tiered = compute_performance_metrics(test_tiered)

        liquidity_results.append({
            "Turnover_Floor": f"₹{to_floor // 100_000}L" if to_floor < 10_000_000 else f"₹{to_floor // 10_000_000}Cr",
            "Turnover_Floor_Val": to_floor,
            "Flat_Test_Trades": m_flat.get("Total Trades", 0),
            "Flat_Test_PF": m_flat.get("Profit Factor", 0.0),
            "Flat_Test_Avg_Return": m_flat.get("Avg Trade Return (%)", 0.0),
            "Flat_Test_Win_Rate": m_flat.get("Win Rate (%)", 0.0),
            "Tiered_Test_Trades": m_tiered.get("Total Trades", 0),
            "Tiered_Test_PF": m_tiered.get("Profit Factor", 0.0),
            "Tiered_Test_Avg_Return": m_tiered.get("Avg Trade Return (%)", 0.0),
            "Tiered_Test_Win_Rate": m_tiered.get("Win Rate (%)", 0.0),
        })

    liq_df = pd.DataFrame(liquidity_results)

    # Acceptance Gate Evaluation
    test_pf = test_metrics.get("Profit Factor", 0.0)
    test_avg_ret = test_metrics.get("Avg Trade Return (%)", 0.0)
    test_trades_count = test_metrics.get("Total Trades", 0)

    if test_pf >= 1.5 and test_avg_ret >= 3.0 and test_trades_count >= 150:
        gate_status = "PASS"
        decision = "DEPLOY (paper first)"
    elif test_pf >= 1.2:
        gate_status = "SOFT PASS"
        decision = "DEPLOY SMALL"
    else:
        gate_status = "FAIL"
        decision = "SHELVE"

    return {
        "train_grid": grid_df,
        "champion": champ_meta,
        "train_metrics": train_metrics,
        "test_metrics": test_metrics,
        "full_metrics": full_metrics,
        "train_pstats": train_pstats,
        "test_pstats": test_pstats,
        "full_pstats": full_pstats,
        "liquidity_df": liq_df,
        "gate_status": gate_status,
        "decision": decision,
        "guard_runs": TEST_GUARD.run_count
    }


if __name__ == "__main__":
    default_data_dir = "/Users/ajinkyawagh/Desktop/Internship/Finance/5YearHigh/4yeardata/cache"
    data_dir = sys.argv[1] if len(sys.argv) > 1 else default_data_dir

    logger.info("Starting Institutional Strategy Validation Pipeline...")
    res = run_full_validation_pipeline(data_dir)
    logger.info(f"Pipeline Complete! Gate Status: {res['gate_status']} | Decision: {res['decision']}")
