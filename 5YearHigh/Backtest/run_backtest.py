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


def run(data_dir, out_dir, combos, sl_pct=config.SL_PCT, min_turnover=config.MIN_TURNOVER,
        lookback=config.LOOKBACK_SESSIONS, friction_pct=config.FRICTION_PCT,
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

    for combo, trades in results.items():
        if len(combo) == 3:
            holding, target, sl = combo
            tag = f"sl{int(round(sl * 100))}_h{holding}_t{int(round(target * 100))}"
        else:
            holding, target = combo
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
    p.add_argument("--stop-losses", type=float, nargs="+", default=config.STOP_LOSSES)
    p.add_argument("--targets", type=float, nargs="+", default=config.TARGETS)
    p.add_argument("--holding-periods", type=int, nargs="+", default=config.HOLDING_PERIODS)
    args = p.parse_args()

    combos = [
        (h, t, sl)
        for sl in args.stop_losses
        for h in args.holding_periods
        for t in args.targets
    ]
    summary = run(
        data_dir=Path(args.data_dir), out_dir=Path(args.out_dir), combos=combos,
        sl_pct=config.SL_PCT, min_turnover=config.MIN_TURNOVER,
        lookback=config.LOOKBACK_SESSIONS, friction_pct=config.FRICTION_PCT,
        max_symbols=args.max_symbols,
    )
    print(summary.to_string(index=False))


if __name__ == "__main__":
    main()

