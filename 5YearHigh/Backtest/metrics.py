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
    def _sort_key(k):
        if len(k) == 3:
            return (k[2], k[0], k[1])
        return k

    for key in sorted(results.keys(), key=_sort_key):
        if len(key) == 3:
            holding, target, sl = key
            row = {"sl_pct": sl, "holding_days": holding, "target_pct": target}
        else:
            holding, target = key
            row = {"holding_days": holding, "target_pct": target}
        row.update(summarize(results[key]))
        rows.append(row)
    return pd.DataFrame(rows)

