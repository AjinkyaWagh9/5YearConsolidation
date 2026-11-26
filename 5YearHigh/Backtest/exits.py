def simulate_exit(opens, highs, lows, closes, dates, entry_idx, entry_price,
                  sl_pct, target_pct, holding_days, friction_pct) -> dict:
    n = len(closes)
    last = min(entry_idx + holding_days, n - 1)
    sl_level = round(entry_price * (1 - sl_pct), 4)
    tgt_level = round(entry_price * (1 + target_pct), 4)

    run_high = highs[entry_idx]
    run_low = lows[entry_idx]
    exit_idx = last
    exit_price = round(float(closes[last]), 4)
    exit_reason = "time"

    for i in range(entry_idx, last + 1):
        run_high = max(run_high, highs[i])
        run_low = min(run_low, lows[i])
        if lows[i] <= sl_level:
            exit_idx = i
            exit_price = round(float(min(opens[i], sl_level)), 4)
            exit_reason = "stop_loss"
            break
        if highs[i] >= tgt_level:
            exit_idx = i
            exit_price = round(float(max(opens[i], tgt_level)), 4)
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
