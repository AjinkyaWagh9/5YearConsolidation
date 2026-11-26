"""
Consolidation — Configuration & Settings (config.py)
===================================================
Manages system paths, parameters for consolidation quantitative screening,
and Zerodha Kite Connect credentials / session management.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Optional, Set

logger = logging.getLogger("consolidation.config")

# ── Zerodha Kite Connect Credentials ────────────────────────────────────────
# Shared by the whole suite: env vars > finance_suite/core/kite_secrets.py.
from ..core import kite_auth as _kite_auth
from ..core.kite_auth import KITE_API_KEY, KITE_API_SECRET, is_configured  # noqa: F401

# ── Paths ────────────────────────────────────────────────────────────────────
# Source checkout home for this app's data (repo/Consolidation). The code lives
# in repo/finance_suite/consolidation, so this is no longer __file__-relative.
APP_HOME = Path(__file__).resolve().parents[2] / "Consolidation"

if getattr(sys, "frozen", False):
    _exe_dir = Path(sys.executable).parent
    if sys.platform == "win32":
        _base = Path(os.environ.get("APPDATA", str(Path.home()))) / "Consolidation"
    elif sys.platform == "darwin":
        _base = Path.home() / "Library" / "Application Support" / "Consolidation"
    else:
        _base = Path.home() / ".consolidation"

    def _writable_dir(d: Path) -> bool:
        try:
            d.mkdir(parents=True, exist_ok=True)
            probe = d / ".write_test"
            probe.write_text("")
            probe.unlink()
            return True
        except OSError:
            return False

    # Prefer a local data folder next to the exe (portable mode), but only if
    # it is writable: under C:\Program Files it is not, and using it would
    # crash on the first database write. Then the per-user folder is used.
    if ((_exe_dir / "data").exists() or (_exe_dir / "Daily").exists()) and _writable_dir(_exe_dir / "data"):
        DATA_DIR = _exe_dir / "data"
    else:
        DATA_DIR = _base

    # Locate Daily parquet folder across possible user paste locations
    DAILY_DIR = DATA_DIR / "Daily"
    cand_dirs = [
        _exe_dir / "data" / "Daily",
        _exe_dir / "Daily",
        _exe_dir / "data",
        _base / "Daily",
        _base,
    ]
    for cand in cand_dirs:
        if cand.is_dir() and (any(cand.glob("*_daily.parquet")) or any(cand.glob("*.parquet"))):
            DAILY_DIR = cand
            break
else:
    DATA_DIR = APP_HOME / "data"
    DAILY_DIR = DATA_DIR / "Daily"
    # Fallback if parquet files are in data/ or root Daily/
    if not (DAILY_DIR.exists() and any(DAILY_DIR.glob("*.parquet"))):
        for cand in [APP_HOME / "Daily", DATA_DIR]:
            if cand.is_dir() and (any(cand.glob("*_daily.parquet")) or any(cand.glob("*.parquet"))):
                DAILY_DIR = cand
                break

DATA_DIR.mkdir(parents=True, exist_ok=True)
DAILY_DIR.mkdir(parents=True, exist_ok=True)

TOKEN_FILE = DATA_DIR / "access_token.json"
CACHE_DB = DATA_DIR / "consolidation.db"
LOG_FILE = DATA_DIR / "screener.log"

# Migrate existing fallen_giants.db to consolidation.db if present
_legacy_db = DATA_DIR / "fallen_giants.db"
if _legacy_db.exists() and not CACHE_DB.exists():
    try:
        shutil.move(_legacy_db, CACHE_DB)
    except Exception:
        pass

# Pre-bundled database support if frozen
if getattr(sys, "frozen", False) and not CACHE_DB.exists():
    _bundle_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    _exe_dir = Path(sys.executable).parent
    _db_candidates = [
        _exe_dir / "data" / "consolidation.db",
        _exe_dir / "consolidation.db",
        _bundle_dir / "data" / "consolidation.db",
        _bundle_dir / "consolidation.db",
    ]
    for _bundled_db in _db_candidates:
        if _bundled_db.exists():
            try:
                shutil.copy2(_bundled_db, CACHE_DB)
                logger.info("Copied initial database from %s to %s", _bundled_db, CACHE_DB)
                break
            except Exception as e:
                logger.warning("Failed to copy bundled DB from %s: %s", _bundled_db, e)

# Seed the official NSE equities list the same way. The build bundles it, but
# it is only ever read from DATA_DIR; without this a fresh install had to
# download it from NSE on first use (which fails offline or when NSE blocks).
if getattr(sys, "frozen", False) and not (DATA_DIR / "nse_equities.json").exists():
    _bundle_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    for _bundled_eq in (_bundle_dir / "data" / "nse_equities.json", _bundle_dir / "nse_equities.json"):
        if _bundled_eq.exists():
            try:
                shutil.copy2(_bundled_eq, DATA_DIR / "nse_equities.json")
                logger.info("Copied bundled NSE equities list to %s", DATA_DIR)
                break
            except Exception as e:
                logger.warning("Failed to copy bundled NSE equities list: %s", e)

# ── Quantitative Screening Parameters ───────────────────────────────────────
LOOKBACK_OPTIONS = {
    "1 Year (252 bars)": 252,
    "2 Years (504 bars)": 504,
    "3 Years (756 bars)": 756,
    "5 Years (1260 bars)": 1260,
}
DEFAULT_LOOKBACK_BARS = 756  # 3 Years

DROP_PCT_OPTIONS = {
    "30%": 0.30,
    "40%": 0.40,
    "50%": 0.50,
    "60%": 0.60,
    "70%": 0.70,
}
DEFAULT_DROP_PCT = 0.50  # 50%

WINDOW_DAYS_OPTIONS = {
    "30": 30,
    "60": 60,
    "90": 90,
}
DEFAULT_WINDOW_DAYS = 60  # 60 Trading Days

VOLUME_OPTIONS = {
    "None": 0,
    "> 50,000 shares": 50_000,
    "> 100,000 shares": 100_000,
    "> 250,000 shares": 250_000,
    "> 500,000 shares": 500_000,
}
DEFAULT_MIN_VOLUME = 100_000
DEFAULT_MIN_TURNOVER = 10_000_000.0  # ₹1 Crore (30-day average daily turnover in ₹)

PRICE_OPTIONS = {
    "≥ ₹50": 50.0,
    "≥ ₹100": 100.0,
    "≥ ₹200": 200.0,
    "≥ ₹500": 500.0,
    "All Prices": 0.0,
}
DEFAULT_MIN_PRICE = 50.0  # Floor price: exclude penny stocks below ₹50

# Base Corridor & Tolerance Settings (Fixed per logic.md)
CORRIDOR_BAND_PCT = 0.20    # ±20% corridor: [0.80 * Mean, 1.20 * Mean]
IN_RANGE_TOLERANCE = 0.95   # >= 95% of closes inside corridor
RECOVERY_GUARD_RATIO = 1.00 # Strict: current_drop >= min_drop_pct * 1.0 so Drop % strictly matches filter

# Visual Alert Threshold
PROXIMITY_ALERT_PCT = 2.0   # Trigger visual toast when within 2% of Upper Base Boundary

# ── Concurrency & Real-time Settings ────────────────────────────────────────
from ..core.ratelimit import KITE_HISTORICAL_RATE_LIMIT  # noqa: E402,F401  (shared limiter)
KITE_WORKERS = 3               # Worker threads for Kite API calls
TICK_BATCH_MS = 250            # WebSocket tick processing interval (ms)
MAX_KITE_SUBSCRIPTIONS = 3000

# ── Token Management ────────────────────────────────────────────────────────
def save_access_token(access_token: str):
    """Save today's access token to the suite-wide token file (shared by both
    apps). Also mirrored to this app's legacy TOKEN_FILE for older builds."""
    _kite_auth.save_access_token(access_token, mirror_files=[TOKEN_FILE])


