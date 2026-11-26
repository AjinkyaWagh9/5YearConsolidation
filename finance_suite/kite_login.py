"""
Finance Suite — daily Kite login for both screeners.

    python -m finance_suite.kite_login      (from the repo root)
    KiteLogin.exe                           (in the built app folder)
    KiteLogin.exe --self-check              (verify the installed app; no login)

One browser login saves today's token to the shared token file (both apps
read it) and refreshes both apps' instrument-token caches, so neither app
needs its own login step.
"""

import logging
import sys

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

# Launched directly as a file: re-run as part of the package so relative imports work.
if __name__ == "__main__" and not __package__:
    import runpy as _runpy
    from pathlib import Path as _Path
    sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))   # repo root
    _runpy.run_module("finance_suite.kite_login", run_name="__main__", alter_sys=True)
    raise SystemExit(0)

from .core.kite_auth import run_browser_login


def login() -> bool:
    from .five_year_high.config import TOKEN_FILE as FYH_TOKEN
    from .consolidation.config import TOKEN_FILE as CON_TOKEN

    # Mirror to each app's legacy token file too, so older standalone builds
    # also pick up today's login.
    kite = run_browser_login("Finance Suite", mirror_files=[FYH_TOKEN, CON_TOKEN])
    if kite is None:
        return False

    from .five_year_high.kite_login import cache_instruments as cache_5yearhigh
    from .consolidation.kite_login import cache_instruments as cache_consolidation

    print("\n  ── 5YearHigh Pro ──")
    cache_5yearhigh(kite)
    print("\n  ── Consolidation ──")
    cache_consolidation(kite)

    print()
    print("=" * 58)
    print("  Ready! Start the Finance Suite (both screeners are logged in).")
    print("=" * 58)
    print()
    return True


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--self-check" in argv:
        from .selfcheck import main as selfcheck_main
        return selfcheck_main(show_dialog=False)
    return 0 if login() else 1


if __name__ == "__main__":
    sys.exit(main())
