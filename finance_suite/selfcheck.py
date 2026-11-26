"""
Installation self-check: verifies a source checkout or a built app folder
without opening a screener window, logging in, or using the network.

    KiteLogin.exe --self-check          (console: prints the report)
    FinanceSuite.exe --self-check       (windowed: shows a summary dialog)
    python -m finance_suite.selfcheck

The report is also written to <suite data dir>/self_check.txt.
Exit code 0 = no failures (warnings allowed).
"""

from __future__ import annotations

import importlib
import os
import pkgutil
import platform
import sqlite3
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import List, Tuple

OK, WARN, FAIL = "OK  ", "WARN", "FAIL"

# Modules that are development tools, not part of the running app.
_SKIP_MODULES = {"finance_suite.five_year_high.validate", "finance_suite.selfcheck"}

REQUIRED_LIBS = [
    "PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets", "PySide6.QtSvg", "PySide6.QtSvgWidgets",
    "matplotlib.backends.backend_qtagg", "numpy", "pandas", "pyarrow",
    "kiteconnect", "twisted", "autobahn", "yfinance", "httpx", "openpyxl", "tenacity", "certifi",
]
OPTIONAL_LIBS = {
    "sounddevice": "alerts fall back to winsound.Beep",
    "tvDatafeed": "charts fall back to Yahoo/Kite",
    "plyer": "desktop notifications fall back to in-app toasts",
}


class Report:
    def __init__(self):
        self.rows: List[Tuple[str, str, str]] = []

    def add(self, status, what, detail=""):
        self.rows.append((status, what, detail))

    @property
    def failures(self):
        return [r for r in self.rows if r[0] == FAIL]

    @property
    def warnings(self):
        return [r for r in self.rows if r[0] == WARN]

    def text(self) -> str:
        lines = [f"Finance Suite self-check — {time.strftime('%Y-%m-%d %H:%M:%S')}", ""]
        lines += [f"[{s}] {w}" + (f" — {d}" if d else "") for s, w, d in self.rows]
        lines += ["", f"Result: {len(self.failures)} failure(s), {len(self.warnings)} warning(s)"]
        return "\n".join(lines)


def _writable(d: Path) -> bool:
    try:
        d.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=d, prefix=".selfcheck_", delete=True):
            pass
        return True
    except OSError:
        return False


def _check_runtime(r: Report):
    r.add(OK, "Python", f"{platform.python_version()} ({platform.architecture()[0]}) on {platform.platform()}")
    if sys.maxsize <= 2 ** 32:
        r.add(WARN, "32-bit Python", "large caches can exhaust the 2 GB address space; use 64-bit")
    r.add(OK, "Mode", f"frozen build at {Path(sys.executable).parent}" if getattr(sys, "frozen", False)
          else f"source checkout ({Path(__file__).resolve().parents[1]})")


def _check_modules(r: Report):
    import finance_suite
    bad = 0
    names = ["finance_suite.shell", "finance_suite.kite_login"]
    for pkg in ("core", "five_year_high", "consolidation"):
        p = importlib.import_module(f"finance_suite.{pkg}")
        names += [f"finance_suite.{pkg}.{m.name}" for m in pkgutil.iter_modules(p.__path__)
                  if not m.name.startswith("__") and "." not in m.name and m.name != "kite_secrets"]
    for name in names:
        if name in _SKIP_MODULES:
            continue
        try:
            importlib.import_module(name)
        except Exception as e:
            bad += 1
            r.add(FAIL, f"import {name}", f"{type(e).__name__}: {e}")
    if not bad:
        r.add(OK, "App modules", f"{len(names) - len(_SKIP_MODULES & set(names))} imported")


def _check_libs(r: Report):
    missing = []
    for lib in REQUIRED_LIBS:
        try:
            importlib.import_module(lib)
        except Exception as e:
            missing.append(lib)
            r.add(FAIL, f"library {lib}", f"{type(e).__name__}: {e}")
    if not missing:
        r.add(OK, "Required libraries", f"{len(REQUIRED_LIBS)} present")
    for lib, fallback in OPTIONAL_LIBS.items():
        try:
            importlib.import_module(lib)
        except Exception:
            r.add(WARN, f"optional library {lib} missing", fallback)