def load_access_token() -> Optional[str]:
    """Load today's access token (newest of shared + legacy file). None if expired or missing."""
    return _kite_auth.load_access_token(legacy_files=[TOKEN_FILE])


# ── Genuine NSE Equity Universe Filtering ────────────────────────────────────

_official_nse_equities: Optional[Set[str]] = None


def get_official_nse_equities() -> Set[str]:
    """
    Returns set of official active NSE equity symbols (series EQ, BE).
    Caches to data/nse_equities.json locally for instant offline startup.
    """
    global _official_nse_equities
    if _official_nse_equities is not None:
        return _official_nse_equities

    cache_file = DATA_DIR / "nse_equities.json"
    if cache_file.exists():
        try:
            _official_nse_equities = set(json.loads(cache_file.read_text(encoding="utf-8")))
            if _official_nse_equities:
                return _official_nse_equities
        except Exception:
            pass

    try:
        import urllib.request
        import csv
        url = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            lines = resp.read().decode("utf-8").splitlines()
            reader = csv.DictReader(lines)
            syms = [
                r["SYMBOL"].strip().upper()
                for r in reader
                if r.get(" SERIES", "").strip() in ("EQ", "BE")
            ]
            if syms:
                cache_file.write_text(json.dumps(syms, indent=2), encoding="utf-8")
                _official_nse_equities = set(syms)
                return _official_nse_equities
    except Exception as e:
        logger.debug(f"Could not refresh official NSE equity master online: {e}")

    _official_nse_equities = set()
    return _official_nse_equities


