
"""
5YearHigh Pro — Configuration & Kite Connect Token Manager
============================================================
Edit KITE_API_KEY and KITE_API_SECRET below with your Zerodha credentials.
Access token is refreshed daily via the login flow.
"""

import os
import sys
import json
import time
import re
from pathlib import Path

# ── Zerodha Kite Connect Credentials ────────────────────────────────────────
# Priority: environment variables > local kite_secrets.py (git-ignored; copy
# kite_secrets.example.py). PyInstaller bundles kite_secrets.py automatically.
try:
    from . import kite_secrets as _kite_secrets
except ImportError:
    _kite_secrets = None
KITE_API_KEY    = os.environ.get("KITE_API_KEY")    or getattr(_kite_secrets, "KITE_API_KEY",    "your_api_key_here")
KITE_API_SECRET = os.environ.get("KITE_API_SECRET") or getattr(_kite_secrets, "KITE_API_SECRET", "your_api_secret_here")

import shutil

# ── Paths ────────────────────────────────────────────────────────────────────
# When running from source, keep data alongside the project (./data).
# Source checkout home for this app's data/assets (repo/5YearHigh). The code
# lives in repo/finance_suite/five_year_high, so this is no longer __file__-relative.
APP_HOME = Path(__file__).resolve().parents[2] / "5YearHigh"

# When frozen by PyInstaller, the app may live in a read-only location
# (e.g. Program Files), so store the DB / token / log in a per-user folder.
if getattr(sys, "frozen", False):
    if sys.platform == "win32":
        _base = Path(os.environ.get("APPDATA", str(Path.home()))) / "5YearHigh"
    elif sys.platform == "darwin":
        _base = Path.home() / "Library" / "Application Support" / "5YearHigh"
    else:
        _base = Path.home() / ".5yearhigh"
    DATA_DIR = _base
else:
    DATA_DIR = APP_HOME / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

TOKEN_FILE   = DATA_DIR / "access_token.json"
CACHE_DB     = DATA_DIR / "stock_cache.db"
LOG_FILE     = DATA_DIR / "5yearhigh.log"

# On first run of frozen executable, copy pre-bundled stock_cache.db if available
if getattr(sys, "frozen", False) and not CACHE_DB.exists():
    _bundle_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    _bundled_db = _bundle_dir / "data" / "stock_cache.db"
    if not _bundled_db.exists():
        _bundled_db = _bundle_dir / "stock_cache.db"
    if _bundled_db.exists():
        try:
            shutil.copy2(_bundled_db, CACHE_DB)
        except Exception:
            pass

# ── Screening Parameters ────────────────────────────────────────────────────
FIVE_YEAR_DAYS       = 5 * 365 + 2       # Days of history to fetch (max depth)
DEFAULT_LOOKBACK_DAYS = FIVE_YEAR_DAYS   # Default lookback window in calendar days
_lookback_days       = DEFAULT_LOOKBACK_DAYS

PROXIMITY_THRESHOLDS = [0.05, 0.04, 0.03, 0.02, 0.01] # Stepwise check: 5%, 4%, 3%, 2%, 1%
# Volume filter — fixed turnover threshold
# traded_value = volume_traded × CMP  (total ₹ value traded today so far)
# Stock passes if traded_value >= MIN_TRADED_VALUE
MIN_TRADED_VALUE     = 1_00_00_000        # ₹1 Crore — default minimum traded value today


def get_lookback_days() -> int:
    """Current lookback window in calendar days for finding the period high."""
    return _lookback_days


def set_lookback_days(days: int):
    """Update the lookback window in calendar days (clamped to >= 1)."""
    global _lookback_days
    _lookback_days = max(1, int(days))

# Runtime-adjustable copy of the volume threshold. MIN_TRADED_VALUE is the
# default baked in at startup; the UI can raise/lower this live via
# set_min_traded_value(). Read it through get_min_traded_value() everywhere so
# changes take effect immediately without restarting.
_min_traded_value = MIN_TRADED_VALUE


def get_min_traded_value() -> float:
    """Current minimum traded value (₹) for the volume filter."""
    return _min_traded_value


def set_min_traded_value(value: float):
    """Update the volume threshold at runtime (clamped to ≥ 0)."""
    global _min_traded_value
    _min_traded_value = max(0.0, float(value))

# ── Volume-spike filter ──────────────────────────────────────────────────────
# Optional live-market filter on the intraday volume-spike % (today's cumulative
# volume vs the same time yesterday). Off by default so the table is unchanged
# until the user opts in; when enabled, only stocks whose spike is known and
# ≥ the threshold are shown.
DEFAULT_VOL_SPIKE_PCT = 30.0
_vol_spike_filter_on  = False
_min_vol_spike_pct    = DEFAULT_VOL_SPIKE_PCT


def get_vol_spike_filter_enabled() -> bool:
    """Whether the volume-spike filter is currently active."""
    return _vol_spike_filter_on


def set_vol_spike_filter_enabled(enabled: bool):
    """Enable/disable the volume-spike filter at runtime."""
    global _vol_spike_filter_on
    _vol_spike_filter_on = bool(enabled)


def get_min_vol_spike_pct() -> float:
    """Current minimum volume-spike % for the filter."""
    return _min_vol_spike_pct


def set_min_vol_spike_pct(value: float):
    """Update the volume-spike threshold (%) at runtime."""
    global _min_vol_spike_pct
    _min_vol_spike_pct = float(value)

# ── Above-high price filter ─────────────────────────────────────────────────
# Optional live-market filter to show only stocks trading at or above their
# period high (CMP >= Period High). Off by default.
_above_high_filter_on = False


