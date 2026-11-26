"""
5YearHigh Pro — Kite Connect Daily Login
========================================
Run this once each morning before starting the app.

    python -m finance_suite.five_year_high.kite_login

Opens Zerodha login in your browser, auto-captures the request token via a
local redirect server, exchanges it for an access token and saves it to the
suite-wide token file (shared by both apps; see finance_suite/core/kite_auth.py).

Also re-caches all NSE + BSE instrument tokens — required whenever
the instrument format has changed or tokens are missing.
"""

import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
logger = logging.getLogger("kite_login")

# Launched directly as a file (e.g. an IDE "Run" button) instead of with
# `python -m`: re-run this module as part of the package so relative imports work.
if __name__ == "__main__" and not __package__:
    import runpy as _runpy, sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))   # repo root
    _runpy.run_module("finance_suite.five_year_high.kite_login", run_name="__main__", alter_sys=True)
    raise SystemExit(0)


from ..core.kite_auth import run_browser_login
from .config import TOKEN_FILE


def login():
    kite = run_browser_login("5YearHigh Pro", mirror_files=[TOKEN_FILE])
    if kite is None:
        return False

    cache_instruments(kite)

    print()
    print("=" * 58)
    print("  Ready! Run:  python -m finance_suite.five_year_high")
    print("=" * 58)
    print()
    return True


def cache_instruments(kite):
    """Refresh this app's instrument-token cache from an authenticated Kite
    session (also called by the Finance Suite's combined login)."""
    # Cache instruments for BOTH NSE and BSE
    print("\n  Caching instrument tokens (NSE + BSE)…")
    try:
        from .db import save_instruments, init_db
        init_db()

        nse_instruments = [i for i in kite.instruments("NSE") if i.get("instrument_type") == "eq"]
        save_instruments(nse_instruments)
        print(f"  ✅ NSE: {len(nse_instruments):,} instruments cached")

        bse_instruments = [i for i in kite.instruments("BSE") if i.get("instrument_type") == "eq"]
        save_instruments(bse_instruments)
        print(f"  ✅ BSE: {len(bse_instruments):,} instruments cached")

    except Exception as e:
        print(f"  ⚠️  Instrument caching failed: {e}")
        print("     The app will attempt to cache on first use.")


if __name__ == "__main__":
    login()