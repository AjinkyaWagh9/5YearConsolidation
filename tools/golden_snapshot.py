"""
Golden-output snapshot for the merger regression check.

Runs each screener's pure logic against a *copy* of a database backup (never
the live DB) and prints a deterministic JSON snapshot. Compare snapshots taken
before and after a refactor -- they must be byte-identical.

    python tools/golden_snapshot.py fyh    --db <backup.db> --layout package > fyh.json
    python tools/golden_snapshot.py consol --db <backup.db> --layout package > consol.json

--layout flat     : legacy layout (5YearHigh/Scripts, Consolidation/*.py)
--layout package  : finance_suite.* packages
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _loader(app: str, layout: str):
    if layout == "flat":
        sys.path.insert(0, str(REPO / ("5YearHigh/Scripts" if app == "fyh" else "Consolidation")))
        return lambda name: importlib.import_module(name)
    sys.path.insert(0, str(REPO))
    pkg = "finance_suite.five_year_high" if app == "fyh" else "finance_suite.consolidation"
    return lambda name: importlib.import_module(f"{pkg}.{name}")


def _round(obj):
    if isinstance(obj, float):
        return round(obj, 6)
    if isinstance(obj, dict):
        return {k: _round(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_round(v) for v in obj]
    return obj


def snapshot_fyh(load, db_copy: Path) -> dict:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    config = load("config")
    config.CACHE_DB = db_copy                      # must precede db import
    config.LOG_FILE = db_copy.parent / "5yearhigh.log"   # keep the live log untouched (main.py logs at import)
    db = load("db")
    cache_date = db._get_conn().execute(
        "SELECT cache_date FROM stock_cache GROUP BY cache_date ORDER BY COUNT(*) DESC LIMIT 1"
    ).fetchone()[0]
    db._today = lambda: cache_date                 # freeze "today" to the cached day
    main = load("main")
    out = {"cache_date": cache_date, "lookback_days": config.get_lookback_days(), "exchanges": {}}
    for exch in ("NSE", "BSE"):
        cached = db.get_all_cached_for_exchange(exch)
        rows = []
        for sym in sorted(cached):
            c = cached[sym]
            for f in (0.90, 0.97, 0.995, 1.0, 1.02):
                for vol in (1_000, 500_000):
                    r = main.screen_from_cache(sym, sym, exch, c, c["high_5y"] * f, vol)
                    rows.append([sym, f, vol, r])
        out["exchanges"][exch] = {"n_cached": len(cached), "results": rows}
    return out


def snapshot_consol(load, db_copy: Path) -> dict:
    config = load("config")
    config.CACHE_DB = db_copy
    db = load("db")
    engine = load("engine")
    dfs = db.load_all_historical_dfs("NSE")
    cands = []
    for sym in sorted(dfs):
        try:
            res = engine.evaluate_base_candidate(
                df=dfs[sym], symbol=sym,
                lookback_days=config.DEFAULT_LOOKBACK_BARS,
                min_drop_pct=config.DEFAULT_DROP_PCT,
                base_window_days=config.DEFAULT_WINDOW_DAYS,
                band_pct=config.CORRIDOR_BAND_PCT,
                tolerance_pct=config.IN_RANGE_TOLERANCE,
                min_avg_turnover=config.DEFAULT_MIN_TURNOVER,
                min_avg_volume=config.DEFAULT_MIN_VOLUME,
                min_price=config.DEFAULT_MIN_PRICE,
                recovery_guard_ratio=config.RECOVERY_GUARD_RATIO,
            )
        except Exception as e:  # mirror ScreenerScanWorker: errors skip the symbol
            res = {"__error__": type(e).__name__}
        if res is not None:
            cands.append(res)
    live = [engine.update_candidate_live(dict(c), c.get("CMP", 0) * 1.03, proximity_alert_pct=config.PROXIMITY_ALERT_PCT)
            for c in cands if "__error__" not in c]
    return {"n_dfs": len(dfs), "data_dir": str(config.DATA_DIR.relative_to(REPO)),
            "candidates": cands, "live_update": live}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("app", choices=["fyh", "consol"])
    ap.add_argument("--db", required=True, type=Path)
    ap.add_argument("--layout", choices=["flat", "package"], default="package")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="golden_"))
    os.environ["FINANCE_SUITE_DATA_DIR"] = str(tmp / "suite")   # shared token file, never the live one
    db_copy = tmp / args.db.name
    shutil.copy2(args.db, db_copy)
    load = _loader(args.app, args.layout)
    snap = snapshot_fyh(load, db_copy) if args.app == "fyh" else snapshot_consol(load, db_copy)
    json.dump(_round(snap), sys.stdout, sort_keys=True, default=str, indent=0)
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