def get_above_high_filter_enabled() -> bool:
    """Whether the 'above high price' filter is currently active."""
    return _above_high_filter_on


def set_above_high_filter_enabled(enabled: bool):
    """Enable/disable the 'above high price' filter at runtime."""
    global _above_high_filter_on
    _above_high_filter_on = bool(enabled)

# ── Real-time Settings ──────────────────────────────────────────────────────
SCAN_WORKERS         = 40                  # Parallel threads for batch scan
WEBSOCKET_RECONNECT  = 5                   # Seconds before WS reconnect
TICK_PROCESS_INTERVAL = 2                  # Seconds between tick-batch processing

# ── Audio Alert Settings ────────────────────────────────────────────────────
BEEP_BASE_FREQ       = 800                 # Hz — base frequency for beep
BEEP_MAX_FREQ        = 2400                # Hz — max frequency (intense alert)
BEEP_BASE_INTERVAL   = 1.0                 # Seconds between beeps at threshold
BEEP_MIN_INTERVAL    = 0.08                # Fastest beep interval (like parking)
BEEP_DURATION_MS     = 120                 # Duration of each beep in ms


# ── Token Management ────────────────────────────────────────────────────────
def save_access_token(access_token: str):
    """Save today's access token to disk."""
    payload = {
        "access_token": access_token,
        "timestamp": time.time(),
        "date": time.strftime("%Y-%m-%d"),
    }
    TOKEN_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def load_access_token() -> str | None:
    """Load today's access token. Returns None if expired or missing."""
    if not TOKEN_FILE.exists():
        return None
    try:
        data = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
        # Token is valid only for today
        if data.get("date") == time.strftime("%Y-%m-%d"):
            return data["access_token"]
        return None
    except (json.JSONDecodeError, KeyError):
        return None


def is_configured() -> bool:
    """Check if API credentials are set (not placeholder)."""
    return (
        KITE_API_KEY != "your_api_key_here"
        and KITE_API_SECRET != "your_api_secret_here"
    )


# ── Filter / Exclusion Lists ────────────────────────────────────────────────
def is_liquidcase(symbol: str = "", company: str = "", tradingsymbol: str = "") -> bool:
    """
    Check if an instrument is an ETF, Liquid/Overnight fund, BEES, G-Sec/Debt fund,
    INVIT, or REIT (e.g. LIQUIDCASE, LIQUIDBEES, LIQUIDETF, SBILIQETF, LTGILTBEES, etc.).

    These funds continuously hit artificial 5-year highs or distort equity momentum
    scanners because they accrue daily interest or track broad indices/debt.
    """
    s = (symbol or "").upper().strip()
    t = (tradingsymbol or "").upper().strip()
    c = (company or "").upper().strip()

    # Clean ticker suffix if present (e.g. LIQUIDCASE.NS -> LIQUIDCASE, LIQUIDCASE-EQ -> LIQUIDCASE)
    s_clean = s.split(".")[0].split("-")[0]
    t_clean = t.split(".")[0].split("-")[0]

    # Known BSE scrip codes for liquid / overnight / ETF funds
    bse_liquid_codes = {
        "544089", "541097", "541946", "543813", "543946", "543973",
        "544010", "544159", "544182", "544208", "544284", "544573",
        "544828", "590096", "590139",
    }
    if s_clean in bse_liquid_codes or t_clean in bse_liquid_codes:
        return True

    # Check symbol / tradingsymbol patterns
    for sym in (s, t, s_clean, t_clean):
        if not sym:
            continue
        # 1. Liquid & Overnight funds (LIQUIDCASE, LIQUIDBEES, LIQUID, LIQUID1, LIQUIDADD, LIQGRWBEES, SBILIQETF...)
        if sym == "LIQUID" or sym.startswith("LIQUID") or sym.startswith("LIQ"):
            return True
        if "LIQUIDCASE" in sym or "LIQUIDBEES" in sym or "LIQUIDETF" in sym or "LIQBEES" in sym:
            return True

        # 2. Nippon BEES series (NIFTYBEES, BANKBEES, GOLDBEES, LTGILTBEES, PHARMABEES, etc.)
        if sym.endswith("BEES") or "BEES" in sym:
            return True

        # 3. ETFs containing 'ETF' (excluding JETFREIGHT which is an equity stock)
        if "ETF" in sym:
            if not sym.startswith("JETFREIGHT"):
                return True

        # 4. INAV symbols
        if sym.endswith("INAV") or "INAV" in sym:
            return True

        # 5. Gilt, Gold, Silver ETFs
        if sym.endswith("GILT") or sym.endswith("GOLD") or sym.endswith("SILVER"):
            return True

        # 6. INVITs & REITs
        if "INVIT" in sym or "REIT" in sym:
            return True

    # Check company / name description
    if c:
        words = set(re.findall(r"[A-Z0-9]+", c))
        if {"ETF", "ETFS", "BEES", "INVIT", "REIT", "INAV"} & words:
            return True
        if "EXCHANGE TRADED FUND" in c or "EXCHANGE-TRADED" in c:
            return True
        if (
            "NIFTY 1D RATE" in c
            or "CRISIL LIQUID" in c
            or "LIQUID OVERNIGHT" in c
            or "LIQUID RATE" in c
            or "LIQUID FUND" in c
        ):
            return True
        if "G-SEC" in c or "GILT ETF" in c or "GOLD ETF" in c or "SILVER ETF" in c:
            return True

    return False


# Semantic alias
is_etf_or_liquid = is_liquidcase