def is_genuine_nse_equity(symbol: str, name: str = "") -> bool:
    """
    Strict filter for genuine NSE Equity stocks:
    Excludes:
    - BSE stocks (only NSE)
    - Mutual funds
    - Indices (spaces, 'NIFTY 50', 'INDIA VIX', etc.)
    - Government securities, Treasury bills, SDLs, bonds (starts with digit, or suffixes -GS, -TB, -SG, -N0..9, etc.)
    - ETFs & Liquid Case (ends with BEES, ETF, CASE, LIQUID, or named ETF/Liquid/Bees)
    """
    s = symbol.upper().strip()
    n = name.upper().strip() if name else ""
    if not s or " " in s:
        return False
    # No bonds, SDLs, debt, T-Bills (starts with digit or bond/debt series)
    if re.match(r"^\d", s):
        return False
    base_sym = re.sub(r"-(BE|BZ)$", "", s)
    if any(suffix in base_sym for suffix in [
        "-GS", "-TB", "-SG", "-N0", "-N1", "-N2", "-N3", "-N4", "-N5",
        "-N6", "-N7", "-N8", "-N9", "-NE", "-NF", "-ND", "-SM", "-ST",
        "-NAV", "-IV", "-GB"
    ]):
        return False
    # No ETFs, Gold/Silver ETFs, Liquid ETFs, Liquidcase
    if s.endswith("BEES") or s.endswith("ETF") or s.endswith("CASE") or s.endswith("LIQUID"):
        return False
    if s.startswith("LIQUID"):
        return False
    if any(etf_kw in s for etf_kw in (
        "TOP100CASE", "GROWWEV", "BHARATBOND", "ICICIB22", "EBANKNIFTY",
        "PSUBNKIETF", "SBISMLETF", "NIFTYBETF", "BBNPNBETF", "AONENIFTY",
        "LIQUIDBETA", "BBETF0432", "LICNETFN50", "MOVALUE", "ITAXIS",
        "UNIONGOLD", "HDFCGOLD", "SETFGOLD", "BSLGOLDETF"
    )):
        return False
    if any(k in n for k in ("ETF", "EXCHANGE TRADED FUND", "MUTUAL FUND", "INDEX FUND", "LIQUID FUND", "NIFTY 50 INDEX")):
        return False
    return True


def is_valid_nse_equity(symbol: str, name: str = "") -> bool:
    """Combines genuine equity heuristic checks with official NSE equity master list."""
    if not is_genuine_nse_equity(symbol, name):
        return False
    official = get_official_nse_equities()
    if official:
        clean = re.sub(r"-(BE|BZ)$", "", symbol.replace(".NS", "").replace(".BO", "").strip().upper())
        return clean in official
    return True