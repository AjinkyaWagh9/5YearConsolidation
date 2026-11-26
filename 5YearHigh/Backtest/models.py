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
