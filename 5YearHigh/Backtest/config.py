from pathlib import Path

HISTORICAL_DIR = Path(
    "/Users/ajinkyawagh/Desktop/STARTUP/Inside Box Strategy/data/historical"
)
MIN_TURNOVER = 100_000_000        # ₹10 crore signal-day turnover
LOOKBACK_SESSIONS = 1250          # ~5 years of trading days
SL_PCT = 0.05                     # default 5% stop loss
STOP_LOSSES = [0.04, 0.05, 0.06, 0.08, 0.10]
FRICTION_PCT = 0.0015             # 0.15% roundtrip
HOLDING_PERIODS = [10, 15, 20, 30]
TARGETS = [0.10, 0.12, 0.15, 0.20]

