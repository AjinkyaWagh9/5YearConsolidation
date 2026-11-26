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


def run_symbol_all_combos(symbol, df_signals, combos, sl_pct=0.05, friction_pct=0.0015) -> dict:
    results = {}
    for combo in combos:
        if len(combo) == 3:
            holding, target, sl = combo
        else:
            holding, target = combo
            sl = sl_pct
        results[combo] = run_symbol(symbol, df_signals, sl, target, holding, friction_pct)
    return results

