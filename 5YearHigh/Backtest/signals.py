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