def _check_qt(r: Report):
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QImageReader
    app = QApplication.instance() or QApplication(sys.argv[:1])
    r.add(OK, "Qt platform plugin", app.platformName())
    fmts = {bytes(f).decode() for f in QImageReader.supportedImageFormats()}
    r.add(OK if "svg" in fmts else FAIL, "Qt SVG image plugin", "" if "svg" in fmts else "arrow icons will not render")


def _check_data(r: Report):
    from finance_suite.core import kite_auth
    from finance_suite.five_year_high import config as fyh
    from finance_suite.consolidation import config as con

    for title, cfg in (("5YearHigh", fyh), ("Consolidation", con)):
        d = Path(cfg.DATA_DIR)
        r.add(OK if _writable(d) else FAIL, f"{title} data folder writable", str(d))
        db = Path(cfg.CACHE_DB)
        if not db.exists():
            r.add(WARN, f"{title} database", f"not created yet ({db.name}); built on first use")
        else:
            try:
                with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as c:
                    n = c.execute("select count(*) from sqlite_master where type='table'").fetchone()[0]
                r.add(OK, f"{title} database", f"{db.name}, {n} tables, {db.stat().st_size / 1e6:.0f} MB")
            except sqlite3.Error as e:
                r.add(FAIL, f"{title} database", f"{db}: {e}")

    daily = Path(con.DAILY_DIR)
    n_parquet = len(list(daily.glob("*.parquet"))) if daily.exists() else 0
    r.add(OK if n_parquet else WARN, "Consolidation price history",
          f"{n_parquet} parquet files in {daily}" if n_parquet else f"none in {daily}; use 'Update Cache' once")
    eq = Path(con.DATA_DIR) / "nse_equities.json"
    r.add(OK if eq.exists() else WARN, "NSE equities list", str(eq) if eq.exists() else "missing; rebuilt from Kite on next cache update")

    suite = Path(kite_auth.SUITE_DATA_DIR)
    r.add(OK if _writable(suite) else FAIL, "Shared data folder writable (token, locks)", str(suite))

    if kite_auth.is_configured():
        r.add(OK, "Kite API credentials", "configured")
    else:
        r.add(FAIL, "Kite API credentials",
              "missing: rebuild with finance_suite/core/kite_secrets.py present, or set KITE_API_KEY / KITE_API_SECRET")
    token = kite_auth.load_access_token(legacy_files=[fyh.TOKEN_FILE, con.TOKEN_FILE])
    r.add(OK if token else WARN, "Today's Kite login", "token found" if token else "none yet; run KiteLogin")

    from finance_suite.five_year_high.main import resource_path
    for asset in ("up_arrow.svg", "down_arrow.svg"):
        ok = os.path.exists(resource_path(asset))
        r.add(OK if ok else WARN, f"UI asset {asset}", "" if ok else "table sort arrows will be missing")


def run() -> Report:
    r = Report()
    for step in (_check_runtime, _check_modules, _check_libs, _check_qt, _check_data):
        try:
            step(r)
        except Exception as e:
            r.add(FAIL, f"self-check step {step.__name__}", f"{type(e).__name__}: {e}")
            r.add(FAIL, "traceback", traceback.format_exc().strip().splitlines()[-1])
    return r


def main(show_dialog: bool = True) -> int:
    r = run()
    text = r.text()
    out = None
    try:
        from finance_suite.core.kite_auth import SUITE_DATA_DIR
        out = Path(SUITE_DATA_DIR) / "self_check.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
    except OSError:
        pass
    if sys.stdout is not None:
        print(text)
        if out:
            print(f"\nReport saved to {out}")
    if show_dialog:
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox
            QApplication.instance() or QApplication(sys.argv[:1])
            summary = "\n".join(f"[{s}] {w}" for s, w, _ in r.failures + r.warnings) or "Everything looks good."
            box = QMessageBox.critical if r.failures else QMessageBox.information
            box(None, "Finance Suite self-check",
                f"{len(r.failures)} failure(s), {len(r.warnings)} warning(s)\n\n{summary}"
                + (f"\n\nFull report: {out}" if out else ""))
        except Exception:
            pass
    return 1 if r.failures else 0


if __name__ == "__main__":
    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.exit(main(show_dialog=False))
