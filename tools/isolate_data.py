"""
Keep test runs away from live data.

Several 5YearHigh tests write positions, notes and cache rows (and log lines) through the
app's normal DB layer, so without this they land in the real
5YearHigh/data/stock_cache.db (they did, for a long time). isolate() points
both apps' database and token files at throwaway copies BEFORE any database
module is imported, and refuses to run if one already was.

Called from the repo-root conftest.py and 5YearHigh/tests/conftest.py.
"""

from __future__ import annotations

import atexit
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

_DB_MODULES = ("finance_suite.five_year_high.db", "finance_suite.consolidation.db")
_done = False


def _copy_sqlite(src: Path, dst: Path) -> None:
    """Consistent copy of a live WAL database (never a raw file copy)."""
    if not src.exists():
        return
    with sqlite3.connect(f"file:{src}?mode=ro", uri=True) as s, sqlite3.connect(dst) as d:
        s.backup(d)


def isolate() -> Path:
    global _done
    if _done:
        return Path(os.environ["FINANCE_SUITE_TEST_TMP"])
    already = [m for m in _DB_MODULES if m in sys.modules]
    if already:
        raise RuntimeError(f"test isolation too late: {already} already imported against live data")

    tmp = Path(tempfile.mkdtemp(prefix="finance_suite_tests_"))
    atexit.register(shutil.rmtree, tmp, ignore_errors=True)
    os.environ["FINANCE_SUITE_TEST_TMP"] = str(tmp)
    os.environ["FINANCE_SUITE_DATA_DIR"] = str(tmp / "suite")      # shared token file

    from finance_suite.five_year_high import config as fyh
    from finance_suite.consolidation import config as con

    for name, cfg, db_name in (("five_year_high", fyh, "stock_cache.db"),
                               ("consolidation", con, "consolidation.db")):
        d = tmp / name
        d.mkdir()
        live_db = Path(cfg.CACHE_DB)
        _copy_sqlite(live_db, d / db_name)                       # tests may rely on real data
        cfg.CACHE_DB = d / db_name
        cfg.TOKEN_FILE = d / "access_token.json"
        # 5YearHigh's main.py attaches a file handler (and crash/faulthandler
        # files beside it) at import time; keep test logs out of the live log.
        cfg.LOG_FILE = d / Path(cfg.LOG_FILE).name

    _done = True
    return tmp
