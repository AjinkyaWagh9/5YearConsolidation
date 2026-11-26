"""
5YearHigh Pro — NSE/BSE 5-Year High Alert System (Zerodha Edition)
=====================================================================
Architecture:
  1. Historical cache  — yfinance, 40 workers, ~3-4 min for full NSE
                         Triggered by "Build Cache" button (or auto on startup)
  2. Live scan         — Kite Connect LTP / WebSocket against the cache
                         Near-instant once cache is warm

Install:
    pip install PySide6 pandas kiteconnect yfinance

Run:
    python3 kite_login.py   # once each morning
    python3 main.py
"""

import os
import sys
import threading
import time
import logging
import faulthandler
import traceback
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import atexit

from PySide6.QtCore import (
    Qt, QThread, Signal, QTimer, QSize, QModelIndex,
    QSortFilterProxyModel, QAbstractTableModel, QStringListModel,
    QPersistentModelIndex, QDate, QEvent
)
from PySide6.QtGui import (
    QColor, QFont, QPainter, QPen, QBrush, QPalette, QCursor,
    QStandardItemModel, QStandardItem,
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QRadioButton, QCheckBox, QSpinBox,
    QTableView, QHeaderView, QFrame, QProgressBar, QLineEdit,
    QButtonGroup, QAbstractItemView, QStatusBar,
    QStyledItemDelegate, QStyleOptionViewItem, QStyle,
    QDialog, QDialogButtonBox, QMessageBox, QComboBox,
    QScrollArea, QTabWidget, QFileDialog, QInputDialog,
    QCompleter, QDoubleSpinBox, QMenu,
    QDateEdit, QCalendarWidget, QScrollBar,
)

# Launched directly as a file (e.g. an IDE "Run" button) instead of with
# `python -m`: re-run this module as part of the package so relative imports work.
if __name__ == "__main__" and not __package__:
    import runpy as _runpy, sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))   # repo root
    _runpy.run_module("finance_suite.five_year_high.main", run_name="__main__", alter_sys=True)
    raise SystemExit(0)


from .config import (
    APP_HOME,
    KITE_API_KEY, KITE_API_SECRET, SCAN_WORKERS, LOG_FILE,
    load_access_token, save_access_token, is_configured,
    get_min_traded_value, set_min_traded_value,
    get_lookback_days, set_lookback_days,
    get_vol_spike_filter_enabled, set_vol_spike_filter_enabled,
    get_min_vol_spike_pct, set_min_vol_spike_pct,
    get_above_high_filter_enabled, set_above_high_filter_enabled,
    is_liquidcase,
)
from .db import (
    init_db, get_cached, set_cached,
    get_cache_coverage, get_db_stats, get_build_history,
    get_all_cached_for_exchange, get_all_instrument_tokens,
    save_instruments, get_all_stocks_from_db, add_open_position,
    get_all_cached_symbols,
    get_all_bonus_announcements, save_bonus_announcement,
    recompute_cached_highs,
)
from .engine import (
    KiteProvider, YFinanceProvider, screen_stock,
    check_proximity, check_volume, compute_metrics,
)
from .cache_builder import CacheBuilderWorker
from .ticker import KiteTickerWorker
from .positions import (
    compute_position_metrics, OpenPositionsModel,
    add_open_position, close_position, delete_open_position,
    update_position_high, update_position_custom_sl, update_position_target, clear_custom_sl,
    OPEN_COLUMNS, OPEN_CLOSE_COL, OPEN_DELETE_COL,
    CLOSED_COLUMNS, compute_net_sell, _STRATEGY_LABELS,
    ClosedPositionsModel, export_closed_to_xlsx
)
from .targets import TargetsProxyModel, TARGET_COLUMNS, TARGET_CLOSE_COL, TARGET_DELETE_COL
from .notes import (
    StrategyNotesModel, StrategyNotesProxyModel, NOTE_COLUMNS,
    export_strategy_notes_to_excel, _format_date, NotesCellDelegate
)
from ..core import logsetup
from ..core.alerts import (
    start_parking_alert, stop_parking_alert,
    intensity_description,
)
from .stocks import NSE_STOCKS, BSE_STOCKS
from .chart_panel import StockChartPanel
from .bonus_tracker import BonusTrackerWorker
from .volume_spike import PrevDayVolumeTracker
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl

logger = logging.getLogger("5yearhigh")


# Crash artefacts live next to the log file (the per-user data dir — see
# config.LOG_FILE). CRASH_FILE captures Python tracebacks written directly
# (independent of the logging system, so it survives even if logging failed to
# initialise). FAULT_FILE captures native crashes — a Qt/C++ abort or segfault
# that never produces a Python traceback — via the stdlib faulthandler.
CRASH_FILE = LOG_FILE.parent / "crash.txt"
FAULT_FILE = LOG_FILE.parent / "faulthandler.log"

# The faulthandler stream must stay open for the whole process — faulthandler
# writes to it from a signal/abort context, so it must never be GC'd.
_fault_stream = None


def _emergency_write(path, text):
    """Write directly to a file, swallowing every error. Used on paths where the
    logging system may not exist yet (boot) or may be dead (native crash)."""
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        pass


def _setup_logging():
    """Log to a rotating file in the per-user data dir (and the console when one
    exists), so crashes are recoverable from a windowed .exe build that has no
    console. See LOG_FILE in config.py for the exact location.

    If the log file cannot be opened we record *why* to CRASH_FILE instead of
    swallowing it into a nonexistent stderr — otherwise a logging failure makes
    the app look like it "just stopped writing logs" with no explanation."""
    # Shared setup (finance_suite/core/logsetup.py): rotating file capped at
    # 2 MB x 3 backups, console only when a real stderr exists (a windowed
    # .exe has none), chatty third-party loggers quietened, repeated errors
    # collapsed. Inside the Finance Suite the shell has already configured
    # routed logging for both apps, so this is skipped.
    if logsetup.is_configured():
        return
    for path, e in logsetup.configure_app(LOG_FILE):  # never let logging setup crash boot
        _emergency_write(
            CRASH_FILE,
            f"\n===== logging setup failed {datetime.now():%Y-%m-%d %H:%M:%S} =====\n"
            f"Could not open log file {path}: {e!r}\n",
        )


def _enable_faulthandler():
    """Capture native crashes (Qt/C++ aborts, segfaults) that Python's
    excepthook never sees — e.g. 'QThread: Destroyed while thread is still
    running' aborting the process. Writes to FAULT_FILE, which stays open for
    the process lifetime."""
    global _fault_stream
    try:
        _fault_stream = open(FAULT_FILE, "a", encoding="utf-8")
        _fault_stream.write(
            f"\n===== session start {datetime.now():%Y-%m-%d %H:%M:%S} =====\n"
        )
        _fault_stream.flush()
        faulthandler.enable(file=_fault_stream, all_threads=True)
        atexit.register(lambda: _fault_stream.close() if _fault_stream else None)
    except Exception as e:  # pragma: no cover
        _emergency_write(CRASH_FILE, f"faulthandler setup failed: {e!r}\n")


def _install_excepthooks():
    """Route every uncaught exception — main thread, worker threads, and Qt
    slots (PySide6 funnels slot exceptions through sys.excepthook) — into the
    log file before the process dies, so 'it just crashed' leaves a trace.

    Every hook writes to CRASH_FILE *directly* in addition to logging, so the
    traceback survives even if the logging file handler never came up."""

    def _crash_dump(header, exc_type, exc_value, exc_tb):
        try:
            with open(CRASH_FILE, "a", encoding="utf-8") as f:
                f.write(f"\n===== {header} {datetime.now():%Y-%m-%d %H:%M:%S} =====\n")
                traceback.print_exception(exc_type, exc_value, exc_tb, file=f)
        except Exception:
            pass

    def _log_uncaught(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        _crash_dump("UNCAUGHT EXCEPTION", exc_type, exc_value, exc_tb)
        logger.critical("UNCAUGHT EXCEPTION",
                        exc_info=(exc_type, exc_value, exc_tb))

    sys.excepthook = _log_uncaught

    # Exceptions raised inside threads (Python 3.8+), e.g. QThread.run bodies.
    def _log_thread_exc(args):
        if issubclass(args.exc_type, SystemExit):
            return
        tname = args.thread.name if args.thread else "?"
        _crash_dump(f"UNCAUGHT EXCEPTION in thread {tname}",
                    args.exc_type, args.exc_value, args.exc_traceback)
        logger.critical(
            f"UNCAUGHT EXCEPTION in thread {tname}",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    threading.excepthook = _log_thread_exc


# crash.txt / faulthandler.log are appended to directly; trim them at startup
logsetup.cap_file(CRASH_FILE)
logsetup.cap_file(FAULT_FILE)
_setup_logging()
_enable_faulthandler()
_install_excepthooks()
logger.info("5YearHigh starting — logging to %s", LOG_FILE)

# Initialise DB at import time
init_db()


# =============================================================================
# COLOUR PALETTE
# =============================================================================
# Vibrant Modern Light Theme:
#   MAIN / ROOT   — luminous light slate (#F8FAFC)
#   TOPBAR & SIDE — pure crisp white (#FFFFFF) with refined slate border (#E2E8F0)
#   CARDS & TILES — snow white (#FFFFFF) with high-definition crisp borders (#E2E8F0)
#   TEXT          — deep slate (#0F172A) and rich muted slate (#64748B)
C = {
    "bg":        "#E8EEF5",   # main canvas background (cool slate, elegant contrast)
    "surface":   "#FFFFFF",   # topbar, dialogs, card bases
    "card":      "#FFFFFF",   # cards, tables, button backgrounds
    "border":    "#CBD5E1",   # crisp modern borders with clear definition
    "side":      "#E8EEF5",   # sidebar background
    "side_card": "#FFFFFF",   # sidebar cards
    "side_brd":  "#CBD5E1",   # sidebar card borders
    "accent":    "#2563EB",   # vibrant electric cobalt
    "accent2":   "#3B82F6",
    "green":     "#059669",   # vibrant emerald green
    "yellow":    "#D97706",   # vibrant amber gold
    "red":       "#E11D48",   # vibrant rose / crimson
    "blue":      "#2563EB",   # royal cobalt blue
    "purple":    "#7C3AED",   # vibrant electric violet
    "cyan":      "#0891B2",   # vibrant cyan
    "text":      "#0F172A",   # deep crisp slate typography
    "muted":     "#64748B",   # slate muted text
    "alert_bg":  "#FFE4E6",   # soft rose alert tint
    "near_bg":   "#FEF3C7",   # soft amber tint
    "normal_bg": "#FFFFFF",
}

def resource_path(relative_path):
    """ Get absolute path to resource, works for dev and for PyInstaller """
    candidates = []
    # 1. PyInstaller temp extraction dir / bundle dir
    if hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, relative_path))
        candidates.append(os.path.join(os.path.dirname(sys._MEIPASS), relative_path))
    # 2. Executable directory (for one-folder or frozen builds)
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        candidates.append(os.path.join(exe_dir, relative_path))
        candidates.append(os.path.join(exe_dir, "_internal", relative_path))
    # 3. Script directory and project root in dev mode
    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(script_dir, relative_path))
    candidates.append(os.path.join(os.path.dirname(script_dir), relative_path))
    candidates.append(os.path.join(str(APP_HOME), relative_path))
    # 4. Current working directory
    candidates.append(os.path.join(os.getcwd(), relative_path))

    for c in candidates:
        if os.path.exists(c):
            return c
    return os.path.join(script_dir, relative_path)

UP_ARROW = resource_path("up_arrow.svg").replace("\\", "/")
DOWN_ARROW = resource_path("down_arrow.svg").replace("\\", "/")

QSS = f"""
QMainWindow, QWidget#root {{ background: {C['bg']}; }}
QDialog, QMessageBox {{ background: {C['surface']}; color: {C['text']}; }}
QWidget {{ font-family: "Segoe UI", "SF Pro Display", "Inter", sans-serif; font-size: 11.5pt; font-weight: 500; color: {C['text']}; }}
QScrollBar:vertical {{ background: #F1F5F9; width: 8px; border-radius: 4px; }}
QScrollBar::handle:vertical {{ background: #CBD5E1; border-radius: 4px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: #94A3B8; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
QScrollBar:horizontal {{ background: #F1F5F9; height: 8px; border-radius: 4px; }}
QScrollBar::handle:horizontal {{ background: #CBD5E1; border-radius: 4px; min-width: 24px; }}
QScrollBar::handle:horizontal:hover {{ background: #94A3B8; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: none; }}
QTableView {{ background: #FAF8F5; border: 1px solid {C['border']}; border-radius: 10px; gridline-color: #E7E3DC; outline: none; selection-background-color: #EFF6FF; font-size: 11.5pt; font-weight: 500; }}
QTableView::item {{ padding: 0 10px; border: none; font-weight: 500; }}
QTableView::item:selected {{ background: #EFF6FF; color: #1E3A8A; font-weight: 600; }}
QHeaderView::section {{ background: #E2E8F0; color: #0F172A; font-size: 9.5pt; font-weight: 800; padding: 9px 10px; border: none; border-bottom: 2.5px solid {C['accent']}; border-right: 1px solid #CBD5E1; text-transform: uppercase; letter-spacing: 0.8px; }}
QHeaderView::section:hover {{ background: #CBD5E1; color: #0F172A; }}
QHeaderView::section:first {{ border-top-left-radius: 10px; }}
QHeaderView::section:last {{ border-right: none; border-top-right-radius: 10px; }}
QProgressBar {{ background: #E2E8F0; border-radius: 3px; height: 5px; border: none; }}
QProgressBar::chunk {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 {C['accent']},stop:1 #60A5FA); border-radius: 3px; }}
QSpinBox, QDoubleSpinBox, QLineEdit {{ background: {C['card']}; border: 1px solid #CBD5E1; border-radius: 6px; padding: 5px 9px; font-size: 11.5pt; font-weight: 500; color: {C['text']}; }}
QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus {{ border: 1px solid #2563EB; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-origin: border; subcontrol-position: top right; width: 22px; background: #F1F5F9; border-top-right-radius: 5px; border-left: 1px solid #CBD5E1; border-bottom: 1px solid #CBD5E1; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-origin: border; subcontrol-position: bottom right; width: 22px; background: #F1F5F9; border-bottom-right-radius: 5px; border-left: 1px solid #CBD5E1; border-top: none; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({UP_ARROW}); width: 10px; height: 10px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({DOWN_ARROW}); width: 10px; height: 10px; }}
QComboBox {{ background: {C['card']}; border: 1px solid #CBD5E1; border-radius: 6px; padding: 5px 9px; font-size: 11pt; font-weight: 500; color: {C['text']}; min-width: 85px; }}
QComboBox:focus {{ border: 1px solid #2563EB; }}
QComboBox QAbstractItemView {{ background: {C['card']}; border: 1px solid #CBD5E1; color: {C['text']}; selection-background-color: #EFF6FF; selection-color: #1E3A8A; }}
QToolTip {{ background: #FFFFFF; color: #0F172A; border: 1px solid #CBD5E1; border-radius: 6px; padding: 6px 12px; font-size: 10.5pt; font-weight: 500; }}
QTabWidget::pane {{ border: none; background: transparent; }}
QTabBar::tab {{ background: #D8E1EC; color: #334155; border: 1px solid #BAC7D5; border-bottom: none; border-top-left-radius: 8px; border-top-right-radius: 8px; padding: 10px 24px; margin-right: 4px; font-size: 10.5pt; font-weight: 600; }}
QTabBar::tab:selected {{ background: #FFFFFF; color: #0F172A; border: 1px solid #BAC7D5; border-bottom: none; border-top: 3.5px solid {C['accent']}; font-weight: bold; }}
QTabBar::tab:hover {{ color: #0F172A; background: #CAD5E2; }}
"""


# =============================================================================
# NOTIFICATIONS & MODELS
# =============================================================================
def os_notify(title: str, message: str):
    import sys
    import subprocess
    try:
        if sys.platform == "darwin":
            script = f'display notification "{message}" with title "{title}"'
            subprocess.run(["osascript", "-e", script], check=True)
        elif sys.platform == "win32":
            try:
                from plyer import notification
                notification.notify(title=title, message=message, timeout=10)
            except ImportError:
                pass
        elif sys.platform.startswith("linux"):
            subprocess.run(["notify-send", title, message], check=True)
    except Exception as e:
        logger.warning(f"OS notification failed: {e}")
        raise e


class SLFilterProxyModel(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._target_sl = None
        self._target_client = ""
        self._target_strategy = None      # None = all, else 0/1/2

    def set_target_sl(self, target):
        self._target_sl = target
        self.invalidate()

    def set_target_client(self, client_code: str):
        self._target_client = client_code
        self.invalidate()

    def set_target_strategy(self, strategy):
        self._target_strategy = strategy
        self.invalidateRowsFilter()

    def filterAcceptsRow(self, source_row, source_parent):
        idx0 = self.sourceModel().index(source_row, 0, source_parent)
        row_data = self.sourceModel().data(idx0, Qt.UserRole)
        if not row_data: return True
        
        if self._target_client:
            c = row_data.get("client_code") or ""
            if c != self._target_client:
                return False

        if self._target_strategy is not None:
            if row_data.get("sl_strategy", 0) != self._target_strategy:
                return False

        if self._target_sl is not None:
            if abs(row_data.get("stop_loss_pct", 0.10) - self._target_sl) >= 0.001:
                return False
                
        return True

    def lessThan(self, left, right):
        col = left.column()
        col_name = OPEN_COLUMNS[col] if 0 <= col < len(OPEN_COLUMNS) else ""
        l_data = self.sourceModel().data(self.sourceModel().index(left.row(), 0, left.parent()), Qt.UserRole)
        r_data = self.sourceModel().data(self.sourceModel().index(right.row(), 0, right.parent()), Qt.UserRole)
        if not l_data or not r_data:
            return super().lessThan(left, right)

        if col_name == "Symbol":
            return (l_data.get("symbol") or "").lower() < (r_data.get("symbol") or "").lower()
        elif col_name == "Date":
            return (l_data.get("open_date") or "") < (r_data.get("open_date") or "")
        elif col_name == "CMP (₹)":
            return (l_data.get("cmp") or 0.0) < (r_data.get("cmp") or 0.0)
        elif col_name == "Qty":
            return (l_data.get("qty") or 0) < (r_data.get("qty") or 0)
        elif col_name == "Buy (₹)":
            return (l_data.get("buy_price") or 0.0) < (r_data.get("buy_price") or 0.0)
        elif col_name == "Value (₹)":
            return (l_data.get("value") or 0.0) < (r_data.get("value") or 0.0)
        elif col_name == "Net Buy (₹)":
            l_net = l_data.get("net_buy", l_data.get("buy_price", 0.0)) or 0.0
            r_net = r_data.get("net_buy", r_data.get("buy_price", 0.0)) or 0.0
            return l_net < r_net
        elif col_name == "MTM (₹)":
            return (l_data.get("mtm") or 0.0) < (r_data.get("mtm") or 0.0)
        elif col_name == "MTM %":
            return (l_data.get("mtm_pct") or 0.0) < (r_data.get("mtm_pct") or 0.0)
        elif col_name == "Strategy":
            return (l_data.get("strategy") or "").lower() < (r_data.get("strategy") or "").lower()
        elif col_name == "S.L Type":
            l_strat = _STRATEGY_LABELS.get(l_data.get("sl_strategy", 0), "")
            r_strat = _STRATEGY_LABELS.get(r_data.get("sl_strategy", 0), "")
            return l_strat.lower() < r_strat.lower()
        elif col_name == "SL %":
            return (l_data.get("stop_loss_pct") or 0.10) < (r_data.get("stop_loss_pct") or 0.10)
        elif col_name == "Stop Loss (₹)":
            return (l_data.get("stop_loss") or 0.0) < (r_data.get("stop_loss") or 0.0)
        elif col_name == "To S.L":
            return (l_data.get("to_sl_pct") or 0.0) < (r_data.get("to_sl_pct") or 0.0)
        elif col_name == "S.L Status":
            l_stat = 1 if (l_data.get("cmp", 0) > l_data.get("stop_loss", 0)) else 0
            r_stat = 1 if (r_data.get("cmp", 0) > r_data.get("stop_loss", 0)) else 0
            return l_stat < r_stat

        return super().lessThan(left, right)


class ClosedPositionsProxyModel(QSortFilterProxyModel):
    def lessThan(self, left, right):
        col = left.column()
        col_name = CLOSED_COLUMNS[col] if 0 <= col < len(CLOSED_COLUMNS) else ""
        l_data = self.sourceModel().data(self.sourceModel().index(left.row(), 0, left.parent()), Qt.UserRole)
        r_data = self.sourceModel().data(self.sourceModel().index(right.row(), 0, right.parent()), Qt.UserRole)
        if not l_data or not r_data:
            return super().lessThan(left, right)

        if col_name == "Symbol":
            return (l_data.get("symbol") or "").lower() < (r_data.get("symbol") or "").lower()
        elif col_name == "Remarks":
            l_rem = str(l_data.get("strategy_note", "") or l_data.get("strategy", "") or "").strip()
            r_rem = str(r_data.get("strategy_note", "") or r_data.get("strategy", "") or "").strip()
            try:
                return float(l_rem) < float(r_rem)
            except ValueError:
                return l_rem.lower() < r_rem.lower()
        elif col_name == "Open Date":
            return (l_data.get("open_date") or "") < (r_data.get("open_date") or "")
        elif col_name == "Buy (₹)":
            return (l_data.get("buy_price") or 0.0) < (r_data.get("buy_price") or 0.0)
        elif col_name == "Qty":
            return (l_data.get("qty") or 0) < (r_data.get("qty") or 0)
        elif col_name == "Close Date":
            return (l_data.get("close_date") or "") < (r_data.get("close_date") or "")
        elif col_name == "Close (₹)":
            return (l_data.get("close_price") or 0.0) < (r_data.get("close_price") or 0.0)
        elif col_name == "Net Sell (₹)":
            l_ns = compute_net_sell(l_data.get("close_price", 0.0), l_data.get("cost_tier", "0.10%"))
            r_ns = compute_net_sell(r_data.get("close_price", 0.0), r_data.get("cost_tier", "0.10%"))
            return l_ns < r_ns
        elif col_name == "Booked P&L (₹)":
            return (l_data.get("pnl") or 0.0) < (r_data.get("pnl") or 0.0)
        elif col_name == "Days Held":
            def _get_days(r):
                try:
                    d1 = datetime.strptime(r.get("open_date", ""), "%Y-%m-%d")
                    d2 = datetime.strptime(r.get("close_date", ""), "%Y-%m-%d")
                    return (d2 - d1).days
                except Exception:
                    return 0
            return _get_days(l_data) < _get_days(r_data)
        elif col_name == "ROI %":
            l_buy = l_data.get("buy_price") or 0.0
            r_buy = r_data.get("buy_price") or 0.0
            l_roi = ((l_data.get("close_price", 0.0) - l_buy) / l_buy) if l_buy > 0 else 0.0
            r_roi = ((r_data.get("close_price", 0.0) - r_buy) / r_buy) if r_buy > 0 else 0.0
            return l_roi < r_roi
        elif col_name == "Highest (₹)":
            return (l_data.get("max_price_held") or 0.0) < (r_data.get("max_price_held") or 0.0)
        elif col_name == "Lowest (₹)":
            return (l_data.get("min_price_held") or 0.0) < (r_data.get("min_price_held") or 0.0)

        return super().lessThan(left, right)

# =============================================================================
# GLOBALS & HELPERS
# =============================================================================
COLUMNS = [
    "Symbol", "CMP (₹)", "P. High",
    "Proximity", "S.D.", "VOL.", "Vol Spike %", "Qty",
]
QTY_COL = COLUMNS.index("Qty")
VOL_SPIKE_COL = COLUMNS.index("Vol Spike %")


def _proximity_text(row: dict) -> str:
    """
    Display rules:
      crossed period high      → "+X.XX%"
      exactly at period high   → "AT HIGH"
      within 5% below          → "-X.XX%  (₹Y away)"
    """
    diff = row["diff_pct"]              # positive = above high
    if row.get("proximity_tag") == "new_high":
        return "AT HIGH" if abs(diff) < 0.005 else f"+{diff:.2f}%"
    away = max(0.0, row["high_5y"] - row["cmp"])
    return f"-{abs(diff):.2f}%  (₹{away:,.0f} away)"


class LinkDelegate(QStyledItemDelegate):
    """Makes a column clickable like a hyperlink."""
    def paint(self, painter, option, index):
        url = index.data(Qt.UserRole)
        text = index.data(Qt.DisplayRole)
        
        painter.save()
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect, option.palette.highlight())
            
        if url:
            painter.setPen(QPen(QColor(C["blue"])))
            font = option.font
            font.setUnderline(True)
            painter.setFont(font)
        else:
            painter.setPen(QPen(QColor(C["muted"])))
            
        painter.drawText(option.rect, Qt.AlignCenter, text or "—")
        painter.restore()
        
    def editorEvent(self, event, model, option, index):
        if event.type() == QEvent.Type.MouseButtonDblClick or event.type() == QEvent.Type.MouseButtonPress:
            url = index.data(Qt.UserRole)
            if url:
                QDesktopServices.openUrl(QUrl(url))
                return True
        return super().editorEvent(event, model, option, index)


class BonusDateFilterProxy(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.min_date = None
        self.max_date = None
        
    def set_date_range(self, min_date, max_date):
        self.min_date = min_date
        self.max_date = max_date
        self.invalidate()
        
    def filterAcceptsRow(self, source_row, source_parent):
        if not self.min_date or not self.max_date:
            return True
            
        model = self.sourceModel()
        idx = model.index(source_row, 0, source_parent)
        date_str = model.data(idx, Qt.DisplayRole)
        if not date_str:
            return True
            
        dt = QDate.fromString(date_str[:10], "yyyy-MM-dd")
        if not dt.isValid():
            return True
            
        return self.min_date <= dt <= self.max_date


class BonusNewsTableModel(QAbstractTableModel):
    COLUMNS = ["Date", "Event", "Company", "Exch", "Ratio", "Title", "PDF"]

    def __init__(self, data=None):
        super().__init__()
        self._data = data or []

    def rowCount(self, parent=QModelIndex()):
        return len(self._data)

    def columnCount(self, parent=QModelIndex()):
        return len(self.COLUMNS)

    def headerData(self, section, orientation, role):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.COLUMNS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid(): return None
        row = self._data[index.row()]
        col = index.column()

        if role == Qt.DisplayRole:
            if col == 0: return row.get("announcement_time", "")[:10]
            if col == 1:
                evt = row.get("event_type", "Bonus")
                return "🎁 Bonus" if evt == "Bonus" else "✂️ Split"
            if col == 2: return row.get("company", "")
            if col == 3: return "BSE" if row.get("source") == "BSE" else ("NSE" if row.get("source") == "NSE" else "")
            if col == 4: return row.get("ratio", "")
            if col == 5: return row.get("raw_title", "")
            if col == 6: return "📄 Open PDF" if row.get("pdf_url") else "—"

        elif role == Qt.UserRole:
            if col == 6: return row.get("pdf_url")
            return row
            
        elif role == Qt.ToolTipRole:
            if col == 5: return row.get("raw_title", "")
            
        elif role == Qt.ForegroundRole:
            if col == 4 and row.get("ratio"): return QColor("#15803D")
            if col == 5: return QColor("#1E293B")
            return QColor("#64748B")

        elif role == Qt.BackgroundRole:
            return QColor("#F2EFE9" if index.row() % 2 == 0 else "#FAF8F5")

        elif role == Qt.FontRole:
            f = QFont("Segoe UI", 11)
            f.setWeight(QFont.DemiBold if col in (1, 2, 4) else QFont.Medium)
            return f

        elif role == Qt.TextAlignmentRole:
            if col in (0, 1, 3, 4, 6):
                return int(Qt.AlignCenter)
            return int(Qt.AlignVCenter | Qt.AlignLeft)

        return None
        
    def prepend(self, ann: dict):
        self.beginInsertRows(QModelIndex(), 0, 0)
        self._data.insert(0, ann)
        self.endInsertRows()

    def set_data(self, data: list[dict]):
        self.beginResetModel()
        self._data = data
        self.endResetModel()


class StockTableModel(QAbstractTableModel):
    buy_requested = Signal(dict, int)   # row dict, quantity

    def __init__(self):
        super().__init__()
        self._data: list[dict] = []
        self._all:  list[dict] = []
        self._row_index: dict[str, int] = {}   # symbol → index in _data (O(1) tick updates)
        self._all_index: dict[str, dict] = {}  # symbol → row dict in _all (updates hidden rows too)
        self._editing_row: int = -1             # row index currently being edited (-1 = none)
        self._current_tag: str = "ALL"          # active filter chip

    def _passes_filters(self, row: dict) -> bool:
        """A row is visible only if it clears BOTH the volume threshold (a hard
        filter, always on) AND the active filter chip. The volume threshold is
        editable from the sidebar via config.set_min_traded_value()."""
        if is_liquidcase(row.get("symbol", ""), row.get("company", "")):
            return False
        if row.get("turnover", 0) < get_min_traded_value():
            return False
        # Volume-spike filter (opt-in): when active, only show stocks whose
        # spike % has been computed and clears the threshold. Rows still pending
        # a spike fetch (or without a Kite session) are hidden.
        if get_vol_spike_filter_enabled():
            spike = row.get("vol_spike_pct")
            if spike is None or spike < get_min_vol_spike_pct():
                return False
        # Above-high price filter (opt-in): when active, only show stocks
        # trading at or above their period high (CMP >= P. High).
        if get_above_high_filter_enabled():
            cmp = row.get("cmp", 0.0)
            high_5y = row.get("high_5y", 0.0)
            if high_5y <= 0 or cmp < high_5y:
                return False
        tag = self._current_tag
        if tag == "ALL":
            return True
        if tag == "volume":
            return bool(row.get("volume_passed"))
        return row.get("tag") == tag

    def _rebuild_index(self):
        self._row_index = {r["symbol"]: i for i, r in enumerate(self._data)}

    def rowCount(self, _=QModelIndex()):    return len(self._data)
    def columnCount(self, _=QModelIndex()): return len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return COLUMNS[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid(): return None
        row = self._data[index.row()]
        col = index.column()

        if role == Qt.DisplayRole:
            std_pts = row.get("std_20d_pts", 0.0) or 0.0
            std_text = f"₹{std_pts:,.2f}" if std_pts > 0 else "—"
            spike_val = row.get("vol_spike_pct")
            if spike_val is not None:
                if spike_val >= 999.0:
                    spike_text = ">500%"
                elif spike_val > 0:
                    spike_text = f"+{spike_val:.1f}%"
                else:
                    spike_text = f"{spike_val:.1f}%"
            else:
                spike_text = "—"
            return [
                row["symbol"],
                f"{row['cmp']:,.2f}",
                f"₹{row['high_5y']:,.2f}",
                _proximity_text(row),
                std_text,
                row.get("volume_label", ""),
                spike_text,
                "🛒 buy…",
            ][col]

        if role == Qt.EditRole and col == QTY_COL:
            return ""

        if role == Qt.BackgroundRole:
            return QColor(
                "#FEE2E2" if row["tag"] == "alert"
                else "#FEF3C7" if row["tag"] == "near"
                else ("#F2EFE9" if index.row() % 2 == 0 else "#FAF8F5")
            )

        if role == Qt.ForegroundRole:
            k = COLUMNS[col]
            if k == "Proximity":
                if row.get("proximity_tag") == "new_high":
                    at_high = abs(row["diff_pct"]) < 0.005
                    return QColor("#15803D" if at_high else "#DC2626")
                return QColor("#B45309")
            if k == "S.D.":
                return QColor("#2563EB")
            if k == "VOL.":
                return QColor("#15803D" if row.get("volume_passed") else "#94A3B8")
            if k == "Vol Spike %":
                val = row.get("vol_spike_pct")
                if val is None:
                    return QColor("#94A3B8")
                if val >= 100.0:
                    return QColor("#059669")
                if val > 0:
                    return QColor("#16A34A")
                if val < 0:
                    return QColor("#DC2626")
                return QColor("#64748B")
            if k == "Qty":
                return QColor("#94A3B8")
            if k in ("CMP (₹)", "Symbol", "P. High"):
                return QColor("#1E293B")
            return QColor("#64748B")

        if role == Qt.TextAlignmentRole:
            return Qt.AlignCenter | Qt.AlignVCenter

        if role == Qt.FontRole:
            f = QFont("Segoe UI", 11.5)
            f.setWeight(QFont.DemiBold if COLUMNS[col] in ("Symbol", "Proximity", "CMP (₹)", "S.D.", "P. High", "Vol Spike %") else QFont.Medium)
            return f

        if role == Qt.ToolTipRole:
            std_pct = row.get("std_20d_pct", 0.0) or 0.0
            std_pts = row.get("std_20d_pts", 0.0) or 0.0
            std_str = f"₹{std_pts:,.2f} (±{std_pct:.2f}%/day)" if std_pts > 0 else "N/A"
            spike_val = row.get("vol_spike_pct")
            prev_vol = row.get("prev_day_vol_at_t")
            if spike_val is not None and prev_vol is not None:
                spike_str = f"+{spike_val:.1f}%" if spike_val > 0 else f"{spike_val:.1f}%"
                vol_spike_info = f"<span style='color: #64748B;'>Volume Spike vs Yesterday (same time):</span> <b>{spike_str}</b> (Today: {row.get('latest_volume', 0):,.0f} vs Yesterday: {prev_vol:,.0f})<br/>"
            else:
                vol_spike_info = ""
            return (
                f"<div style='font-family: -apple-system, Segoe UI, sans-serif; font-size: 11pt; color: #1E293B; line-height: 1.4;'>"
                f"<b>{row['symbol']}</b> — {row['company']}<br/>"
                f"<span style='color: #64748B;'>CMP:</span> ₹{row['cmp']:,.2f} &nbsp;|&nbsp; <span style='color: #64748B;'>5Y High:</span> ₹{row['high_5y']:,.2f}<br/>"
                f"<span style='color: #64748B;'>20-Day Standard Deviation:</span> {std_str}<br/>"
                f"<span style='color: #64748B;'>Proximity:</span> {row.get('proximity_label','')}<br/>"
                f"<span style='color: #64748B;'>Traded value today:</span> {row.get('volume_label','')}<br/>"
                f"{vol_spike_info}"
                f"</div>"
            )

        if role == Qt.UserRole:
            return row

    def flags(self, index):
        base = super().flags(index)
        if index.isValid() and index.column() == QTY_COL:
            return base | Qt.ItemIsEditable
        return base

    def setData(self, index, value, role=Qt.EditRole):
        """User typed a quantity in the Qty column → request a buy."""
        if role != Qt.EditRole or not index.isValid() or index.column() != QTY_COL:
            return False
        try:
            qty = int(str(value).strip())
        except (TypeError, ValueError):
            return False
        if qty <= 0:
            return False
        row = self._data[index.row()]
        self.buy_requested.emit(dict(row), qty)
        return True

    def sort(self, column, order=Qt.AscendingOrder):
        self.layoutAboutToBeChanged.emit()
        keys = {0:"symbol", 1:"cmp", 2:"high_5y",
                3:"distance_pct", 4:"std_20d_pts", 5:"turnover", 6:"vol_spike_pct"}
        key = keys.get(column, "symbol")
        rev = order == Qt.DescendingOrder
        try:    self._data.sort(key=lambda r: (r.get(key) is not None, r.get(key, 0) or 0), reverse=rev)
        except (TypeError, ValueError):
            self._data.sort(key=lambda r: str(r.get(key,"")), reverse=rev)
        self._rebuild_index()
        self.layoutChanged.emit()

    def append_row(self, row: dict):
        # Never add excluded LIQUIDCASE stocks to live market
        if is_liquidcase(row.get("symbol", ""), row.get("company", "")):
            return

        # Always track in the backing list so the row stays fresh and can
        # appear later if its volume crosses the threshold.
        alert = row.get("tag") == "alert"
        if alert:
            self._all.insert(0, row)
        else:
            self._all.append(row)
        self._all_index[row["symbol"]] = row

        # Only show it if it clears the volume threshold + active chip.
        if not self._passes_filters(row):
            return
        if alert:
            self.beginInsertRows(QModelIndex(), 0, 0)
            self._data.insert(0, row)
            self._rebuild_index()
            self.endInsertRows()
        else:
            n = len(self._data)
            self.beginInsertRows(QModelIndex(), n, n)
            self._data.append(row)
            self._row_index[row["symbol"]] = n
            self.endInsertRows()

    def clear(self):
        self.beginResetModel()
        self._data.clear()
        self._all.clear()
        self._row_index.clear()
        self._all_index.clear()
        self.endResetModel()

    def all_rows(self): return list(self._all)

    def remove_row(self, symbol: str):
        """Remove a stock from both display and backing list."""
        if symbol in self._row_index:
            idx = self._row_index[symbol]
            self.beginRemoveRows(QModelIndex(), idx, idx)
            self._data.pop(idx)
            self._rebuild_index()
            self.endRemoveRows()
        self._all = [r for r in self._all if r["symbol"] != symbol]
        self._all_index.pop(symbol, None)

    def set_filter(self, tag: str):
        self._current_tag = tag
        self._apply_filters()

    def refresh_filter(self):
        """Re-apply the current filters — call after the volume threshold
        changes so newly-below-threshold rows disappear (and rows that now
        clear it reappear)."""
        self._apply_filters()

    def _apply_filters(self):
        self.beginResetModel()
        self._data = [r for r in self._all if self._passes_filters(r)]
        self._rebuild_index()
        self.endResetModel()

    def _sync_visibility(self, symbol: str, row: dict) -> bool:
        """Insert or remove a row from the visible set if its filter membership
        flipped (e.g. a volume-spike value arrived and now clears the filter, or
        a shown row dropped below it). Returns True if the visible set changed
        structurally, so callers can stop after a begin/endInsert|RemoveRows."""
        idx = self._row_index.get(symbol)
        currently_shown = (idx is not None and idx < len(self._data)
                           and self._data[idx] is row)
        if self._passes_filters(row) == currently_shown:
            return False
        if currently_shown:
            old_idx = self._data.index(row)
            self.beginRemoveRows(QModelIndex(), old_idx, old_idx)
            self._data.pop(old_idx)
            self._rebuild_index()
            self.endRemoveRows()
        elif row.get("tag") == "alert":
            self.beginInsertRows(QModelIndex(), 0, 0)
            self._data.insert(0, row)
            self._rebuild_index()
            self.endInsertRows()
        else:
            n = len(self._data)
            self.beginInsertRows(QModelIndex(), n, n)
            self._data.append(row)
            self._row_index[row["symbol"]] = n
            self.endInsertRows()
        return True

    def update_live_price(self, symbol: str, price: float, volume: float):
        # Update via _all so rows hidden by the current filter stay fresh too
        row = self._all_index.get(symbol)
        if row is None:
            return
        prev_tag = row.get("tag")
        row["cmp"]          = price
        row["latest_volume"]= volume
        row["turnover"]     = price * volume
        row["diff_pct"]     = ((price - row["high_5y"]) / row["high_5y"]) * 100 if row["high_5y"] > 0 else 0.0
        prox  = check_proximity(price, row["high_5y"])
        vol_c = check_volume(volume, price)
        new_tag = "alert" if prox["tag"] == "new_high" else "near"
        row.update({
            "proximity_label": prox["label"],
            "proximity_tag":   prox["tag"],
            "distance_pct":    prox["distance_pct"],
            "volume_passed":   vol_c["passed"],
            "volume_label":    vol_c["label"],
            "volume_ratio":    vol_c.get("traded_value", 0),
            "tag":             new_tag,
        })

        # Visibility may have changed: a rising intraday volume can push the
        # row across the (editable) threshold, a tag change can move it in/out
        # of a tag-filtered view, or the volume-spike filter may now include it.
        # If membership flipped, insert/remove once and stop.
        if self._sync_visibility(symbol, row):
            return
        idx = self._row_index.get(symbol)
        currently_shown = (idx is not None and idx < len(self._data)
                           and self._data[idx] is row)
        if not currently_shown:
            return   # still hidden — nothing to repaint

        # If it transitioned to alert, move it to the top (index 0)
        if new_tag == "alert" and prev_tag != "alert":
            if row in self._data:
                old_idx = self._data.index(row)
                if old_idx > 0:
                    self.beginMoveRows(QModelIndex(), old_idx, old_idx,
                                       QModelIndex(), 0)
                    self._data.pop(old_idx)
                    self._data.insert(0, row)
                    self._rebuild_index()
                    self.endMoveRows()
            if row in self._all:
                self._all.remove(row)
                self._all.insert(0, row)
        else:
            # Repaint only if the row is visible in the current filter
            i = self._row_index.get(symbol)
            if i is not None and i < len(self._data) and self._data[i] is row:
                # Split dataChanged into two ranges that SKIP the Qty column,
                # so that any open editor on that cell is NOT killed mid-typing.
                if QTY_COL > 0:
                    tl = self.index(i, 0)
                    br = self.index(i, QTY_COL - 1)
                    self.dataChanged.emit(tl, br)
                if QTY_COL < len(COLUMNS) - 1:
                    tl2 = self.index(i, QTY_COL + 1)
                    br2 = self.index(i, len(COLUMNS) - 1)
                    self.dataChanged.emit(tl2, br2)

    def set_volume_spike_value(self, symbol: str, spike_pct: float, prev_vol: float):
        """Store the spike value on the row WITHOUT emitting dataChanged.

        Used on the per-tick path: update_live_price() emits one full-row
        repaint that already covers the Vol Spike column, so emitting a second
        dataChanged here would double the UI work on every tick. Call this
        BEFORE update_live_price() so the value is in place when it repaints.
        """
        row = self._all_index.get(symbol)
        if row is not None:
            row["vol_spike_pct"] = spike_pct
            row["prev_day_vol_at_t"] = prev_vol

    def update_volume_spike(self, symbol: str, spike_pct: float, prev_vol: float):
        """Update volume spike percentage from yesterday for symbol."""
        row = self._all_index.get(symbol)
        if row is None:
            return
        row["vol_spike_pct"] = spike_pct
        row["prev_day_vol_at_t"] = prev_vol
        # A new spike value can change filter membership when the volume-spike
        # filter is active (e.g. a pending row now clears the threshold).
        if self._sync_visibility(symbol, row):
            return
        idx = self._row_index.get(symbol)
        if idx is not None and idx < len(self._data) and self._data[idx] is row:
            m_idx = self.index(idx, VOL_SPIKE_COL)
            self.dataChanged.emit(m_idx, m_idx, [Qt.DisplayRole, Qt.ForegroundRole, Qt.ToolTipRole])

    def reapply_lookback(self, recomputed_map: dict[str, dict]):
        """Update period high, proximity, and diff_pct for all rows in the model."""
        from .engine import check_proximity
        for row in self._all:
            sym = row["symbol"]
            if sym in recomputed_map:
                info = recomputed_map[sym]
                new_high = info["high_5y"]
                row["high_5y"] = new_high
                row["high_date"] = info.get("high_date", "")
                price = row["cmp"]
                prox = check_proximity(price, new_high)
                row["proximity_tag"] = prox["tag"]
                row["proximity_label"] = prox["label"]
                row["proximity_threshold"] = prox.get("threshold_passed")
                row["distance_pct"] = prox.get("distance_pct", 0)
                row["diff_pct"] = ((price - new_high) / new_high) * 100 if new_high > 0 else 0.0
                row["tag"] = "alert" if prox["tag"] == "new_high" else "near" if prox["passed"] else "below"
        self.refresh_filter()


# =============================================================================
# STRATEGY COLUMN DELEGATE — inline QComboBox dropdown
# =============================================================================
STRATEGY_COL = OPEN_COLUMNS.index("S.L Type")

class StrategyDelegate(QStyledItemDelegate):
    """Inline QComboBox for the Strategy column. On pick, calls on_pick(proxy_index, strategy_int)."""
    _ITEMS = [("Trailing 5Y High", 0), ("Fixed Price", 1), ("Fixed % Below Buy", 2)]

    def __init__(self, on_pick, parent=None):
        super().__init__(parent)
        self._on_pick = on_pick

    def createEditor(self, parent, option, index):
        cb = QComboBox(parent)
        for label, val in self._ITEMS:
            cb.addItem(label, val)
        cb.activated.connect(lambda _i, idx=QPersistentModelIndex(index), c=cb: self._handle_pick(idx, c))
        return cb

    def _handle_pick(self, persistent_idx, cb):
        if persistent_idx.isValid():
            idx = QModelIndex(persistent_idx)
            self.commitData.emit(cb)
            self.closeEditor.emit(cb)
            self._on_pick(idx, cb.currentData())

    def setEditorData(self, editor, index):
        row = index.data(Qt.UserRole)
        cur = (row or {}).get("sl_strategy", 0)
        pos = editor.findData(cur)
        editor.setCurrentIndex(pos if pos >= 0 else 0)
        editor.showPopup()

    def setModelData(self, editor, model, index):
        pass  # Mutation is handled by the on_pick callback


# =============================================================================
# BUY PRICE COLUMN DELEGATE — inline QLineEdit for effortless editing
# =============================================================================
BUY_COL = OPEN_COLUMNS.index("Buy (₹)")

class BuyPriceDelegate(QStyledItemDelegate):
    """
    Delegate for editing Buy Price in open positions table.
    Uses a standard QLineEdit so users can select all, delete, clear, and freely
    type any price without spinbox bounds, arrow buttons, or reverting issues.
    """
    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        editor.setStyleSheet("""
            QLineEdit {
                background: #FFFFFF;
                color: #0F172A;
                border: 1.5px solid #2563EB;
                border-radius: 4px;
                padding: 2px 6px;
                font-size: 11pt;
                font-weight: 600;
            }
        """)
        return editor

    def setEditorData(self, editor, index):
        val = index.model().data(index, Qt.EditRole)
        if val is not None:
            try:
                editor.setText(f"{float(val):.2f}")
            except (ValueError, TypeError):
                editor.setText(str(val).strip())
        editor.selectAll()

    def setModelData(self, editor, model, index):
        text = editor.text().strip().replace("₹", "").replace(",", "")
        try:
            val = float(text)
            if val > 0:
                model.setData(index, val, Qt.EditRole)
        except (ValueError, TypeError):
            pass

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect)


# =============================================================================
# REMARKS COLUMN DELEGATE — inline QLineEdit for text or numerical remarks
# =============================================================================
class RemarksDelegate(QStyledItemDelegate):
    """
    Delegate for editing Remarks in closed positions table.
    Uses an inline QLineEdit supporting arbitrary text or numerical values,
    with auto-selection on focus and crisp amber focus border.
    """
    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        editor.setStyleSheet("""
            QLineEdit {
                background: #FFFFFF;
                color: #0F172A;
                border: 1.5px solid #D97706;
                border-radius: 4px;
                padding: 2px 6px;
                font-size: 11pt;
                font-weight: 500;
            }
        """)
        return editor

    def setEditorData(self, editor, index):
        val = index.model().data(index, Qt.EditRole)
        editor.setText(str(val) if val is not None else "")
        editor.selectAll()

    def setModelData(self, editor, model, index):
        model.setData(index, editor.text().strip(), Qt.EditRole)

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect)



# =============================================================================
# DELEGATE — Live Market row height
# =============================================================================
class StockDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index): return QSize(option.rect.width(), 50)


# =============================================================================
# TOAST NOTIFICATIONS — non-blocking pop-ups, top-right corner
# =============================================================================
class Toast(QFrame):
    """
    Slide-in notification card. Auto-dismisses after `duration` ms.
    Stacks below other active toasts. Click to dismiss immediately.
    """
    _active: list["Toast"] = []

    MARGIN  = 24
    TOP     = 72
    WIDTH   = 340
    SPACING = 10

    def __init__(self, parent, title: str, body: str, accent: str,
                 duration: int = 6000):
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setStyleSheet(
            f"QFrame {{ background: {C['surface']}; border: 1px solid {accent};"
            f" border-left: 4px solid {accent}; border-radius: 8px; }}"
            f"QLabel {{ background: transparent; border: none; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(2)

        t = QLabel(title)
        t.setStyleSheet(f"color: {accent}; font-size: 9.5pt; font-weight: bold;")
        lay.addWidget(t)

        b = QLabel(body)
        b.setWordWrap(True)
        b.setStyleSheet(f"color: {C['text']}; font-size: 8.5pt;")
        lay.addWidget(b)

        self.setFixedWidth(self.WIDTH)
        self.adjustSize()
        self.setCursor(QCursor(Qt.PointingHandCursor))

        Toast._active.append(self)
        self._reposition_all()
        self.show()
        self.raise_()
        QTimer.singleShot(duration, self._dismiss)

    def mousePressEvent(self, _):
        self._dismiss()

    def _dismiss(self):
        if self in Toast._active:
            Toast._active.remove(self)
        self.hide()
        self.deleteLater()
        self._reposition_all()

    @classmethod
    def _reposition_all(cls):
        y = cls.TOP
        for t in list(cls._active):   # copy to avoid mutation during iteration
            p = t.parentWidget()
            if p is None:
                continue
            t.move(p.width() - cls.WIDTH - cls.MARGIN, y)
            y += t.height() + cls.SPACING

    @classmethod
    def notify(cls, parent, title: str, body: str, accent: str,
               duration: int = 6000):
        # Cap the stack at 5 — drop the oldest
        dropped = 0
        while len(cls._active) >= 5:
            cls._active[0]._dismiss()
            dropped += 1
        
        if dropped > 0:
            title = f"{title} (and {dropped} more missed)"
        return cls(parent, title, body, accent, duration)


# =============================================================================
# IN-MEMORY SCREENING — shared by snapshot scan and WebSocket initial snapshot
# =============================================================================
def screen_from_cache(symbol: str, company: str, exchange: str,
                      cached: dict, cmp: float, volume: float) -> dict | None:
    """
    Screen one stock purely from a preloaded cache row.
    NO SQLite queries and NO historical-API fallback (which ran at
    3 req/s and caused minute-long scans on stale cache).
    """
    if cmp <= 0 or volume <= 0:
        return None
    if is_liquidcase(symbol, company):
        return None
    high_5y = cached["high_5y"]
    proximity = check_proximity(cmp, high_5y)
    if not proximity["passed"]:
        return None
    vol_check = check_volume(volume, cmp)
    tag       = "alert" if proximity["tag"] == "new_high" else "near"
    diff_pct  = ((cmp - high_5y) / high_5y) * 100
    return {
        "exchange":            exchange,
        "symbol":              symbol,
        "company":             company,
        "cmp":                 cmp,
        "high_5y":             high_5y,
        "high_date":           cached.get("high_date", ""),
        "diff_pct":            diff_pct,
        "turnover":            cmp * volume,
        "tag":                 tag,
        "proximity_tag":       proximity["tag"],
        "proximity_label":     proximity["label"],
        "proximity_threshold": proximity["threshold_passed"],
        "distance_pct":        proximity["distance_pct"],
        "volume_passed":       vol_check["passed"],
        "volume_ratio":        vol_check.get("traded_value", 0),
        "volume_label":        vol_check["label"],
        "latest_volume":       volume,
        "vol_avg_10d":         cached.get("vol_avg_10d", 0),
        "std_20d_pct":         cached.get("std_20d_pct", 0.0) or 0.0,
        "std_20d_pts":         cached.get("std_20d_pts", 0.0) or 0.0,
    }


# =============================================================================
# LIVE SCAN WORKER — uses cache + Kite LTP
# =============================================================================
class LiveScanWorker(QThread):
    """
    Runs a live scan using today's SQLite cache for 5Y highs and Kite LTP
    for current prices. Falls back to yfinance snapshot if no Kite session.
    No historical API calls — all done from cache.
    """
    row_ready = Signal(dict)
    progress  = Signal(int, int, str)
    finished  = Signal(int, int, int)
    error     = Signal(str)

    def __init__(self, exchange: str, kite_session=None):
        super().__init__()
        self.exchange     = exchange
        self.kite_session = kite_session
        self._running     = True

    def stop(self): self._running = False

    def run(self):
        stocks = get_all_stocks_from_db(self.exchange)
        if not stocks:
            stocks = NSE_STOCKS if self.exchange == "NSE" else BSE_STOCKS
        total     = len(stocks)
        cache_map = get_all_cached_for_exchange(self.exchange)

        if not cache_map:
            self.error.emit(
                "Cache is empty — please build the historical cache first "
                "(click '📊 Build Cache')."
            )
            return

        if self.kite_session is None:
            self.error.emit(
                "Kite not connected — please connect with your access token first."
            )
            return

        provider = KiteProvider(self.kite_session)

        alerts = 0
        nears  = 0
        passed = 0
        done   = 0

        company_map = {s: c for s, c in stocks}

        # --- Kite path: batch quote (price + volume) chunked at 500 ---
        sym_list  = [s for s, _ in stocks]
        quote_map = provider.fetch_quotes(self.exchange, sym_list)

        for symbol, quote in quote_map.items():
            if not self._running: break
            done += 1
            if done % 25 == 0 or done == total:
                self.progress.emit(done, total, symbol)

            cached = cache_map.get(symbol)
            if not cached: continue

            result = screen_from_cache(
                symbol, company_map.get(symbol, symbol),
                self.exchange, cached,
                quote["last_price"], quote["volume"],
            )
            if result:
                if result["tag"] == "alert": alerts += 1
                else: nears += 1
                passed += 1
                self.row_ready.emit(result)

        # Emit progress for remaining symbols not in quote response
        while done < total:
            done += 1
            if done % 25 == 0 or done == total:
                self.progress.emit(done, total, "")

        self.finished.emit(passed, alerts, nears)


# =============================================================================
# KITE LOGIN DIALOG
# =============================================================================
class KiteLoginDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Zerodha Kite Login")
        self.setFixedSize(540, 320)
        self.setStyleSheet(f"QDialog {{ background: {C['surface']}; border: 1px solid {C['border']}; border-radius: 12px; }} QLabel {{ background: transparent; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)

        title = QLabel("🔐  Zerodha Kite Connect Login")
        title.setStyleSheet(f"color: {C['text']}; font-size: 13pt; font-weight: bold;")
        lay.addWidget(title)

        info = QLabel(
            "1. Click the button below to open Zerodha login in your browser.\n"
            "2. After logging in, copy the request_token from the redirect URL.\n"
            "   URL looks like: http://127.0.0.1:8080/?request_token=XXXXX&..."
        )
        info.setWordWrap(True)
        info.setStyleSheet(f"color: {C['muted']}; font-size: 8.5pt;")
        lay.addWidget(info)

        open_btn = QPushButton("🌐  Open Zerodha Login Page")
        open_btn.setStyleSheet(f"QPushButton {{ background: {C['blue']}; color: {C['bg']}; border: none; border-radius: 8px; font-weight: bold; font-size: 9pt; padding: 10px; }} QPushButton:hover {{ background: #79B8FF; }}")
        open_btn.setCursor(QCursor(Qt.PointingHandCursor))
        open_btn.clicked.connect(self._open_login)
        lay.addWidget(open_btn)

        lbl = QLabel("Request Token:")
        lbl.setStyleSheet(f"color: {C['text']}; font-size: 9pt; font-weight: bold;")
        lay.addWidget(lbl)

        self._token_input = QLineEdit()
        self._token_input.setPlaceholderText("Paste request_token here…")
        self._token_input.setStyleSheet(f"QLineEdit {{ background: {C['card']}; border: 1px solid {C['border']}; border-radius: 8px; padding: 10px; font-size: 9.5pt; color: {C['text']}; }}")
        lay.addWidget(self._token_input)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.setStyleSheet(f"QPushButton {{ background: {C['accent']}; color: {C['bg']}; border: none; border-radius: 6px; font-weight: bold; font-size: 9pt; padding: 8px 20px; }} QPushButton:hover {{ background: {C['accent2']}; }}")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _open_login(self):
        import webbrowser
        webbrowser.open(f"https://kite.zerodha.com/connect/login?v=3&api_key={KITE_API_KEY}")

    def get_request_token(self) -> str:
        t = self._token_input.text().strip()
        if "request_token=" in t:
            t = t.split("request_token=")[1].split("&")[0]
        return t


# =============================================================================
# DB INFO DIALOG
# =============================================================================
class DbInfoDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Database Info")
        self.setFixedSize(500, 440)
        self.setStyleSheet(f"QDialog {{ background: {C['surface']}; border: 1px solid {C['border']}; border-radius: 12px; }} QLabel {{ background: transparent; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(10)

        title = QLabel("🗄️  Database Status")
        title.setStyleSheet(f"color: {C['text']}; font-size: 13pt; font-weight: bold;")
        lay.addWidget(title)

        stats  = get_db_stats()
        nse_cov = get_cache_coverage("NSE")
        bse_cov = get_cache_coverage("BSE")
        history = get_build_history(5)

        def row_lbl(k, v, color=None):
            w = QWidget(); w.setStyleSheet("background: transparent;")
            h = QHBoxLayout(w); h.setContentsMargins(0,0,0,0)
            kl = QLabel(k); kl.setStyleSheet(f"color: {C['muted']}; font-size: 8.5pt;")
            vl = QLabel(str(v))
            vl.setStyleSheet(f"color: {color or C['text']}; font-size: 8.5pt; font-weight: bold;")
            h.addWidget(kl); h.addStretch(); h.addWidget(vl)
            return w

        lay.addWidget(row_lbl("DB file size",       f"{stats['db_size_mb']} MB"))
        lay.addWidget(row_lbl("Total cache rows",   stats["cache_rows"]))
        lay.addWidget(row_lbl("Instrument tokens",  stats["instruments"]))
        lay.addWidget(row_lbl("Schema version",     stats["schema_version"]))

        sep = QFrame(); sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet(f"color: {C['border']}; background: {C['border']}; max-height: 1px;")
        lay.addWidget(sep)

        nse_stocks = get_all_stocks_from_db("NSE") or NSE_STOCKS
        bse_stocks = get_all_stocks_from_db("BSE") or BSE_STOCKS

        lay.addWidget(row_lbl("NSE today cached",
            f"{nse_cov['today_cached']:,} / {len(nse_stocks):,}",
            C["green"] if nse_cov["today_cached"] > 1000 else C["yellow"]))
        lay.addWidget(row_lbl("NSE last build date", nse_cov["last_build_date"]))
        lay.addWidget(row_lbl("BSE today cached",
            f"{bse_cov['today_cached']:,} / {len(bse_stocks):,}",
            C["green"] if bse_cov["today_cached"] >= len(bse_stocks) * 0.8 else C["yellow"]))

        sep2 = QFrame(); sep2.setFrameShape(QFrame.HLine)
        sep2.setStyleSheet(f"color: {C['border']}; background: {C['border']}; max-height: 1px;")
        lay.addWidget(sep2)

        hist_lbl = QLabel("Recent builds:")
        hist_lbl.setStyleSheet(f"color: {C['muted']}; font-size: 7pt; font-weight: bold; letter-spacing: 1px;")
        lay.addWidget(hist_lbl)

        for h in history[:4]:
            t = (f"{h['run_date']}  {h['exchange']}  "
                 f"{h['succeeded']} ok / {h['failed']} failed  "
                 f"({h['duration_sec']:.0f}s)")
            ll = QLabel(t)
            ll.setStyleSheet(f"color: {C['muted']}; font-size: 7.5pt;")
            lay.addWidget(ll)

        lay.addStretch()
        close_btn = QPushButton("Close")
        close_btn.setStyleSheet(f"QPushButton {{ background: {C['card']}; color: {C['text']}; border: 1px solid {C['border']}; border-radius: 6px; font-size: 8.5pt; padding: 8px 20px; }} QPushButton:hover {{ background: {C['border']}; }}")
        close_btn.clicked.connect(self.accept)
        lay.addWidget(close_btn)


# =============================================================================
# HELPER WIDGETS
# =============================================================================
def h_line():
    f = QFrame()
    f.setObjectName("hline")
    f.setFrameShape(QFrame.HLine)
    f.setFixedHeight(1)
    f.setStyleSheet(
        f"QFrame#hline {{ color: {C['side_brd']}; background: {C['side_brd']};"
        f" border: none; max-height: 1px; }}"
    )
    return f

def card_widget(parent=None):
    """Sidebar card. Styles are SCOPED to the card itself — child widgets
    must not inherit the background/border (that caused the boxy look)."""
    w = QFrame(parent)
    w.setObjectName("sideCard")
    w.setStyleSheet(
        f"QFrame#sideCard {{ background: {C['side_card']};"
        f" border: 1px solid {C['side_brd']}; border-radius: 12px; }}"
        f"QFrame#sideCard QLabel {{ background: transparent; border: none; }}"
        f"QFrame#sideCard QCheckBox {{ background: transparent; border: none; }}"
        f"QFrame#sideCard QRadioButton {{ background: transparent; border: none; }}"
    )
    return w

def section_label(text):
    l = QLabel(text)
    l.setStyleSheet(
        f"color: #64748B; font-size: 7.5pt; font-weight: bold;"
        f" letter-spacing: 1.5px; background: transparent; border: none;"
    )
    return l

class GlowButton(QPushButton):
    def __init__(self, text, accent=None, parent=None):
        super().__init__(text, parent)
        a = accent or C["accent"]
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setFixedHeight(44)
        self.setStyleSheet(f"""
            QPushButton {{ background: {a}; color: #FFFFFF; border: none; border-radius: 10px; font-size: 9.5pt; font-weight: bold; padding: 0 18px; }}
            QPushButton:hover {{ background: {C['accent2']}; }}
            QPushButton:pressed {{ background: #C2410C; }}
            QPushButton:disabled {{ background: {C['border']}; color: {C['muted']}; }}
        """)

class GhostButton(QPushButton):
    def __init__(self, text, parent=None):
        super().__init__(text, parent)
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setFixedHeight(38)
        self.setStyleSheet(f"""
            QPushButton {{ background: {C['card']}; color: {C['text']}; border: 1px solid {C['border']}; border-radius: 8px; font-size: 9pt; padding: 0 16px; font-weight: 500; }}
            QPushButton:hover {{ background: {C['border']}; color: {C['text']}; }}
            QPushButton:disabled {{ background: {C['surface']}; color: {C['muted']}; border-color: {C['border']}; }}
        """)

class FilterChip(QPushButton):
    def __init__(self, text, value, parent=None):
        super().__init__(text, parent)
        self.value = value
        self.setCheckable(True)
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setFixedHeight(32)
        self._refresh_style()
        self.toggled.connect(lambda _: self._refresh_style())

    def _refresh_style(self):
        if self.isChecked():
            self.setStyleSheet(f"QPushButton {{ background: {C['accent']}; color: #FFFFFF; border: none; border-radius: 16px; font-size: 8pt; font-weight: bold; padding: 0 14px; }}")
        else:
            self.setStyleSheet(f"QPushButton {{ background: {C['card']}; color: {C['muted']}; border: 1px solid {C['border']}; border-radius: 16px; font-size: 8pt; padding: 0 14px; }} QPushButton:hover {{ background: {C['border']}; color: {C['text']}; }}")

class StatCard(QWidget):
    def __init__(self, label, value="—", color=None):
        super().__init__()
        self.setObjectName("statCard")
        self.setStyleSheet(
            f"QWidget#statCard {{ background: {C['card']}; border: 1px solid {C['border']}; border-radius: 8px; }}"
            f"QWidget#statCard QLabel {{ background: transparent; border: none; }}"
        )
        lay = QVBoxLayout(self); lay.setContentsMargins(12,10,12,10); lay.setSpacing(3)
        self._lbl = QLabel(label); self._lbl.setStyleSheet(f"color: {C['muted']}; font-size: 7.5pt; font-weight: bold; background: transparent;")
        self._val = QLabel(value); self._val.setStyleSheet(f"color: {color or C['text']}; font-size: 13pt; font-weight: bold; background: transparent;")
        lay.addWidget(self._lbl); lay.addWidget(self._val)

    def set_value(self, v): self._val.setText(v)
    def set_color(self, c): self._val.setStyleSheet(f"color: {c}; font-size: 13pt; font-weight: bold; background: transparent;")


class VerticalOnlyScrollArea(QScrollArea):
    """
    Vertical-only scroll area that completely prevents horizontal panning/sliding,
    and provides smooth, responsive vertical scrolling on both Windows and macOS.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.horizontalScrollBar().setEnabled(False)
        self.horizontalScrollBar().setValue(0)
        self.verticalScrollBar().setSingleStep(20)
        self.viewport().setAttribute(Qt.WA_OpaquePaintEvent, True)

    def scrollContentsBy(self, dx, dy):
        # Strictly enforce zero horizontal offset so the panel can never slide sideways
        super().scrollContentsBy(0, dy)

    def wheelEvent(self, event):
        delta_y = event.angleDelta().y()
        if delta_y != 0:
            super().wheelEvent(event)
        else:
            event.ignore()


# =============================================================================
# SIDEBAR
# =============================================================================
class Sidebar(QWidget):
    cache_build_requested    = Signal(str, bool)  # exchange, force
    ws_connect_requested     = Signal(str)         # exchange
    ws_disconnect_requested  = Signal()
    stop_requested           = Signal()
    access_token_connect     = Signal(str)         # access_token
    db_info_requested        = Signal()
    volume_threshold_changed = Signal(float)        # minimum traded value (₹)
    lookback_period_changed  = Signal(int)          # lookback window in calendar days
    vol_spike_filter_changed = Signal(bool, float)  # enabled, min spike %
    above_high_filter_changed = Signal(bool)        # enabled

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(280)
        self.setStyleSheet(f"background: {C['side']}; border-right: 1px solid {C['border']};")
        self._build()

    def _build(self):
        # Wrap in vertical-only scroll area so nothing gets cut off on small screens
        scroll = VerticalOnlyScrollArea(self)
        scroll.setStyleSheet(f"QScrollArea {{ background: {C['side']}; border: none; }}")

        inner = QWidget()
        inner.setStyleSheet(f"background: {C['side']};")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        # ── 1. COMBINED: KITE CONNECT & EXCHANGE ────────────────────────
        conn_card = card_widget()
        kc_lay = QVBoxLayout(conn_card)
        kc_lay.setContentsMargins(14, 12, 14, 12)
        kc_lay.setSpacing(7)

        # Header
        kc_lay.addWidget(section_label("KITE CONNECT & EXCHANGE"))
        kc_lay.addWidget(h_line())

        # Exchange row (NSE & BSE side-by-side)
        ex_row = QWidget(); ex_row.setStyleSheet("background: transparent;")
        er_lay = QHBoxLayout(ex_row); er_lay.setContentsMargins(0, 2, 0, 2); er_lay.setSpacing(14)
        ex_lbl = QLabel("Exchange:")
        ex_lbl.setStyleSheet(f"color: {C['muted']}; font-size: 8pt; font-weight: 600; background: transparent;")
        er_lay.addWidget(ex_lbl)

        def _rb_style(color):
            return (
                f"QRadioButton {{ color: {C['text']}; font-weight: 600; font-size: 8.5pt; "
                f"spacing: 6px; background: transparent; }}"
                f"QRadioButton::indicator {{ width: 14px; height: 14px; border-radius: 7px; "
                f"border: 2px solid {color}; background: #FFFFFF; }}"
                f"QRadioButton::indicator:checked {{ background: {color}; border-color: {color}; }}"
            )

        self._exch_group = QButtonGroup(self)
        self._exch_group.setExclusive(True)

        self._nse_cb = QRadioButton("NSE")
        self._bse_cb = QRadioButton("BSE")
        self._nse_cb.setChecked(True)
        self._nse_cb.setCursor(Qt.PointingHandCursor)
        self._bse_cb.setCursor(Qt.PointingHandCursor)
        self._nse_cb.setStyleSheet(_rb_style(C["blue"]))
        self._bse_cb.setStyleSheet(_rb_style(C["purple"]))

        for rb in (self._nse_cb, self._bse_cb):
            self._exch_group.addButton(rb)
            rb.toggled.connect(self._refresh_cache_status_slot)
            rb.toggled.connect(self._on_exchange_radio_changed)
            er_lay.addWidget(rb)

        er_lay.addStretch()
        kc_lay.addWidget(ex_row)

        # Kite Status
        self._kite_status = QLabel("● Not connected")
        self._kite_status.setStyleSheet(f"color: {C['muted']}; font-size: 8pt; background: transparent;")
        self._kite_status.setWordWrap(True)
        kc_lay.addWidget(self._kite_status)

        # Access Token & Connect
        self._access_token_input = QLineEdit()
        self._access_token_input.setPlaceholderText("Paste access_token here…")
        self._access_token_input.setEchoMode(QLineEdit.Password)
        self._access_token_input.setStyleSheet(
            f"QLineEdit {{ background: #FFFFFF; border: 1px solid {C['border']}; "
            f"border-radius: 6px; padding: 6px 8px; font-size: 8.5pt; color: {C['text']}; }}"
            f"QLineEdit:focus {{ border: 1.5px solid {C['accent']}; }}"
        )
        self._access_token_input.returnPressed.connect(self._on_access_token_connect)
        kc_lay.addWidget(self._access_token_input)

        self._kite_connect_btn = GlowButton("🔗  Connect", accent=C["blue"])
        self._kite_connect_btn.setFixedHeight(34)
        self._kite_connect_btn.clicked.connect(self._on_access_token_connect)
        kc_lay.addWidget(self._kite_connect_btn)

        lay.addWidget(conn_card)

        # ── 2. COMBINED: HISTORICAL CACHE & LIVE SCAN ───────────────────
        action_card = card_widget()
        ac_lay = QVBoxLayout(action_card)
        ac_lay.setContentsMargins(14, 12, 14, 12)
        ac_lay.setSpacing(7)

        # Top Header (Cache)
        cache_hdr = QWidget(); cache_hdr.setStyleSheet("background: transparent;")
        ch_lay = QHBoxLayout(cache_hdr); ch_lay.setContentsMargins(0, 0, 0, 0)
        ch_lay.addWidget(section_label("HISTORICAL CACHE"))
        ch_lay.addStretch()
        self._db_info_btn = QPushButton("🗄")
        self._db_info_btn.setFixedSize(22, 22)
        self._db_info_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {C['muted']}; border: none; font-size: 9.5pt; }} "
            f"QPushButton:hover {{ color: {C['text']}; }}"
        )
        self._db_info_btn.setToolTip("Database info")
        self._db_info_btn.clicked.connect(self.db_info_requested)
        ch_lay.addWidget(self._db_info_btn)
        ac_lay.addWidget(cache_hdr)
        ac_lay.addWidget(h_line())

        # Cache Status
        self._cache_status_lbl = QLabel("Checking cache…")
        self._cache_status_lbl.setStyleSheet(f"color: {C['muted']}; font-size: 7.5pt; background: transparent;")
        self._cache_status_lbl.setWordWrap(True)
        ac_lay.addWidget(self._cache_status_lbl)

        # Cache Progress (hidden until building)
        self._cache_prog_lbl = QLabel("")
        self._cache_prog_lbl.setStyleSheet(f"color: {C['muted']}; font-size: 6.5pt; background: transparent;")
        self._cache_prog_bar = QProgressBar()
        self._cache_prog_bar.setValue(0)
        self._cache_prog_bar.setTextVisible(False)
        self._cache_prog_bar.setFixedHeight(5)
        ac_lay.addWidget(self._cache_prog_lbl)
        ac_lay.addWidget(self._cache_prog_bar)
        self._cache_prog_lbl.hide()
        self._cache_prog_bar.hide()

        # Build Cache Button
        self._build_btn = GlowButton("📊  Build Cache", accent=C["blue"])
        self._build_btn.setFixedHeight(36)
        self._build_btn.setToolTip("Fetch 5-year historical data for all stocks via yfinance.\nSkips stocks already cached today.")
        self._build_btn.clicked.connect(self._on_build_cache)
        ac_lay.addWidget(self._build_btn)

        # Refresh & Stop sub-row
        sub_row = QWidget(); sub_row.setStyleSheet("background: transparent;")
        sr_lay = QHBoxLayout(sub_row); sr_lay.setContentsMargins(0, 0, 0, 0); sr_lay.setSpacing(8)

        self._refresh_btn = GhostButton("🔄  Refresh")
        self._refresh_btn.setFixedHeight(32)
        self._refresh_btn.setToolTip("Force-rebuild today's cache (re-fetches all stocks even if already cached)")
        self._refresh_btn.clicked.connect(self._on_refresh_cache)
        sr_lay.addWidget(self._refresh_btn, stretch=1)

        self._stop_cache_btn = GhostButton("⏹  Stop")
        self._stop_cache_btn.setFixedHeight(32)
        self._stop_cache_btn.setEnabled(False)
        self._stop_cache_btn.setToolTip("Stop cache build or live scan")
        self._stop_cache_btn.clicked.connect(self.stop_requested)
        sr_lay.addWidget(self._stop_cache_btn, stretch=1)

        ac_lay.addWidget(sub_row)

        # Section Divider between Cache and Live Feed
        ac_lay.addSpacing(4)
        ac_lay.addWidget(h_line())
        ac_lay.addWidget(section_label("LIVE FEED  —  REAL-TIME"))

        # Live Feed Status & Ticks
        self._ws_status_lbl = QLabel("● Disconnected")
        self._ws_status_lbl.setStyleSheet(f"color: {C['muted']}; font-size: 7.5pt; background: transparent;")
        self._ws_status_lbl.setWordWrap(True)

        self._tick_lbl = QLabel("Ticks today: —")
        self._tick_lbl.setStyleSheet(f"color: {C['muted']}; font-size: 6.5pt; background: transparent;")

        stat_row = QWidget(); stat_row.setStyleSheet("background: transparent;")
        stat_lay = QHBoxLayout(stat_row); stat_lay.setContentsMargins(0, 0, 0, 0)
        stat_lay.addWidget(self._ws_status_lbl, stretch=1)
        stat_lay.addWidget(self._tick_lbl)
        ac_lay.addWidget(stat_row)

        # Sound alert checkbox
        cb_style = (
            f"QCheckBox {{ color: {C['text']}; font-size: 8pt; spacing: 8px; background: transparent; }} "
            f"QCheckBox::indicator {{ width: 14px; height: 14px; border-radius: 4px; border: 1.5px solid {C['border']}; background: #FFFFFF; }} "
            f"QCheckBox::indicator:hover {{ border-color: {C['accent']}; }} "
            f"QCheckBox::indicator:checked {{ background: {C['green']}; border-color: {C['green']}; }}"
        )
        self._beep_cb = QCheckBox("🔊  Sound Alert")
        self._beep_cb.setChecked(True)
        self._beep_cb.setCursor(Qt.PointingHandCursor)
        self._beep_cb.setStyleSheet(cb_style)
        ac_lay.addWidget(self._beep_cb)

        # Start Scan Button
        self._ws_connect_btn = GlowButton("📡  Start Scan", accent=C["green"])
        self._ws_connect_btn.setFixedHeight(38)
        self._ws_connect_btn.setToolTip("Connect Kite WebSocket for real-time price ticks")
        self._ws_connect_btn.clicked.connect(self._on_ws_connect)
        ac_lay.addWidget(self._ws_connect_btn)

        lay.addWidget(action_card)

        # ── Live filter — minimum volume (traded value) ───────────────────
        filt_card = card_widget()
        ft_lay = QVBoxLayout(filt_card); ft_lay.setContentsMargins(16,14,16,14); ft_lay.setSpacing(6)
        ft_lay.addWidget(section_label("LIVE FILTER"))
        ft_lay.addWidget(h_line())

        vol_lbl = QLabel("Min volume today (traded value):")
        vol_lbl.setStyleSheet(f"color: {C['muted']}; font-size: 6.5pt; background: transparent;")
        vol_lbl.setWordWrap(True)
        ft_lay.addWidget(vol_lbl)

        vol_row = QWidget(); vol_row.setStyleSheet("background: transparent;")
        vr_lay = QHBoxLayout(vol_row); vr_lay.setContentsMargins(0,0,0,0); vr_lay.setSpacing(8)
        prefix = QLabel("₹")
        prefix.setStyleSheet(f"color: {C['text']}; font-size: 9pt; background: transparent;")
        vr_lay.addWidget(prefix)
        self._vol_spin = QSpinBox()
        self._vol_spin.setRange(0, 1_000_000)
        self._vol_spin.setSingleStep(5)
        self._vol_spin.setStyleSheet(f"background: #FFFFFF; color: {C['text']}; border: 1px solid {C['border']}; border-radius: 4px; padding: 2px 4px;")
        
        self._vol_unit = QComboBox()
        self._vol_unit.addItems(["Lakh", "Crore"])
        self._vol_unit.setStyleSheet(f"background: #FFFFFF; color: {C['text']}; border: 1px solid {C['border']}; border-radius: 4px; padding: 2px 6px;")
        
        val = get_min_traded_value()
        if val >= 1e7 and val % 1e7 == 0:
            self._vol_unit.setCurrentText("Crore")
            self._vol_spin.setValue(int(val // 1e7))
        else:
            self._vol_unit.setCurrentText("Lakh")
            self._vol_spin.setValue(int(val // 1e5))
            
        self._vol_spin.setToolTip(
            "Stocks whose traded value today (volume × price) is below this "
            "are hidden from the live market list. Set 0 to show all.")
        
        self._vol_spin.valueChanged.connect(self._on_volume_threshold_changed)
        self._vol_unit.currentIndexChanged.connect(self._on_volume_unit_changed)
        
        vr_lay.addWidget(self._vol_spin, stretch=1)
        vr_lay.addWidget(self._vol_unit)
        ft_lay.addWidget(vol_row)

        # ── Dynamic Lookback Period Filter ──────────────────────────────────
        ft_lay.addWidget(h_line())
        lb_lbl = QLabel("Lookback period (calendar days):")
        lb_lbl.setStyleSheet(f"color: {C['muted']}; font-size: 6.5pt; background: transparent;")
        lb_lbl.setWordWrap(True)
        ft_lay.addWidget(lb_lbl)

        lb_row = QWidget(); lb_row.setStyleSheet("background: transparent;")
        lbr_lay = QHBoxLayout(lb_row); lbr_lay.setContentsMargins(0,0,0,0); lbr_lay.setSpacing(8)
        
        self._lookback_spin = QSpinBox()
        self._lookback_spin.setRange(1, 3650)
        self._lookback_spin.setSingleStep(30)
        self._lookback_spin.setValue(get_lookback_days())
        self._lookback_spin.setStyleSheet(
            f"background: #FFFFFF; color: {C['text']}; border: 1px solid {C['border']}; "
            f"border-radius: 4px; padding: 2px 4px;"
        )
        self._lookback_spin.setToolTip(
            "Custom lookback window in calendar days to find the highest price (e.g. 30, 200, 365, 1825).\n"
            "Period highs are recalculated instantly from cached history on change."
        )
        self._lookback_spin.valueChanged.connect(self._on_lookback_days_changed)
        lbr_lay.addWidget(self._lookback_spin, stretch=1)
        ft_lay.addWidget(lb_row)

        # ── Volume-spike filter (opt-in) ────────────────────────────────────
        ft_lay.addWidget(h_line())
        self._vspike_check = QCheckBox("Only show volume spikes ≥")
        self._vspike_check.setChecked(get_vol_spike_filter_enabled())
        self._vspike_check.setCursor(Qt.PointingHandCursor)
        self._vspike_check.setStyleSheet(
            f"QCheckBox {{ color: {C['text']}; font-size: 8pt; font-weight: 600; "
            f"background: transparent; spacing: 7px; }}"
            f"QCheckBox::indicator {{ width: 15px; height: 15px; border-radius: 4px; "
            f"border: 1.5px solid {C['border']}; background: {C['card']}; }}"
            f"QCheckBox::indicator:hover {{ border: 1.5px solid {C['accent']}; }}"
            f"QCheckBox::indicator:checked {{ background: {C['accent']}; "
            f"border: 1.5px solid {C['accent']}; }}")
        self._vspike_check.setToolTip(
            "When ticked, the live market list shows only stocks whose intraday "
            "volume spike vs the same time yesterday clears the threshold.\n"
            "Requires a Kite login; rows still fetching their spike are hidden.")
        ft_lay.addWidget(self._vspike_check)

        vspike_row = QWidget(); vspike_row.setStyleSheet("background: transparent;")
        vsr_lay = QHBoxLayout(vspike_row); vsr_lay.setContentsMargins(0,0,0,0); vsr_lay.setSpacing(8)
        self._vspike_spin = QDoubleSpinBox()
        self._vspike_spin.setRange(-100.0, 100000.0)
        self._vspike_spin.setDecimals(1)
        self._vspike_spin.setSingleStep(5.0)
        self._vspike_spin.setValue(get_min_vol_spike_pct())
        self._vspike_spin.setSuffix(" %")
        self._vspike_spin.setEnabled(self._vspike_check.isChecked())
        self._vspike_spin.setStyleSheet(
            f"background: #FFFFFF; color: {C['text']}; border: 1px solid {C['border']}; "
            f"border-radius: 4px; padding: 2px 4px;")
        vsr_lay.addWidget(self._vspike_spin, stretch=1)
        ft_lay.addWidget(vspike_row)

        self._vspike_check.toggled.connect(self._on_vol_spike_filter_changed)
        self._vspike_spin.valueChanged.connect(self._on_vol_spike_filter_changed)

        # ── Above-high price filter (opt-in) ────────────────────────────────
        ft_lay.addWidget(h_line())
        self._above_high_check = QCheckBox("Only show stocks above high price")
        self._above_high_check.setChecked(get_above_high_filter_enabled())
        self._above_high_check.setCursor(Qt.PointingHandCursor)
        self._above_high_check.setStyleSheet(
            f"QCheckBox {{ color: {C['text']}; font-size: 8pt; font-weight: 600; "
            f"background: transparent; spacing: 7px; }}"
            f"QCheckBox::indicator {{ width: 15px; height: 15px; border-radius: 4px; "
            f"border: 1.5px solid {C['border']}; background: {C['card']}; }}"
            f"QCheckBox::indicator:hover {{ border: 1.5px solid {C['accent']}; }}"
            f"QCheckBox::indicator:checked {{ background: {C['accent']}; "
            f"border: 1.5px solid {C['accent']}; }}")
        self._above_high_check.setToolTip(
            "When ticked, the live market list shows only stocks trading at or above "
            "their period high (CMP ≥ P. High).\n"
            "Stocks that are near but still below the high are hidden.")
        self._above_high_check.toggled.connect(self._on_above_high_filter_changed)
        ft_lay.addWidget(self._above_high_check)

        lay.addWidget(filt_card)

        # ── Summary ───────────────────────────────────────────────────────
        sm = card_widget()
        sm_lay = QVBoxLayout(sm); sm_lay.setContentsMargins(16,14,16,14); sm_lay.setSpacing(8)
        sm_lay.addWidget(section_label("SCAN SUMMARY"))
        sm_lay.addWidget(h_line())
        grid = QWidget(); grid.setStyleSheet("background: transparent;")
        g_lay = QHBoxLayout(grid); g_lay.setContentsMargins(0,0,0,0); g_lay.setSpacing(8)
        self._s_total = StatCard("Passed", "—")
        self._s_alert = StatCard("Alerts", "—", C["red"])
        self._s_near  = StatCard("Near",   "—", C["yellow"])
        for sc in (self._s_total, self._s_alert, self._s_near): g_lay.addWidget(sc)
        sm_lay.addWidget(grid)
        last_row = QWidget(); last_row.setStyleSheet("background: transparent;")
        lr = QHBoxLayout(last_row); lr.setContentsMargins(0,0,0,0)
        lr.addWidget(QLabel("Last scan")); lr.addStretch()
        self._last_lbl = QLabel("—")
        self._last_lbl.setStyleSheet(f"color: {C['muted']}; font-size: 7pt; background: transparent;")
        lr.addWidget(self._last_lbl)
        sm_lay.addWidget(last_row)
        lay.addWidget(sm)

        # ── Scan progress (inline, no card) ──────────────────────────────
        prog_inner = QWidget(); prog_inner.setStyleSheet("background: transparent;")
        pi_lay = QVBoxLayout(prog_inner); pi_lay.setContentsMargins(4,0,4,0); pi_lay.setSpacing(4)
        self._prog_lbl = QLabel("")
        self._prog_lbl.setStyleSheet(f"color: {C['muted']}; font-size: 8pt; background: transparent;")
        self._prog_bar = QProgressBar(); self._prog_bar.setValue(0); self._prog_bar.setTextVisible(False); self._prog_bar.setFixedHeight(4)
        pi_lay.addWidget(self._prog_lbl)
        pi_lay.addWidget(self._prog_bar)
        self._prog_lbl.hide()
        self._prog_bar.hide()
        lay.addWidget(prog_inner)
        lay.addStretch()

        scroll.setWidget(inner)
        outer = QVBoxLayout(self); outer.setContentsMargins(0,0,0,0)
        outer.addWidget(scroll)

        self._lookback_debounce = QTimer(self)
        self._lookback_debounce.setSingleShot(True)
        self._lookback_debounce.setInterval(300)
        self._lookback_debounce.timeout.connect(self._emit_lookback_changed)

        # Update cache status display
        self._refresh_cache_status()

    # ── event handlers ────────────────────────────────────────────────────
    def _on_build_cache(self):
        self.cache_build_requested.emit(self._exchange(), False)

    def _on_refresh_cache(self):
        self.cache_build_requested.emit(self._exchange(), True)

    def _on_ws_connect(self):
        self.ws_connect_requested.emit(self._exchange())

    def _on_access_token_connect(self):
        token = self._access_token_input.text().strip()
        if token:
            self.access_token_connect.emit(token)

    def _on_volume_unit_changed(self, index: int):
        self._on_volume_threshold_changed(self._vol_spin.value())

    def _on_volume_threshold_changed(self, val: int):
        """Spin box is in lakhs or crores → emit the threshold in rupees."""
        mult = 1e5 if self._vol_unit.currentText() == "Lakh" else 1e7
        self.volume_threshold_changed.emit(float(val) * mult)

    def _on_vol_spike_filter_changed(self, *_):
        """Enable/disable and set the volume-spike filter threshold."""
        enabled = self._vspike_check.isChecked()
        self._vspike_spin.setEnabled(enabled)
        self.vol_spike_filter_changed.emit(enabled, float(self._vspike_spin.value()))

    def _on_above_high_filter_changed(self, checked: bool):
        """Enable/disable the above-high price filter."""
        self.above_high_filter_changed.emit(checked)

    def _on_lookback_days_changed(self, val: int):
        """Debounce rapid spinbox adjustments to avoid UI freeze."""
        self._lookback_debounce.start()

    def _emit_lookback_changed(self):
        """Emit lookback window in calendar days."""
        self.lookback_period_changed.emit(int(self._lookback_spin.value()))

    def _refresh_cache_status_slot(self):
        """Slot for checkbox toggled signal — just refreshes cache status."""
        self._refresh_cache_status()

    def _on_exchange_radio_changed(self, checked: bool):
        """Auto-disconnect WebSocket when exchange changes."""
        if checked:
            self.ws_disconnect_requested.emit()

    def _exchange(self) -> str:
        if self._bse_cb.isChecked():  return "BSE"
        return "NSE"



    # ── public API ────────────────────────────────────────────────────────
    def set_kite_status(self, connected: bool):
        if connected:
            self._kite_status.setText("● Connected — live prices enabled")
            self._kite_status.setStyleSheet(f"color: {C['green']}; font-size: 8pt; background: transparent;")
            self._kite_connect_btn.setEnabled(False)
            self._access_token_input.setEnabled(False)
        else:
            self._kite_status.setText("● Not connected")
            self._kite_status.setStyleSheet(f"color: {C['muted']}; font-size: 8pt; background: transparent;")
            self._kite_connect_btn.setEnabled(True)
            self._access_token_input.setEnabled(True)

    def set_cache_building(self, building: bool):
        self._build_btn.setEnabled(not building)
        self._refresh_btn.setEnabled(not building)
        self._stop_cache_btn.setEnabled(building)
        self._ws_connect_btn.setEnabled(not building)
        if building:
            self._cache_prog_bar.show()
            self._cache_prog_lbl.show()
        else:
            self._cache_prog_bar.hide()
            self._cache_prog_lbl.hide()
            self._refresh_cache_status()

    def set_scanning(self, scanning: bool):
        self._build_btn.setEnabled(not scanning)
        self._refresh_btn.setEnabled(not scanning)
        self._ws_connect_btn.setEnabled(not scanning)

    def set_ws_live(self, live: bool):
        self._ws_connect_btn.setEnabled(not live)
        self._build_btn.setEnabled(not live)
        self._refresh_btn.setEnabled(not live)
        self._stop_cache_btn.setEnabled(live)

    def set_ws_status(self, text: str, color: str):
        self._ws_status_lbl.setText(text)
        self._ws_status_lbl.setStyleSheet(
            f"color: {color}; font-size: 8pt; background: transparent;"
        )

    def set_tick_count(self, n: int):
        self._tick_lbl.setText(f"Rows live: {n}")

    def set_cache_progress(self, done: int, total: int, symbol: str, skipped: int):
        self._cache_prog_bar.setMaximum(total)
        self._cache_prog_bar.setValue(done)
        self._cache_prog_lbl.setText(
            f"{'Refreshing' if done < total else 'Done'}  {done}/{total}"
            + (f"  ({skipped} skipped)" if skipped else "")
        )

    def set_scan_progress(self, done: int, total: int, symbol: str):
        self._prog_bar.setMaximum(total)
        self._prog_bar.setValue(done)
        if done < total:
            self._prog_lbl.setText(f"Scanning {symbol}  ({done}/{total})")
            self._prog_lbl.show()
            self._prog_bar.show()
        else:
            self._prog_lbl.hide()
            self._prog_bar.hide()

    def set_summary(self, total, alerts, nears):
        self._s_total.set_value(str(total))
        self._s_alert.set_value(str(alerts))
        self._s_near.set_value(str(nears))
        self._last_lbl.setText(datetime.now().strftime("%H:%M:%S"))

    def beep_enabled(self):    return self._beep_cb.isChecked()

    def _refresh_cache_status(self):
        exch  = self._exchange()
        exchs = ["NSE", "BSE"] if exch == "BOTH" else [exch]
        parts = []
        all_ok = True
        for e in exchs:
            cov   = get_cache_coverage(e)
            stocks = get_all_stocks_from_db(e) or (NSE_STOCKS if e == "NSE" else BSE_STOCKS)
            total  = len(stocks)
            n     = cov["today_cached"]
            if n == 0:
                parts.append(f"{e}: No cache — click 📊 Build")
                all_ok = False
            elif n < total * 0.5:
                parts.append(f"{e}: {n:,}/{total:,} stocks (partial)")
                all_ok = False
            else:
                parts.append(f"✅ {e}: {n:,}/{total:,} ({n/total*100:.0f}%)")
        color = C["green"] if all_ok else C["yellow"]
        self._cache_status_lbl.setText("\n".join(parts))
        self._cache_status_lbl.setStyleSheet(f"color: {color}; font-size: 9pt; background: transparent;")



class ClosePositionDialog(QDialog):
    def __init__(self, qty, symbol, buy_price, current_price, parent=None):
        super().__init__(parent)
        self.qty = qty
        self.buy_price = buy_price
        
        self.setWindowTitle("Close Position")
        self.setFixedSize(340, 190)
        self.setStyleSheet(f"background: {C['surface']}; color: {C['text']};")
        
        layout = QVBoxLayout(self)
        
        lbl = QLabel(f"Close {qty:,} × {symbol}")
        lbl.setStyleSheet("font-size: 12.5pt; font-weight: bold;")
        layout.addWidget(lbl)
        
        form = QHBoxLayout()
        form.addWidget(QLabel("Exit Price (₹):"))
        self.price_sp = QDoubleSpinBox()
        self.price_sp.setDecimals(2)
        self.price_sp.setMinimum(0.01)
        self.price_sp.setMaximum(9999999.0)
        self.price_sp.setValue(current_price)
        self.price_sp.setStyleSheet(f"background: {C['bg']}; color: {C['text']}; border: 1px solid {C['border']}; padding: 5px; font-size: 11.5pt;")
        form.addWidget(self.price_sp)
        layout.addLayout(form)
        
        self.pnl_lbl = QLabel()
        self.pnl_lbl.setStyleSheet("font-size: 11.5pt; font-weight: bold;")
        layout.addWidget(self.pnl_lbl)
        
        self.price_sp.valueChanged.connect(self._update_pnl)
        self._update_pnl()
        
        bbox = QDialogButtonBox(QDialogButtonBox.Yes | QDialogButtonBox.No)
        bbox.button(QDialogButtonBox.Yes).setText("Close Position")
        bbox.accepted.connect(self.accept)
        bbox.rejected.connect(self.reject)
        layout.addWidget(bbox)
        
    def _update_pnl(self):
        exit_price = self.price_sp.value()
        pnl = (exit_price - self.buy_price) * self.qty
        color = C["green"] if pnl >= 0 else C["red"]
        self.pnl_lbl.setText(f"Booked P&L: {pnl:+,.0f}")
        self.pnl_lbl.setStyleSheet(f"color: {color}; font-size: 11.5pt; font-weight: bold;")
        
    def exit_price(self):
        return self.price_sp.value()

# =============================================================================
# MAIN WINDOW
# =============================================================================
class MainWindow(QMainWindow):
    # Queued cross-thread delivery of position price refreshes
    _pos_price_ready = Signal(str, float)

    def __init__(self, embedded: bool = False):
        """embedded=True when hosted as a tab in the Finance Suite window: the
        theme (stylesheet + palette) is then scoped to this window instead of
        the whole QApplication, so it cannot restyle the other screener."""
        super().__init__()
        self._embedded = embedded
        self.setWindowTitle("5YearHigh — NSE/BSE 5-Year High Alert System")
        self.resize(1440, 880)
        self.setMinimumSize(1100, 700)

        self._cache_worker: CacheBuilderWorker | None  = None
        self._scan_worker:  LiveScanWorker | None      = None
        self._ticker:       KiteTickerWorker | None    = None
        self._tick_lock        = threading.Lock()
        self._tick_count       = 0
        self._last_exchange    = "NSE"
        self._notif_scroll_pos = 0.0
        self._notif_scroll_dir = 1
        self._notif_scroll_timer = QTimer(self)
        self._notif_scroll_timer.setInterval(40)
        self._notif_scroll_timer.timeout.connect(self._tick_notif_scroll)
        self._kite_session  = None
        self._vol_spike_tracker = PrevDayVolumeTracker(parent=self)
        self._vol_spike_tracker.spike_calculated.connect(self._on_vol_spike_calculated)

        # Coalesce summary/notif-bar rebuilds — rebuilding per row stalls the
        # UI when hundreds of rows arrive during the initial snapshot.
        self._summary_timer = QTimer(self)
        self._summary_timer.setSingleShot(True)
        self._summary_timer.setInterval(300)
        self._summary_timer.timeout.connect(self._update_summary_from_model)

        if not self._embedded:
            QApplication.instance().setStyleSheet(QSS)
        self.setStyleSheet(QSS)
        self._build_ui()
        self._setup_dark_palette()

        # Wire cross-screen flows (models exist after _build_ui)
        self._model.buy_requested.connect(self._on_buy_requested)
        self._pos_price_ready.connect(self._pos_model.update_price)

        # Check existing Kite token and restore session
        if load_access_token() and is_configured():
            self._try_restore_kite_session()

    def _setup_dark_palette(self):
        pal = QPalette()
        pal.setColor(QPalette.Window,          QColor(C["bg"]))
        pal.setColor(QPalette.WindowText,      QColor(C["text"]))
        pal.setColor(QPalette.Base,            QColor(C["card"]))
        pal.setColor(QPalette.AlternateBase,   QColor(C["surface"]))
        pal.setColor(QPalette.Text,            QColor(C["text"]))
        pal.setColor(QPalette.Button,          QColor(C["card"]))
        pal.setColor(QPalette.ButtonText,      QColor(C["text"]))
        pal.setColor(QPalette.ToolTipBase,     QColor("#FFFFFF"))
        pal.setColor(QPalette.ToolTipText,     QColor("#0F172A"))
        pal.setColor(QPalette.Highlight,       QColor("#EFF6FF"))
        pal.setColor(QPalette.HighlightedText, QColor("#1E3A8A"))
        if self._embedded:
            self.setPalette(pal)          # children inherit; other tabs unaffected
        else:
            QApplication.instance().setPalette(pal)

    def _build_ui(self):
        central = QWidget(); central.setObjectName("root")
        self.setCentralWidget(central)
        root_lay = QVBoxLayout(central)
        root_lay.setContentsMargins(0,0,0,0); root_lay.setSpacing(0)
        root_lay.addWidget(self._make_topbar())

        body = QWidget(); body.setStyleSheet(f"background: {C['bg']};")
        body_lay = QHBoxLayout(body)
        # Sidebar flush against the left edge → clean two-tone split
        body_lay.setContentsMargins(0, 0, 0, 0); body_lay.setSpacing(16)

        self._sidebar = Sidebar()
        self._sidebar.cache_build_requested.connect(self._start_cache_build)
        self._sidebar.ws_connect_requested.connect(self._start_websocket)
        self._sidebar.ws_disconnect_requested.connect(self._stop_websocket)
        self._sidebar.stop_requested.connect(self._stop_all)
        self._sidebar.access_token_connect.connect(self._connect_with_access_token)
        self._sidebar.db_info_requested.connect(self._show_db_info)
        self._sidebar.volume_threshold_changed.connect(self._on_volume_threshold_changed)
        self._sidebar.lookback_period_changed.connect(self._on_lookback_period_changed)
        self._sidebar.vol_spike_filter_changed.connect(self._on_vol_spike_filter_changed)
        self._sidebar.above_high_filter_changed.connect(self._on_above_high_filter_changed)
        body_lay.addWidget(self._sidebar)

        # ── Screens in tabs ─────────────────────────────────────────
        self._tabs = QTabWidget()
        self._tabs.addTab(self._make_content_panel(),   "📡  Live Market")
        self._tabs.addTab(self._make_positions_panel(), "💼  Open Positions")
        self._tabs.addTab(self._make_targets_panel(),   "🎯  Target Tracker")
        self._tabs.addTab(self._make_closed_panel(),    "📁  Closed Positions")
        self._tabs.addTab(self._make_news_panel(),      "📰  News")
        self._tabs.addTab(self._make_notes_panel(),     "📝  Notes")
        self._tabs.currentChanged.connect(self._on_tab_changed)
        body_lay.addWidget(self._tabs, stretch=1)
        self._on_tab_changed(0)

        # Chart detail panel (hidden until a row is clicked)
        self._chart_panel = StockChartPanel()
        self._chart_panel.close_requested.connect(self._chart_panel.hide)
        self._chart_panel.hide()
        body_lay.addWidget(self._chart_panel)

        root_lay.addWidget(body, stretch=1)

        sb = QStatusBar()
        sb.setStyleSheet(f"QStatusBar {{ background: {C['surface']}; color: {C['muted']}; border-top: 1px solid {C['border']}; font-size: 7.5pt; padding: 0 12px; }}")
        self._sb_left  = QLabel("Ready")
        self._sb_left.setStyleSheet(f"color: {C['muted']}; background: transparent;")
        
        self._notif_bar = QWidget()
        self._notif_bar.setFixedHeight(26)
        self._notif_bar.setStyleSheet("background: transparent;")
        nb_lay = QHBoxLayout(self._notif_bar)
        nb_lay.setContentsMargins(20, 0, 20, 0)
        self._notif_clip = QWidget()
        nb_lay.addWidget(self._notif_clip, stretch=1)
        self._notif_label = QLabel("", self._notif_clip)
        self._notif_label.setStyleSheet(
            f"color: {C['red']}; font-size: 9pt; font-weight: bold;"
            f" letter-spacing: 1px; background: transparent;"
        )
        self._notif_label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self._notif_bar.hide()

        sb.addWidget(self._sb_left)
        sb.addWidget(self._notif_bar, stretch=1)
        self.setStatusBar(sb)

        # ── Bonus Tracker ────────────────────────────────────────────────────────
        self._bonus_worker = BonusTrackerWorker()
        self._bonus_worker.new_bonus_found.connect(self._on_bonus_found)
        self._bonus_worker.status_update.connect(lambda msg: logger.info("BonusTracker: " + msg))
        self._bonus_worker.start()

    def _make_topbar(self):
        bar = QWidget(); bar.setFixedHeight(58)
        bar.setStyleSheet(f"background: {C['surface']}; border-bottom: 1px solid {C['border']};")
        lay = QHBoxLayout(bar); lay.setContentsMargins(20,0,20,0); lay.setSpacing(0)

        lr = QWidget(); lr.setStyleSheet("background: transparent;")
        ll = QHBoxLayout(lr); ll.setContentsMargins(0,0,0,0); ll.setSpacing(0)
        
        self._hamburger_btn = QPushButton("☰")
        self._hamburger_btn.setFixedSize(36, 36)
        self._hamburger_btn.setStyleSheet(f"QPushButton {{ background: transparent; color: {C['text']}; font-size: 16pt; border: none; }} QPushButton:hover {{ background: #F1F5F9; border-radius: 6px; }}")
        self._hamburger_btn.setCursor(Qt.PointingHandCursor)
        self._hamburger_btn.clicked.connect(self._toggle_sidebar)
        ll.addWidget(self._hamburger_btn)
        ll.addSpacing(12)

        for text, style in [
            ("◈",  f"color: {C['accent']}; font-size: 20pt; background: transparent;"),
            ("  5Year", f"color: {C['text']}; font-size: 15pt; font-weight: 800; background: transparent;"),
            ("High", f"color: {C['accent']}; font-size: 15pt; font-weight: 800; background: transparent;"),
            ("   |   ", f"color: {C['border']}; background: transparent;"),
            ("5Y High + Volume Screener",
             f"color: {C['muted']}; font-size: 8.5pt; font-weight: 600; background: transparent;"),
        ]:
            l = QLabel(text); l.setStyleSheet(style); ll.addWidget(l)
        lay.addWidget(lr); lay.addStretch()

        self._status_badge = QLabel("● Ready")
        self._status_badge.setStyleSheet("color: #059669; background: #ECFDF5; border: 1px solid #A7F3D0; border-radius: 14px; font-size: 8pt; font-weight: bold; padding: 4px 16px;")
        lay.addWidget(self._status_badge)

        self._stop_alert_btn = GhostButton("🔇 Stop Alert")
        self._stop_alert_btn.setFixedWidth(125)
        self._stop_alert_btn.setStyleSheet("QPushButton { background: #FFE4E6; color: #E11D48; border: 1px solid #FDA4AF; border-radius: 8px; font-size: 9pt; padding: 0 16px; font-weight: bold; }")
        self._stop_alert_btn.clicked.connect(self._stop_alert)
        self._stop_alert_btn.hide()
        lay.addWidget(self._stop_alert_btn)
        return bar

    def _toggle_sidebar(self):
        self._sidebar.setVisible(not self._sidebar.isVisible())

    def _on_tab_changed(self, idx: int):
        accents = {
            0: "#2563EB",   # Live Market (Vibrant Electric Blue)
            1: "#059669",   # Open Positions (Vibrant Emerald Green)
            2: "#7C3AED",   # Target Tracker (Vibrant Royal Purple)
            3: "#D97706",   # Closed Positions (Sunburst Amber)
            4: "#EA580C",   # News (Sunset Coral)
            5: "#0D9488",   # Notes (Teal / Sage)
        }
        border_color = accents.get(idx, "#2563EB")
        tab_style = f"""
            QTabBar::tab {{
                background: #D8E1EC;
                color: #334155;
                border: 1px solid #BAC7D5;
                border-bottom: none;
                border-top-left-radius: 8px;
                border-top-right-radius: 8px;
                padding: 10px 24px;
                margin-right: 4px;
                font-size: 10.5pt;
                font-weight: 600;
            }}
            QTabBar::tab:selected {{
                background: #FFFFFF;
                color: #0F172A;
                border: 1px solid #BAC7D5;
                border-bottom: none;
                border-top: 3.5px solid {border_color};
                font-weight: bold;
            }}
            QTabBar::tab:hover {{
                color: #0F172A;
                background: #CAD5E2;
            }}
        """
        self._tabs.tabBar().setStyleSheet(tab_style)

    def _make_content_panel(self):
        panel = QWidget(); panel.setStyleSheet("QWidget#liveMarketPanel { background: #FAF8F5; border: 1px solid #CBD5E1; border-radius: 12px; }")
        panel.setObjectName("liveMarketPanel")
        lay = QVBoxLayout(panel); lay.setContentsMargins(12,10,16,12); lay.setSpacing(10)

        # ── Top Header Bar ──
        hdr = QWidget()
        hdr.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #BFDBFE, stop:1 #DBEAFE); border: 1.5px solid #93C5FD; border-radius: 8px;")
        hl = QHBoxLayout(hdr); hl.setContentsMargins(14, 8, 14, 8); hl.setSpacing(10)
        t = QLabel("📡  Live Market")
        t.setStyleSheet("color: #1E3A8A; font-size: 14pt; font-weight: 800; background: transparent; border: none;")
        hl.addWidget(t)

        badge = QLabel("REALTIME SCANNER")
        badge.setStyleSheet("background: #1D4ED8; color: #FFFFFF; border-radius: 10px; font-size: 7pt; font-weight: 800; padding: 3px 10px; letter-spacing: 0.8px;")
        hl.addWidget(badge)
        hl.addStretch()
        lay.addWidget(hdr)

        # Table with distinctive Light Slate theme
        self._model = StockTableModel()
        self._table = QTableView()
        self._table.setModel(self._model)
        self._table.setItemDelegate(StockDelegate())
        self._table.setSortingEnabled(True)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(False)
        self._table.verticalHeader().setVisible(False)
        self._table.horizontalHeader().setSortIndicatorShown(True)
        self._table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._table.setStyleSheet("""
            QTableView { background: #FAF8F5; border: 1px solid #CBD5E1; border-radius: 10px; gridline-color: #E7E3DC; selection-background-color: #EFF6FF; font-size: 11.5pt; font-weight: 500; color: #0F172A; }
            QToolTip { background-color: #FFFFFF; color: #0F172A; border: 1px solid #CBD5E1; border-radius: 6px; padding: 6px 10px; }
            QTableView::item { padding: 0 10px; border: none; }
            QTableView::item:selected { background: #EFF6FF; color: #1E3A8A; font-weight: 600; }
            QHeaderView::section { background: #E2E8F0; color: #0F172A; font-size: 9.5pt; font-weight: 800; padding: 8px 10px; border: none; border-bottom: 2.5px solid #2563EB; border-right: 1px solid #CBD5E1; text-transform: uppercase; letter-spacing: 0.8px; }
            QHeaderView::section:hover { background: #CBD5E1; color: #0F172A; }
            QHeaderView::section:first { border-top-left-radius: 10px; }
            QHeaderView::section:last { border-right: none; border-top-right-radius: 10px; }
        """)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table.horizontalHeader().setStretchLastSection(False)
        for i, w in enumerate([150, 110, 110, 180, 105, 120, 120, 105]):
            self._table.setColumnWidth(i, w)
        self._table.verticalHeader().setDefaultSectionSize(50)
        self._table.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.SelectedClicked
            | QAbstractItemView.EditKeyPressed
        )
        self._table.clicked.connect(self._on_table_click)
        lay.addWidget(self._table, stretch=1)

        self._empty = QLabel("◈   Build the cache first (📊 Build Cache), then press  ▶ SCAN NOW")
        self._empty.setAlignment(Qt.AlignCenter)
        self._empty.setStyleSheet("color: #64748B; font-size: 11pt; background: transparent;")
        lay.addWidget(self._empty)
        return panel

    def _update_completer(self):
        """Update the manual symbol entry completer with all symbols from the instrument map."""
        try:
            from .db import get_all_stocks_from_db
            nse_stocks = get_all_stocks_from_db("NSE")
            bse_stocks = get_all_stocks_from_db("BSE")
            all_syms = sorted(list(set(s[0] for s in nse_stocks) | set(s[0] for s in bse_stocks)))
            
            if not all_syms:
                from .stocks import NSE_STOCKS, BSE_STOCKS
                all_syms = sorted(list(set(s[0] for s in NSE_STOCKS) | set(s[0] for s in BSE_STOCKS)))
            
            self._completer = QCompleter(all_syms)
            self._completer.setCaseSensitivity(Qt.CaseInsensitive)
            self._completer.setFilterMode(Qt.MatchContains)
            self._man_sym.setCompleter(self._completer)
            logger.info(f"Manual symbol entry completer updated with {len(all_syms)} symbols")
        except Exception as e:
            logger.error(f"Failed to update symbol completer: {e}")

    # ── SCREEN 2: OPEN POSITIONS ──────────────────────────────────────────
    def _make_positions_panel(self):
        panel = QWidget(); panel.setStyleSheet("QWidget#positionsPanel { background: #FAF8F5; border: 1px solid #CBD5E1; border-radius: 12px; }")
        panel.setObjectName("positionsPanel")
        lay = QVBoxLayout(panel); lay.setContentsMargins(12,10,16,12); lay.setSpacing(10)

        # ── Top Header Bar ──
        hdr = QWidget()
        hdr.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #BBF7D0, stop:1 #DCFCE7); border: 1.5px solid #86EFAC; border-radius: 8px;")
        hl = QHBoxLayout(hdr); hl.setContentsMargins(14, 8, 14, 8); hl.setSpacing(10)
        t = QLabel("💼  Open Positions")
        t.setStyleSheet("color: #14532D; font-size: 14pt; font-weight: 800; background: transparent; border: none;")
        hl.addWidget(t)

        badge = QLabel("ACTIVE PORTFOLIO")
        badge.setStyleSheet("background: #047857; color: #FFFFFF; border-radius: 10px; font-size: 7pt; font-weight: 800; padding: 3px 10px; letter-spacing: 0.8px;")
        hl.addWidget(badge)

        self._pos_summary = QLabel("")  # Kept for backward compatibility
        hl.addStretch()

        # ── Filters & Controls ──
        self._del_pos_btn = QPushButton("🗑 Delete")
        self._del_pos_btn.setToolTip("Delete the selected open position")
        self._del_pos_btn.setStyleSheet("""
            QPushButton {
                background: #FEE2E2;
                color: #DC2626;
                border: 1px solid #FCA5A5;
                border-radius: 6px;
                padding: 4px 12px;
                font-size: 10pt;
                font-weight: 700;
            }
            QPushButton:hover {
                background: #FECACA;
                border-color: #EF4444;
                color: #B91C1C;
            }
            QPushButton:pressed {
                background: #FCA5A5;
                color: #7F1D1D;
            }
        """)
        self._del_pos_btn.clicked.connect(self._on_delete_selected_position)
        hl.addWidget(self._del_pos_btn)

        self._sl_filter_cb = QComboBox()
        self._sl_filter_cb.addItems(["All SL Buckets", "5% SL", "10% SL", "15% SL", "20% SL"])
        self._sl_filter_cb.setStyleSheet("background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 6px; padding: 4px 8px; color: #0F172A;")
        self._sl_filter_cb.currentTextChanged.connect(self._on_sl_filter_changed)
        hl.addWidget(self._sl_filter_cb)

        self._strategy_filter_combo = QComboBox()
        self._strategy_filter_combo.addItem("All Strategies", None)
        self._strategy_filter_combo.addItem("Trailing 5Y High", 0)
        self._strategy_filter_combo.addItem("Fixed Price", 1)
        self._strategy_filter_combo.addItem("Fixed % Below Buy", 2)
        self._strategy_filter_combo.setStyleSheet("background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 6px; padding: 4px 8px; color: #0F172A;")
        self._strategy_filter_combo.currentIndexChanged.connect(self._on_strategy_filter_changed)
        hl.addWidget(self._strategy_filter_combo)

        self._cost_tier_cb = QComboBox()
        self._cost_tier_cb.addItems(["0.10%", "0.20%"])
        self._cost_tier_cb.setToolTip("Cost Tier (Applied to all open positions)")
        self._cost_tier_cb.setStyleSheet("background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 6px; padding: 4px 8px; color: #0F172A;")
        self._cost_tier_cb.currentTextChanged.connect(self._on_cost_tier_changed)
        hl.addWidget(self._cost_tier_cb)

        self._mute_alerts_cb = QCheckBox("🔇")
        self._mute_alerts_cb.setToolTip("Mute SL Audio Alerts")
        self._mute_alerts_cb.setStyleSheet("color: #0F172A; font-size: 10pt; background: transparent; border: none;")
        hl.addWidget(self._mute_alerts_cb)

        refresh_btn = GhostButton("🔄")
        refresh_btn.setToolTip("Refresh Prices")
        refresh_btn.setStyleSheet("background: #FFFFFF; color: #059669; border: 1px solid #CBD5E1; border-radius: 6px; font-size: 9pt; padding: 0 14px;")
        refresh_btn.clicked.connect(self._refresh_position_prices)
        hl.addWidget(refresh_btn)
        
        lay.addWidget(hdr)

        # ── Manual Add Row ──
        man_w = QWidget()
        man_w.setStyleSheet("background: #E6F7ED; border-radius: 8px; border: 1.5px solid #A7F3D0;")
        man_l = QHBoxLayout(man_w)
        man_l.setContentsMargins(12, 6, 12, 6)
        man_l.setSpacing(10)

        self._man_exch = QComboBox()
        self._man_exch.addItems(["NSE", "BSE"])
        self._man_exch.setFixedWidth(70)
        self._man_exch.setStyleSheet("background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 4px; color: #0F172A;")

        self._man_sym = QLineEdit()
        self._man_sym.setPlaceholderText("Search Symbol...")
        self._man_sym.setStyleSheet("background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 4px; padding: 4px 8px; color: #0F172A;")
        
        # Build Completer from cache
        self._update_completer()

        self._man_price = QDoubleSpinBox()
        self._man_price.setRange(0.01, 999999)
        self._man_price.setDecimals(2)
        self._man_price.setPrefix("₹ ")
        self._man_price.setValue(0.01)
        self._man_price.setFixedWidth(110)
        self._man_price.setStyleSheet("background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 4px; padding: 4px 8px; color: #0F172A;")

        self._man_qty = QSpinBox()
        self._man_qty.setRange(1, 999999)
        self._man_qty.setPrefix("Qty: ")
        self._man_qty.setValue(1)
        self._man_qty.setFixedWidth(90)
        self._man_qty.setStyleSheet("background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 4px; padding: 4px 8px; color: #0F172A;")

        self._man_sl_pct = QDoubleSpinBox()
        self._man_sl_pct.setRange(0.5, 99.0)
        self._man_sl_pct.setDecimals(1)
        self._man_sl_pct.setPrefix("SL ")
        self._man_sl_pct.setSuffix("%")
        self._man_sl_pct.setValue(10.0)
        self._man_sl_pct.setFixedWidth(90)
        self._man_sl_pct.setStyleSheet("background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 4px; padding: 4px 8px; color: #0F172A;")

        add_btn = GhostButton("➕ Add")
        add_btn.setStyleSheet("background: #059669; color: white; border: none; padding: 6px 14px; border-radius: 6px; font-weight: bold; font-size: 9pt;")
        add_btn.clicked.connect(self._on_manual_add_position)

        man_l.addWidget(self._man_exch)
        man_l.addWidget(self._man_sym, stretch=1)
        man_l.addWidget(self._man_price)
        man_l.addWidget(self._man_qty)
        man_l.addWidget(self._man_sl_pct)
        man_l.addWidget(add_btn)
        lay.addWidget(man_w)

        self._pos_model = OpenPositionsModel(C)
        self._pos_model.sl_alert.connect(self._on_sl_alert)
        self._pos_model.sl_warning.connect(self._on_sl_warning)
        self._pos_model.target_alert.connect(self._on_target_alert)
        self._pos_model.dataChanged.connect(lambda *_: self._update_pos_summary())
        self._pos_model.rowsInserted.connect(lambda *_: self._update_pos_summary())
        self._pos_model.rowsRemoved.connect(lambda *_: self._update_pos_summary())

        # Sync cost tier combo with existing open positions
        tiers = [r.get("cost_tier") for r in self._pos_model._rows if r.get("cost_tier")]
        if tiers and tiers[0] in ("0.10%", "0.20%"):
            self._cost_tier_cb.blockSignals(True)
            self._cost_tier_cb.setCurrentText(tiers[0])
            self._cost_tier_cb.blockSignals(False)

        self._proxy_model = SLFilterProxyModel()
        self._proxy_model.setSourceModel(self._pos_model)

        self._pos_table = QTableView()
        self._pos_table.setModel(self._proxy_model)
        self._pos_table.setSortingEnabled(True)
        self._pos_table.horizontalHeader().setSortIndicatorShown(True)
        self._pos_table.sortByColumn(OPEN_COLUMNS.index("Date"), Qt.DescendingOrder)
        self._pos_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._pos_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._pos_table.setShowGrid(False)
        self._pos_table.verticalHeader().setVisible(False)
        self._pos_table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._pos_table.horizontalHeader().setStretchLastSection(False)
        self._pos_table.verticalHeader().setDefaultSectionSize(50)
        self._pos_table.setStyleSheet("""
            QTableView {
                background: #FAF8F5;
                border: 1px solid #CBD5E1;
                border-bottom: none;
                border-top-left-radius: 10px;
                border-top-right-radius: 10px;
                border-bottom-left-radius: 0px;
                border-bottom-right-radius: 0px;
                gridline-color: #E7E3DC;
                selection-background-color: #EFF6FF;
                font-size: 11.5pt;
                font-weight: 500;
                color: #0F172A;
            }
            QToolTip {
                background-color: #FFFFFF;
                color: #0F172A;
                border: 1px solid #CBD5E1;
                border-radius: 6px;
                padding: 6px 10px;
            }
            QTableView::item { padding: 0 10px; border: none; }
            QTableView::item:selected { background: #EFF6FF; color: #1E3A8A; font-weight: 600; }
            QHeaderView::section {
                background: #E2E8F0;
                color: #0F172A;
                font-size: 9.5pt;
                font-weight: 800;
                padding: 8px 10px;
                border: none;
                border-bottom: 2.5px solid #059669;
                border-right: 1px solid #CBD5E1;
                text-transform: uppercase;
                letter-spacing: 0.8px;
            }
            QHeaderView::section:hover { background: #CBD5E1; color: #0F172A; }
            QHeaderView::section:first { border-top-left-radius: 10px; }
            QHeaderView::section:last { border-right: none; border-top-right-radius: 10px; }
        """)
        for i, w in enumerate([105, 110, 90, 65, 95, 95, 105, 95, 95, 80, 110, 85, 105, 90, 100, 65]):
            self._pos_table.setColumnWidth(i, w)
        self._pos_table.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.SelectedClicked
            | QAbstractItemView.EditKeyPressed
        )
        self._pos_table.setItemDelegateForColumn(
            STRATEGY_COL, StrategyDelegate(
                lambda idx, strat: self._on_strategy_picked(idx, strat, self._proxy_model), self))
        self._pos_table.setItemDelegateForColumn(
            BUY_COL, BuyPriceDelegate(self))
        self._pos_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._pos_table.customContextMenuRequested.connect(
            lambda p: self._on_open_pos_context_menu(p, self._pos_table, self._proxy_model))
        self._pos_table.clicked.connect(
            lambda i: self._on_positions_click(i, self._pos_table, self._proxy_model))

        # ── Fixed Highlighted Summary Row at Table Bottom ──
        self._pos_footer = QFrame()
        self._pos_footer.setObjectName("posFooterRow")
        self._pos_footer.setFixedHeight(44)
        self._pos_footer.setStyleSheet("""
            QFrame#posFooterRow {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #DCFCE7, stop:1 #F0FDF4);
                border: 1.5px solid #86EFAC;
                border-top: 2.5px solid #059669;
                border-top-left-radius: 0px;
                border-top-right-radius: 0px;
                border-bottom-left-radius: 10px;
                border-bottom-right-radius: 10px;
            }
        """)
        f_lay = QHBoxLayout(self._pos_footer)
        f_lay.setContentsMargins(24, 0, 24, 0)
        f_lay.setSpacing(28)

        def _make_stat_item(cat_text: str):
            box = QWidget()
            box.setStyleSheet("background: transparent; border: none;")
            bl = QHBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.setSpacing(8)
            cat_lbl = QLabel(cat_text)
            cat_lbl.setStyleSheet("color: #64748B; font-size: 10pt; font-weight: 700; letter-spacing: 0.8px;")
            val_lbl = QLabel("—")
            val_lbl.setStyleSheet("color: #0F172A; font-size: 12pt; font-weight: bold;")
            bl.addWidget(cat_lbl)
            bl.addWidget(val_lbl)
            return box, val_lbl

        def _make_stat_divider():
            div = QFrame()
            div.setFrameShape(QFrame.VLine)
            div.setFrameShadow(QFrame.Plain)
            div.setStyleSheet("color: #BBF7D0; background-color: #BBF7D0; border: none; width: 1px; max-height: 22px;")
            return div

        box_inv, self._pos_stat_invested = _make_stat_item("TOTAL INVESTED:")
        box_mtm, self._pos_stat_mtm = _make_stat_item("TOTAL MTM:")
        box_gain, self._pos_stat_gain = _make_stat_item("GAIN:")

        f_lay.addWidget(box_inv)
        f_lay.addWidget(_make_stat_divider())
        f_lay.addWidget(box_mtm)
        f_lay.addWidget(_make_stat_divider())
        f_lay.addWidget(box_gain)
        f_lay.addStretch()

        pos_table_container = QWidget()
        pos_table_container.setStyleSheet("background: transparent; border: none;")
        pos_table_lay = QVBoxLayout(pos_table_container)
        pos_table_lay.setContentsMargins(0, 0, 0, 0)
        pos_table_lay.setSpacing(0)
        pos_table_lay.addWidget(self._pos_table, stretch=1)
        pos_table_lay.addWidget(self._pos_footer, stretch=0)

        lay.addWidget(pos_table_container, stretch=1)

        self._update_pos_summary()
        return panel

    def _make_targets_panel(self):
        panel = QWidget(); panel.setStyleSheet("QWidget#targetsPanel { background: #FAF8F5; border: 1px solid #CBD5E1; border-radius: 12px; }")
        panel.setObjectName("targetsPanel")
        lay = QVBoxLayout(panel); lay.setContentsMargins(12,10,16,12); lay.setSpacing(10)

        # ── Top Header Bar ──
        hdr = QWidget()
        hdr.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #DDD6FE, stop:1 #EDE9FE); border: 1.5px solid #C4B5FD; border-radius: 8px;")
        hl = QHBoxLayout(hdr); hl.setContentsMargins(14, 8, 14, 8); hl.setSpacing(10)
        t = QLabel("🎯  Target Tracker")
        t.setStyleSheet("color: #581C87; font-size: 14pt; font-weight: 800; background: transparent; border: none;")
        hl.addWidget(t)

        badge = QLabel("PROFIT MILESTONES")
        badge.setStyleSheet("background: #6D28D9; color: #FFFFFF; border-radius: 10px; font-size: 7pt; font-weight: 800; padding: 3px 10px; letter-spacing: 0.8px;")
        hl.addWidget(badge)
        
        hl.addStretch()
        lay.addWidget(hdr)

        self._tgt_model = TargetsProxyModel(self._pos_model, C)
        self._tgt_table = QTableView()
        self._tgt_table.setModel(self._tgt_model)
        self._tgt_table.setSortingEnabled(True)
        self._tgt_table.sortByColumn(TARGET_COLUMNS.index("To Target"), Qt.AscendingOrder) # Sort by distance
        self._tgt_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._tgt_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._tgt_table.setShowGrid(False)
        self._tgt_table.verticalHeader().setVisible(False)
        self._tgt_table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._tgt_table.horizontalHeader().setSectionResizeMode(TARGET_COLUMNS.index("Pot. Profit (₹)"), QHeaderView.Stretch)
        self._tgt_table.horizontalHeader().setSectionResizeMode(TARGET_CLOSE_COL, QHeaderView.Fixed)
        self._tgt_table.horizontalHeader().setSectionResizeMode(TARGET_DELETE_COL, QHeaderView.Fixed)
        self._tgt_table.verticalHeader().setDefaultSectionSize(50)
        self._tgt_table.setStyleSheet("""
            QTableView { background: #FAF8F5; border: 1px solid #CBD5E1; border-radius: 10px; gridline-color: #E7E3DC; selection-background-color: #EFF6FF; font-size: 11.5pt; font-weight: 500; color: #0F172A; }
            QToolTip { background-color: #FFFFFF; color: #0F172A; border: 1px solid #CBD5E1; border-radius: 6px; padding: 6px 10px; }
            QTableView::item { padding: 0 10px; border: none; }
            QTableView::item:selected { background: #EFF6FF; color: #1E3A8A; font-weight: 600; }
            QHeaderView::section { background: #E2E8F0; color: #0F172A; font-size: 9.5pt; font-weight: 800; padding: 8px 10px; border: none; border-bottom: 2.5px solid #7C3AED; border-right: 1px solid #CBD5E1; text-transform: uppercase; letter-spacing: 0.8px; }
            QHeaderView::section:hover { background: #CBD5E1; color: #0F172A; }
            QHeaderView::section:first { border-top-left-radius: 10px; }
            QHeaderView::section:last { border-right: none; border-top-right-radius: 10px; }
        """)
        for i, w in enumerate([140, 110, 80, 110, 110, 110, 140, 65, 65]):
            self._tgt_table.setColumnWidth(i, w)
        self._tgt_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        
        self._tgt_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._tgt_table.customContextMenuRequested.connect(self._on_targets_context_menu)
        self._tgt_table.clicked.connect(self._on_targets_click)
        lay.addWidget(self._tgt_table, stretch=1)
        
        return panel

    def _make_news_panel(self):
        panel = QWidget(); panel.setStyleSheet("QWidget#newsPanel { background: #FAF8F5; border: 1px solid #CBD5E1; border-radius: 12px; }")
        panel.setObjectName("newsPanel")
        lay = QVBoxLayout(panel); lay.setContentsMargins(12,10,16,12); lay.setSpacing(10)

        # ── Top Header Bar ──
        hdr = QWidget()
        hdr.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #FED7AA, stop:1 #FFEDD5); border: 1.5px solid #FDBA74; border-radius: 8px;")
        hl = QHBoxLayout(hdr); hl.setContentsMargins(14, 8, 14, 8); hl.setSpacing(10)
        t = QLabel("📰  Bonus Announcements")
        t.setStyleSheet("color: #7C2D12; font-size: 14pt; font-weight: 800; background: transparent; border: none;")
        hl.addWidget(t)

        badge = QLabel("CORPORATE ACTIONS")
        badge.setStyleSheet("background: #C2410C; color: #FFFFFF; border-radius: 10px; font-size: 7pt; font-weight: 800; padding: 3px 10px; letter-spacing: 0.8px;")
        hl.addWidget(badge)
        hl.addStretch()
        
        # Date Filter UI
        lbl_from = QLabel("From:")
        lbl_from.setStyleSheet("color: #0F172A; font-weight: bold; background: transparent; border: none;")
        hl.addWidget(lbl_from)
        self._bonus_start_date = QDateEdit()
        self._bonus_start_date.setCalendarPopup(True)
        self._bonus_start_date.setDisplayFormat("yyyy-MM-dd")
        self._bonus_start_date.setDate(QDate.currentDate().addMonths(-1))
        self._bonus_start_date.setMinimumWidth(120)
        self._bonus_start_date.setMinimumHeight(28)
        self._bonus_start_date.setStyleSheet("QDateEdit { background: #FFFFFF; color: #0F172A; padding: 4px; border: 1px solid #CBD5E1; border-radius: 4px; } QDateEdit::drop-down { border-left: 1px solid #CBD5E1; width: 24px; }")
        
        cal_style = f"""
            /* Navigation bar */
            QCalendarWidget QWidget#qt_calendar_navigationbar {{
                background-color: {C['surface']};
                padding: 2px;
            }}
            /* Prev/Next month buttons and month/year buttons */
            QToolButton {{
                color: {C['text']};
                background-color: transparent;
                border: none;
                font-weight: bold;
                padding: 4px 8px;
                min-width: 24px;
            }}
            QToolButton:hover {{
                background-color: {C['border']};
                border-radius: 4px;
            }}
            QToolButton::menu-indicator {{ image: none; }}
            /* Month/Year spin-box and menu */
            QCalendarWidget QMenu {{
                background-color: {C['surface']};
                color: {C['text']};
                border: 1px solid {C['border']};
            }}
            QCalendarWidget QSpinBox {{
                background-color: {C['surface']};
                color: {C['text']};
                border: 1px solid {C['border']};
                border-radius: 3px;
                padding: 1px 4px;
            }}
            QCalendarWidget QSpinBox::up-button, QCalendarWidget QSpinBox::down-button {{
                subcontrol-origin: border;
                width: 16px;
            }}
            /* The actual calendar grid view */
            QCalendarWidget QAbstractItemView {{
                background-color: {C['bg']};
                color: {C['text']};
                selection-background-color: {C['green']};
                selection-color: #ffffff;
                outline: none;
                gridline-color: {C['border']};
            }}
            QCalendarWidget QAbstractItemView:enabled {{
                background-color: {C['bg']};
                color: {C['text']};
                selection-background-color: {C['green']};
                selection-color: #ffffff;
            }}
            QCalendarWidget QAbstractItemView:disabled {{
                color: {C['border']};
            }}
            /* Day-of-week header row (Mon Tue Wed …) */
            QCalendarWidget QWidget {{ alternate-background-color: {C['surface']}; }}
        """
        cal1 = QCalendarWidget()
        cal1.setMinimumSize(320, 260)
        cal1.setStyleSheet(cal_style)
        cal1.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        cal1.setHorizontalHeaderFormat(QCalendarWidget.ShortDayNames)
        cal1.setGridVisible(False)
        self._bonus_start_date.setCalendarWidget(cal1)
        hl.addWidget(self._bonus_start_date)
        
        lbl_to = QLabel("To:")
        lbl_to.setStyleSheet("color: #0F172A; font-weight: bold; background: transparent; border: none;")
        hl.addWidget(lbl_to)
        self._bonus_end_date = QDateEdit()
        self._bonus_end_date.setCalendarPopup(True)
        self._bonus_end_date.setDisplayFormat("yyyy-MM-dd")
        self._bonus_end_date.setDate(QDate.currentDate())
        self._bonus_end_date.setMinimumWidth(125)
        self._bonus_end_date.setMinimumHeight(28)
        self._bonus_end_date.setStyleSheet("QDateEdit { background: #FFFFFF; color: #0F172A; padding: 4px; border: 1px solid #CBD5E1; border-radius: 4px; } QDateEdit::drop-down { border-left: 1px solid #CBD5E1; width: 24px; }")
        
        cal2 = QCalendarWidget()
        cal2.setMinimumSize(320, 260)
        cal2.setStyleSheet(cal_style)
        cal2.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        cal2.setHorizontalHeaderFormat(QCalendarWidget.ShortDayNames)
        cal2.setGridVisible(False)
        self._bonus_end_date.setCalendarWidget(cal2)
        hl.addWidget(self._bonus_end_date)
        
        self._btn_apply_bonus_filter = QPushButton("Fetch / Apply")
        self._btn_apply_bonus_filter.setCursor(QCursor(Qt.PointingHandCursor))
        self._btn_apply_bonus_filter.setStyleSheet("QPushButton { background: #EA580C; color: #FFFFFF; padding: 5px 14px; border: none; border-radius: 4px; font-weight: bold; } QPushButton:hover { background: #C2410C; }")
        hl.addWidget(self._btn_apply_bonus_filter)
        
        lay.addWidget(hdr)

        self._bonus_model = BonusNewsTableModel()
        # Preload historical
        self._bonus_model.set_data(get_all_bonus_announcements())
        
        self._bonus_proxy = BonusDateFilterProxy()
        self._bonus_proxy.setSourceModel(self._bonus_model)
        
        def update_bonus_filter():
            self._bonus_proxy.set_date_range(self._bonus_start_date.date(), self._bonus_end_date.date())
            
        self._btn_apply_bonus_filter.clicked.connect(update_bonus_filter)
        update_bonus_filter()
        
        self._bonus_table = QTableView()
        self._bonus_table.setModel(self._bonus_proxy)
        self._bonus_table.setSortingEnabled(False)  # keep chronological based on model insertion
        self._bonus_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._bonus_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._bonus_table.setShowGrid(False)
        self._bonus_table.verticalHeader().setVisible(False)
        self._bonus_table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._bonus_table.horizontalHeader().setStretchLastSection(True)
        self._bonus_table.verticalHeader().setDefaultSectionSize(50)
        self._bonus_table.setStyleSheet("""
            QTableView { background: #FAF8F5; border: 1px solid #CBD5E1; border-radius: 10px; gridline-color: #E7E3DC; selection-background-color: #EFF6FF; font-size: 11.5pt; font-weight: 500; color: #0F172A; }
            QTableView::item { padding: 0 10px; border: none; }
            QTableView::item:selected { background: #EFF6FF; color: #1E3A8A; font-weight: 600; }
            QHeaderView::section { background: #E2E8F0; color: #0F172A; font-size: 9.5pt; font-weight: 800; padding: 8px 10px; border: none; border-bottom: 2.5px solid #EA580C; border-right: 1px solid #CBD5E1; text-transform: uppercase; letter-spacing: 0.8px; }
            QHeaderView::section:hover { background: #CBD5E1; color: #0F172A; }
            QHeaderView::section:first { border-top-left-radius: 10px; }
            QHeaderView::section:last { border-right: none; border-top-right-radius: 10px; }
        """)
        
        for i, w in enumerate([110, 90, 250, 70, 80, 450]):
            self._bonus_table.setColumnWidth(i, w)
            
        self._bonus_table.setItemDelegateForColumn(6, LinkDelegate(self))
        self._bonus_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        lay.addWidget(self._bonus_table, stretch=1)
        
        return panel

    def _on_bonus_found(self, ann: dict):
        try:
            is_new = save_bonus_announcement(ann)
            if is_new:
                self._bonus_model.prepend(ann)
                if not ann.get("_silent", False):
                    evt = ann.get("event_type", "Bonus")
                    prefix = "🎁 Bonus Announcement" if evt == "Bonus" else "✂️ Stock Split"
                    os_notify(
                        f"{prefix}: {ann['company']}",
                        f"Ratio {ann.get('ratio', '?')} | Source: {ann['source']}"
                    )
        except Exception as e:
            logger.exception(f"Error handling new bonus announcement: {e}")

    def _update_pos_summary(self):
        if hasattr(self, "_proxy_model") and self._proxy_model and self._proxy_model.rowCount() != self._pos_model.rowCount():
            rows = []
            for r in range(self._proxy_model.rowCount()):
                src_idx = self._proxy_model.mapToSource(self._proxy_model.index(r, 0))
                row_data = self._pos_model.row_at(src_idx.row())
                if row_data:
                    rows.append(row_data)
            inv = sum(r.get("value", 0.0) for r in rows)
            mtm = sum(r.get("mtm", 0.0) for r in rows)
            count = len(rows)
        else:
            t = self._pos_model.totals()
            inv = t.get("invested", 0.0)
            mtm = t.get("mtm", 0.0)
            count = t.get("count", 0)

        gain_pct = (mtm / inv * 100.0) if inv > 0 else 0.0
        color_hex = "#15803D" if mtm >= 0 else "#DC2626"
        gain_sign = "+" if gain_pct >= 0 else ""
        mtm_sign = "+₹" if mtm >= 0 else "-₹"
        mtm_txt = f"{mtm_sign}{abs(mtm):,.2f}"
        gain_txt = f"{gain_sign}{gain_pct:.2f}%"
        inv_txt = f"₹{inv:,.2f}" if (inv % 1 != 0) else f"₹{inv:,.0f}"

        if hasattr(self, "_pos_stat_invested"):
            self._pos_stat_invested.setText(inv_txt)
        if hasattr(self, "_pos_stat_mtm"):
            self._pos_stat_mtm.setText(mtm_txt)
            self._pos_stat_mtm.setStyleSheet(f"color: {color_hex}; font-size: 12pt; font-weight: bold;")
        if hasattr(self, "_pos_stat_gain"):
            self._pos_stat_gain.setText(gain_txt)
            self._pos_stat_gain.setStyleSheet(f"color: {color_hex}; font-size: 12pt; font-weight: bold;")

        if hasattr(self, "_pos_summary") and self._pos_summary:
            self._pos_summary.setText(
                f"{count} positions  ·  invested ₹{inv:,.0f}"
                f"  ·  MTM <span style='color:{color_hex}; font-weight:bold;'>"
                f"{mtm:+,.0f}</span>"
            )

    def _on_volume_threshold_changed(self, rupees: float):
        """Sidebar changed the minimum traded value → update the global
        threshold and re-filter the live market list so below-threshold stocks
        disappear (and any that now clear it reappear)."""
        set_min_traded_value(rupees)
        self._model.refresh_filter()
        if rupees >= 1e7 and rupees % 1e7 == 0:
            cr = rupees / 1e7
            shown = "all stocks" if rupees <= 0 else f"≥ ₹{cr:,.0f} crore traded today"
        else:
            lakh = rupees / 1e5
            shown = "all stocks" if rupees <= 0 else f"≥ ₹{lakh:,.0f} lakh traded today"
        self._set_status(f"🔎 Volume filter: showing {shown}", C["blue"])

    def _on_vol_spike_filter_changed(self, enabled: bool, min_pct: float):
        """Sidebar toggled/changed the volume-spike filter → update the global
        setting and re-filter the live market list."""
        set_vol_spike_filter_enabled(enabled)
        set_min_vol_spike_pct(min_pct)
        self._model.refresh_filter()
        if enabled:
            msg = f"📈 Volume-spike filter: showing spikes ≥ {min_pct:.0f}%"
            if not self._kite_session:
                msg += " — needs Kite login for spike data"
            self._set_status(msg, C["blue"])
        else:
            self._set_status("Volume-spike filter off", C["muted"])

    def _on_above_high_filter_changed(self, enabled: bool):
        """Sidebar toggled the above-high price filter → update the global
        setting and re-filter the live market list."""
        set_above_high_filter_enabled(enabled)
        self._model.refresh_filter()
        if enabled:
            self._set_status("🎯 Above High filter: showing only stocks above high price", C["blue"])
        else:
            self._set_status("Above High filter off", C["muted"])

    def _on_lookback_period_changed(self, days: int):
        """Sidebar changed the lookback period in calendar days → recompute period highs instantly."""
        set_lookback_days(days)
        exch = self._sidebar._exchange() if hasattr(self, "_sidebar") else None
        recomputed = recompute_cached_highs(days, exchange=exch if exch != "BOTH" else None)

        if hasattr(self, "_ticker") and self._ticker and hasattr(self._ticker, "update_lookback_days"):
            self._ticker.update_lookback_days(days, precomputed_map=recomputed)

        self._model.reapply_lookback(recomputed)

        if hasattr(self, "_chart_panel") and getattr(self._chart_panel, "_row", None):
            sym = self._chart_panel._row.get("symbol")
            if sym in recomputed:
                self._chart_panel._row["high_5y"] = recomputed[sym]["high_5y"]
                self._chart_panel._row["high_date"] = recomputed[sym]["high_date"]
                self._chart_panel.load_stock(self._chart_panel._row)

        self._set_status(f"🎯 Lookback period updated to {days} calendar days — period highs recalculated", C["blue"])

    def _on_buy_requested(self, row: dict, qty: int):
        """Qty entered on Screen 1 → buy immediately at the live CMP. No price
        prompt — the buy price defaults to the current market price and can be
        edited later from the Open Positions section if your fill differed.

        The buy is deferred to the next event-loop tick: this slot fires from
        inside the model's setData() while the Qty cell editor is still being
        committed/destroyed. Mutating models from there is unsafe, so
        QTimer.singleShot(0, …) lets setData() return and the editor close
        cleanly first."""
        QTimer.singleShot(0, lambda: self._confirm_buy(dict(row), qty))

    def _confirm_buy(self, row: dict, qty: int):
        symbol = row["symbol"]
        price = row.get("cmp", 0)
        if price <= 0:
            self._set_status(
                f"⚠️ No live price for {symbol} — buy skipped", C["red"])
            return
        # Stop-loss basis = the stock's 5-year high (the highest price over
        # the last 5 years, from today's cache). Fallback: the screener row's
        # high_5y, then the buy price.
        exch   = row.get("exchange", "NSE")
        cached = get_cached(symbol, exch)
        basis  = (cached or {}).get("high_5y", 0) or row.get("high_5y", 0) or price
        cost_tier = self._cost_tier_cb.currentText() if hasattr(self, "_cost_tier_cb") else "0.10%"
        self._pos_model.open_position(symbol, exch, price, qty,
                                      initial_high=basis,
                                      cost_tier=cost_tier)
        self._sync_position_symbols()
        self._set_status(f"💼 Bought {qty:,} × {symbol} @ ₹{price:,.2f}", C["green"])
        self._tabs.setCurrentIndex(1)

    def _on_manual_add_position(self):
        exch   = self._man_exch.currentText()
        symbol = self._man_sym.text().strip().upper()
        price  = self._man_price.value()
        qty    = self._man_qty.value()
        sl_pct = self._man_sl_pct.value() / 100.0

        if not symbol:
            QMessageBox.warning(self, "Invalid Input", "Please enter a stock symbol.")
            return

        cached = get_cached(symbol, exch)
        if not cached:
            QMessageBox.warning(
                self, "Unknown Symbol",
                f"Cannot add {symbol} because it's not in the {exch} cache.\n"
                "Stop Loss requires a 5-year high. Please build/refresh your cache first."
            )
            return

        cost_tier = self._cost_tier_cb.currentText() if hasattr(self, "_cost_tier_cb") else "0.10%"
        add_open_position(symbol, exch, price, qty, initial_high=cached.get("high_5y", 0.0), stop_loss_pct=sl_pct, cost_tier=cost_tier)
        self._pos_model.reload()
        self._sync_position_symbols()

        # Clear fields
        self._man_sym.clear()
        self._man_price.setValue(0.01)
        self._man_qty.setValue(1)

    def _on_cost_tier_changed(self, cost_tier: str):
        """Update cost category for all open positions when user changes the dropdown."""
        if not cost_tier:
            return
        self._pos_model.set_all_cost_tier(cost_tier)
        self._update_pos_summary()
        self._set_status(f"Updated cost category for all positions to {cost_tier}", C["blue"])

    def _on_strategy_filter_changed(self):
        self._proxy_model.set_target_strategy(self._strategy_filter_combo.currentData())
        self._update_pos_summary()

    def _on_open_pos_context_menu(self, pos_pt, table, proxy):
        index = table.indexAt(pos_pt)
        if not index.isValid():
            return
            
        source_idx = proxy.mapToSource(index)
        row = source_idx.row()
        pos_data = self._pos_model._rows[row]
        
        menu = QMenu(self)
        menu.setStyleSheet(f"background-color: {C['card']}; color: {C['text']}; border: 1px solid {C['border']};")
        
        # Target Options
        if pos_data.get("target_price"):
            tgt_clear_action = menu.addAction("Clear Profit Target")
        else:
            tgt_clear_action = None
            
        tgt_pct_action = menu.addAction("Set Target %...")
        tgt_abs_action = menu.addAction("Set Target Price...")
            
        action = menu.exec(table.viewport().mapToGlobal(pos_pt))
        if not action:
            return
            
        if action == tgt_clear_action:
            self._pos_model.set_target_at(row, None)
            
        elif action == tgt_abs_action:
            current_tgt = pos_data.get("target_price") or (pos_data["cmp"] * 1.1)
            new_tgt, ok = QInputDialog.getDouble(
                self, "Profit Target", 
                f"Set target price for {pos_data['symbol']}:",
                current_tgt, 0.01, 999999.0, 2
            )
            if ok and new_tgt > 0:
                self._pos_model.set_target_at(row, new_tgt)
                
        elif action == tgt_pct_action:
            pct, ok = QInputDialog.getDouble(
                self, "Profit Target %", 
                f"Set target % above buy price for {pos_data['symbol']}:",
                20.0, 1.0, 5000.0, 1
            )
            if ok and pct > 0:
                new_tgt = pos_data["buy_price"] * (1 + pct / 100.0)
                self._pos_model.set_target_at(row, new_tgt)

    def _on_delete_selected_position(self):
        """Delete the currently selected open position after user confirmation."""
        selected = self._pos_table.selectionModel().selectedRows()
        if not selected:
            cur = self._pos_table.currentIndex()
            if cur.isValid():
                selected = [cur]

        if not selected:
            QMessageBox.information(
                self, "Delete Position",
                "Please select a position row in the table first, then click Delete."
            )
            return

        proxy_idx = selected[0]
        source_idx = self._proxy_model.mapToSource(proxy_idx)
        pos = self._pos_model.row_at(source_idx.row())
        if not pos:
            return

        pos_id = pos["id"]
        symbol = pos["symbol"]
        qty = pos.get("qty", 0)

        ans = QMessageBox.question(
            self, "Delete Position",
            f"Are you sure you want to completely delete {qty:,} × {symbol}?\n"
            "It will NOT be saved to closed positions.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return

        row_idx = next((i for i, r in enumerate(self._pos_model._rows) if r["id"] == pos_id), None)
        if row_idx is None:
            return

        if self._pos_model.delete_at(row_idx):
            self._sync_position_symbols()
            self._update_pos_summary()
            self._set_status(f"🗑 Deleted {symbol} position completely.", C["muted"])

    def _on_strategy_picked(self, proxy_index, strategy, proxy):
        """Handle strategy dropdown selection — re-locates by ID, prompts for value."""
        src = proxy.mapToSource(proxy_index)
        pos = self._pos_model.row_at(src.row())
        if not pos:
            return
        pos_id = pos["id"]
        sym    = pos["symbol"]

        if strategy == 0:        # Trailing 5Y High %
            cur = pos.get("stop_loss_pct", 0.10) * 100
            val, ok = QInputDialog.getDouble(self, "Trail 5Y High Stop Loss",
                f"Trailing % below 5-year high for {sym}:", cur, 1.0, 99.0, 1)
        elif strategy == 2:      # Fixed % Below Buy
            cur = pos.get("stop_loss_pct", 0.10) * 100
            val, ok = QInputDialog.getDouble(self, "Fixed % Stop Loss",
                f"Fixed % below buy price for {sym}:", cur, 1.0, 99.0, 1)
        else:                    # strategy == 1: Fixed Price
            cur = pos.get("custom_sl_price") or pos.get("stop_loss", 0.0)
            val, ok = QInputDialog.getDouble(self, "Fixed Price Stop Loss",
                f"Absolute stop loss price for {sym}:", cur, 0.01, 999999.0, 2)
        if not ok:
            return

        row_idx = next((i for i, r in enumerate(self._pos_model._rows) if r["id"] == pos_id), None)
        if row_idx is None:
            return
        self._pos_model.set_sl_strategy_at(row_idx, strategy, val)
        self._update_pos_summary()

    def _on_positions_click(self, index: QModelIndex, table, proxy):
        col = index.column()
        if col in (STRATEGY_COL, BUY_COL):
            table.edit(index)
            return
        if col != OPEN_CLOSE_COL:
            return
            
        source_idx = proxy.mapToSource(index)
        pos = self._pos_model.row_at(source_idx.row())
        if not pos:
            return
            
        pos_id = pos["id"]   # capture ID before dialog blocks event loop
        symbol = pos["symbol"]
        cmp = pos["cmp"] if pos["cmp"] > 0 else pos["buy_price"]
        pnl = (cmp - pos["buy_price"]) * pos["qty"]
        
        if col == OPEN_CLOSE_COL:
            dlg = ClosePositionDialog(pos['qty'], symbol, pos['buy_price'], cmp, self)
            if dlg.exec() != QDialog.Accepted:
                return
            cmp = dlg.exit_price()
            # Re-locate row by ID (index may have shifted while dialog was open)
            row_idx = None
            for i, r in enumerate(self._pos_model._rows):
                if r["id"] == pos_id:
                    row_idx = i
                    break
            if row_idx is None:
                return   # position was closed or removed while dialog was open
            closed = self._pos_model.close_at(row_idx, cmp)
            if closed:
                self._closed_model.add_closed(closed)
                self._sync_position_symbols()
                self._update_closed_summary()
                color = C["green"] if closed['pnl'] >= 0 else C["red"]
                self._set_status(
                    f"💼 Closed {symbol} — P&L {closed['pnl']:+,.0f}", color)

    def _on_targets_context_menu(self, pos):
        index = self._tgt_table.indexAt(pos)
        if not index.isValid(): return
        src_idx = self._tgt_model.mapToSource(index)
        row = src_idx.row()
        menu = QMenu(self)
        menu.setStyleSheet(f"background-color: {C['card']}; color: {C['text']}; border: 1px solid {C['border']};")
        clear_action = menu.addAction("Clear Profit Target")
        action = menu.exec(self._tgt_table.viewport().mapToGlobal(pos))
        if action == clear_action:
            self._pos_model.set_target_at(row, None)

    def _on_targets_click(self, index: QModelIndex):
        from .targets import TARGET_CLOSE_COL, TARGET_DELETE_COL
        col = index.column()
        if col not in (TARGET_CLOSE_COL, TARGET_DELETE_COL):
            return
            
        src_idx = self._tgt_model.mapToSource(index)
        row = src_idx.row()
        pos = self._pos_model.row_at(row)
        if not pos: return
            
        if col == TARGET_DELETE_COL:
            self._pos_model.set_target_at(row, None)
            
        elif col == TARGET_CLOSE_COL:
            pos_id = pos["id"]
            symbol = pos["symbol"]
            cmp = pos["cmp"] if pos["cmp"] > 0 else pos["buy_price"]
            pnl = (cmp - pos["buy_price"]) * pos["qty"]
            dlg = ClosePositionDialog(pos['qty'], symbol, pos['buy_price'], cmp, self)
            if dlg.exec() == QDialog.Accepted:
                cmp = dlg.exit_price()
                row_idx = None
                for i, r in enumerate(self._pos_model._rows):
                    if r["id"] == pos_id:
                        row_idx = i
                        break
                if row_idx is not None:
                    closed = self._pos_model.close_at(row_idx, cmp)
                    if closed:
                        self._closed_model.add_closed(closed)
                        self._sync_position_symbols()
                        self._update_closed_summary()
                        color = C["green"] if closed['pnl'] >= 0 else C["red"]
                        self._set_status(f"💼 Closed {symbol} — P&L {closed['pnl']:+,.0f}", color)

    def _on_sl_filter_changed(self, text: str):
        if "All" in text:
            self._proxy_model.set_target_sl(None)
        elif "5%" in text:
            self._proxy_model.set_target_sl(0.05)
        elif "10%" in text:
            self._proxy_model.set_target_sl(0.10)
        elif "15%" in text:
            self._proxy_model.set_target_sl(0.15)
        elif "20%" in text:
            self._proxy_model.set_target_sl(0.20)
        self._update_pos_summary()

    def _on_sl_warning(self, symbol: str, zone: str, price: float,
                       stop_loss: float, dist_pct: float):
        """Pop-up when a position drifts toward its stop loss."""
        if self._mute_alerts_cb.isChecked():
            return
            
        title = f"⚠️  {symbol} nearing stop loss" if zone == "yellow" else f"🔻  {symbol} very close to stop loss"
        msg = f"CMP ₹{price:,.2f} is {dist_pct:.1f}% above SL ₹{stop_loss:,.2f}"
        color = C["yellow"] if zone == "yellow" else C["red"]
        
        try:
            os_notify(title, msg)
        except Exception:
            Toast.notify(self, title, msg, color, duration=8000)

    def _on_sl_alert(self, symbol: str, price: float, stop_loss: float):
        if self._mute_alerts_cb.isChecked():
            self._set_status(f"⛔ STOP LOSS HIT: {symbol} @ ₹{price:,.2f} (SL ₹{stop_loss:,.2f})", C["red"])
            if self._sidebar.beep_enabled():
                start_parking_alert(0)
                self._stop_alert_btn.setText(f"🔇 Stop {symbol}")
                self._stop_alert_btn.show()
            logger.warning(f"SL HIT: {symbol} @ {price} (SL {stop_loss})")
            return
            
        title = f"⛔  STOP LOSS HIT — {symbol}"
        msg = f"CMP ₹{price:,.2f} has crossed SL ₹{stop_loss:,.2f}. Review the position."
        
        try:
            os_notify(title, msg)
        except Exception:
            Toast.notify(self, title, msg, C["red"], duration=12000)
        self._set_status(
            f"⛔ STOP LOSS HIT: {symbol} @ ₹{price:,.2f} (SL ₹{stop_loss:,.2f})",
            C["red"],
        )
        if self._sidebar.beep_enabled():
            start_parking_alert(0)
            self._stop_alert_btn.setText(f"🔇 Stop {symbol}")
            self._stop_alert_btn.show()
        logger.warning(f"SL HIT: {symbol} @ {price} (SL {stop_loss})")

    def _on_target_alert(self, symbol: str, price: float, target_price: float):
        if self._mute_alerts_cb.isChecked():
            self._set_status(f"🎯 TARGET HIT: {symbol} @ ₹{price:,.2f} (Target ₹{target_price:,.2f})", C["green"])
            if self._sidebar.beep_enabled():
                start_parking_alert(0)
                self._stop_alert_btn.setText(f"🔇 Stop {symbol}")
                self._stop_alert_btn.show()
            logger.info(f"TARGET HIT: {symbol} @ {price} (Target {target_price})")
            return
            
        title = f"🎯  PROFIT TARGET HIT — {symbol}"
        msg = f"CMP ₹{price:,.2f} has reached your target of ₹{target_price:,.2f}!"
        
        try:
            os_notify(title, msg)
        except Exception:
            Toast.notify(self, title, msg, C["green"], duration=12000)
            
        self._set_status(f"🎯 TARGET HIT: {symbol} @ ₹{price:,.2f} (Target ₹{target_price:,.2f})", C["green"])
        if self._sidebar.beep_enabled():
            start_parking_alert(0)
            self._stop_alert_btn.setText(f"🔇 Stop {symbol}")
            self._stop_alert_btn.show()
        logger.info(f"TARGET HIT: {symbol} @ {price} (Target {target_price})")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        Toast._reposition_all()   # keep toasts pinned to the top-right

    def _sync_position_symbols(self):
        if self._ticker:
            self._ticker.set_position_symbols(self._pos_model.symbols())

    def _refresh_position_prices(self):
        """One-shot quote fetch for position symbols (works without WebSocket)."""
        if not self._kite_session:
            QMessageBox.information(
                self, "Not Connected",
                "Login to Kite to fetch live prices for your positions.")
            return
        syms = self._pos_model.symbols()
        if not syms:
            return

        # Group symbols by exchange (a symbol may be NSE or BSE)
        by_exch: dict[str, list[str]] = {}
        for r in self._pos_model._rows:
            by_exch.setdefault(r.get("exchange", "NSE"), []).append(r["symbol"])

        def _fetch():
            try:
                provider = KiteProvider(self._kite_session)
                for exch, symbols in by_exch.items():
                    quotes = provider.fetch_quotes(exch, list(set(symbols)))
                    for sym, q in quotes.items():
                        # hop back to the Qt thread via queued signal
                        self._pos_price_ready.emit(sym, q["last_price"])
            except Exception as e:
                logger.warning(f"Position price refresh failed: {e}")

        import threading
        threading.Thread(target=_fetch, daemon=True).start()

    # ── SCREEN 3: CLOSED POSITIONS ────────────────────────────────────────
    def _make_closed_panel(self):
        panel = QWidget(); panel.setStyleSheet("QWidget#closedPanel { background: #FAF8F5; border: 1px solid #CBD5E1; border-radius: 12px; }")
        panel.setObjectName("closedPanel")
        lay = QVBoxLayout(panel); lay.setContentsMargins(12,10,16,12); lay.setSpacing(10)

        # ── Top Header Bar ──
        hdr = QWidget()
        hdr.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #FDE68A, stop:1 #FEF3C7); border: 1.5px solid #FCD34D; border-radius: 10px;")
        hl = QHBoxLayout(hdr); hl.setContentsMargins(14, 8, 14, 8); hl.setSpacing(10)
        t = QLabel("📁  Closed Positions")
        t.setStyleSheet("color: #78350F; font-size: 14pt; font-weight: 800; background: transparent; border: none;")
        hl.addWidget(t)

        badge = QLabel("REALIZED LEDGER")
        badge.setStyleSheet("background: #B45309; color: #FFFFFF; border-radius: 10px; font-size: 7pt; font-weight: 800; padding: 3px 10px; letter-spacing: 0.8px;")
        hl.addWidget(badge)

        self._closed_summary = QLabel("")
        self._closed_summary.setStyleSheet("color: #451A03; font-size: 9.5pt; font-weight: 700; background: transparent; border: none; padding-left: 10px;")
        hl.addWidget(self._closed_summary)
        hl.addStretch()

        delete_btn = GlowButton("🗑  Delete", accent="#E11D48")
        delete_btn.setFixedHeight(32)
        delete_btn.setStyleSheet("background: #FFF1F2; color: #E11D48; border: 1px solid #FDA4AF; border-radius: 6px; font-weight: bold; padding: 0 14px;")
        delete_btn.clicked.connect(self._delete_closed)
        hl.addWidget(delete_btn)

        export_btn = GlowButton("📊  Export to Excel", accent="#D97706")
        export_btn.setFixedHeight(32)
        export_btn.setStyleSheet("background: #FFFBEB; color: #D97706; border: 1px solid #FDE68A; border-radius: 6px; font-weight: bold; padding: 0 14px;")
        export_btn.clicked.connect(self._export_closed)
        hl.addWidget(export_btn)
        lay.addWidget(hdr)

        self._closed_model = ClosedPositionsModel(C)
        self._closed_model.dataChanged.connect(self._update_closed_summary)
        self._closed_proxy = ClosedPositionsProxyModel()
        self._closed_proxy.setSourceModel(self._closed_model)

        self._closed_table = QTableView()
        self._closed_table.setModel(self._closed_proxy)
        self._closed_table.setSortingEnabled(True)
        self._closed_table.horizontalHeader().setSortIndicatorShown(True)
        self._closed_table.sortByColumn(CLOSED_COLUMNS.index("Close Date"), Qt.DescendingOrder)
        self._closed_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._closed_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._closed_table.setShowGrid(False)
        self._closed_table.verticalHeader().setVisible(False)
        self._closed_table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._closed_table.horizontalHeader().setStretchLastSection(True)
        self._closed_table.verticalHeader().setDefaultSectionSize(50)
        self._closed_table.setStyleSheet("""
            QTableView { background: #FAF8F5; border: 1px solid #CBD5E1; border-radius: 10px; gridline-color: #E7E3DC; selection-background-color: #FEF3C7; font-size: 11.5pt; font-weight: 500; color: #0F172A; }
            QTableView::item { padding: 0 10px; border: none; }
            QTableView::item:selected { background: #FEF3C7; color: #78350F; }
            QHeaderView::section { background: #E2E8F0; color: #0F172A; font-size: 9.5pt; font-weight: 800; padding: 8px 10px; border: none; border-bottom: 2.5px solid #D97706; border-right: 1px solid #CBD5E1; text-transform: uppercase; letter-spacing: 0.8px; }
            QHeaderView::section:hover { background: #CBD5E1; color: #0F172A; }
            QHeaderView::section:first { border-top-left-radius: 10px; }
            QHeaderView::section:last { border-right: none; border-top-right-radius: 10px; }
        """)
        self._closed_table.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.SelectedClicked
            | QAbstractItemView.EditKeyPressed
        )
        if "Remarks" in CLOSED_COLUMNS:
            remarks_col = CLOSED_COLUMNS.index("Remarks")
            self._closed_table.setItemDelegateForColumn(remarks_col, RemarksDelegate(self))
        for i, w in enumerate([100, 90, 95, 65, 90, 95, 105, 110, 80, 80, 95, 95, 160]):
            self._closed_table.setColumnWidth(i, w)
        lay.addWidget(self._closed_table, stretch=1)

        self._update_closed_summary()
        return panel

    def _update_closed_summary(self):
        t = self._closed_model.totals()
        color = "#15803D" if t["pnl"] >= 0 else "#DC2626"
        self._closed_summary.setText(
            f"{t['count']} trades  ·  total booked "
            f"<span style='color:{color}; font-weight:bold;'>{t['pnl']:+,.0f}</span>"
        )

    def _delete_closed(self):
        sel = self._closed_table.selectionModel()
        if not sel:
            return
        selected_indexes = sel.selectedRows()
        if not selected_indexes:
            QMessageBox.information(
                self, "Nothing Selected",
                "Select one or more closed trades to delete.")
            return
        rows = sorted({self._closed_proxy.mapToSource(idx).row() for idx in selected_indexes})
        n = len(rows)
        resp = QMessageBox.question(
            self, "Delete Closed Trades",
            f"Delete {n} trade{'s' if n != 1 else ''}? This cannot be undone.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if resp != QMessageBox.Yes:
            return
        deleted = self._closed_model.delete_by_rows(rows)
        self._update_closed_summary()
        self._set_status(
            f"🗑 Deleted {deleted} trade{'s' if deleted != 1 else ''}", C["muted"])

    def _export_closed(self):
        rows = self._closed_model.all_rows()
        if not rows:
            QMessageBox.information(self, "Nothing to Export",
                                    "No closed positions yet.")
            return
        default = f"closed_positions_{datetime.now().strftime('%Y%m%d')}.xlsx"
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Closed Positions", default,
            "Excel files (*.xlsx)",
        )
        if not path:
            return
        try:
            written = export_closed_to_xlsx(path, rows)
            self._set_status(f"📊 Exported {len(rows)} trades → {written}", C["green"])
        except Exception as e:
            QMessageBox.warning(self, "Export Failed", str(e))

    # ── STRATEGY NOTES (TAB 6) ──────────────────────────────────────────
    def _make_notes_panel(self):
        panel = QWidget()
        panel.setStyleSheet("QWidget#notesPanel { background: #FAF8F5; border: 1px solid #CBD5E1; border-radius: 12px; }")
        panel.setObjectName("notesPanel")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 10, 16, 12)
        lay.setSpacing(10)

        # ── Top Header Bar ──
        hdr = QWidget()
        hdr.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #CCFBF1, stop:1 #E0F2FE); border: 1.5px solid #99F6E4; border-radius: 10px;")
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(14, 8, 14, 8)
        hl.setSpacing(10)

        t = QLabel("📝  Strategy Notes")
        t.setStyleSheet("color: #115E59; font-size: 14pt; font-weight: 800; background: transparent; border: none;")
        hl.addWidget(t)

        badge = QLabel("JOURNAL")
        badge.setStyleSheet("background: #0F766E; color: #FFFFFF; border-radius: 10px; font-size: 7pt; font-weight: 800; padding: 3px 10px; letter-spacing: 0.8px;")
        hl.addWidget(badge)

        self._notes_summary = QLabel("")
        self._notes_summary.setStyleSheet("color: #134E4A; font-size: 9.5pt; font-weight: 700; background: transparent; border: none; padding-left: 10px;")
        hl.addWidget(self._notes_summary)
        hl.addStretch()

        self._notes_search = QLineEdit()
        self._notes_search.setPlaceholderText("🔍 Filter notes...")
        self._notes_search.setFixedWidth(200)
        self._notes_search.setStyleSheet("background: #FFFFFF; border: 1px solid #99F6E4; border-radius: 6px; padding: 4px 8px; color: #0F172A; font-size: 9pt;")
        self._notes_search.textChanged.connect(self._on_notes_search_changed)
        hl.addWidget(self._notes_search)

        del_btn = GlowButton("🗑  Delete", accent="#E11D48")
        del_btn.setFixedHeight(32)
        del_btn.setStyleSheet("background: #FFF1F2; color: #E11D48; border: 1px solid #FDA4AF; border-radius: 6px; font-weight: bold; padding: 0 14px;")
        del_btn.clicked.connect(self._delete_notes)
        hl.addWidget(del_btn)

        export_btn = GlowButton("📊  Export to Excel", accent="#0D9488")
        export_btn.setFixedHeight(32)
        export_btn.setStyleSheet("background: #F0FDFA; color: #0D9488; border: 1px solid #99F6E4; border-radius: 6px; font-weight: bold; padding: 0 14px;")
        export_btn.clicked.connect(self._export_notes)
        hl.addWidget(export_btn)
        lay.addWidget(hdr)

        # ── Quick Add Strategy Note Bar ──
        add_w = QWidget()
        add_w.setStyleSheet("background: #F0FDFA; border-radius: 8px; border: 1.5px solid #99F6E4;")
        add_l = QHBoxLayout(add_w)
        add_l.setContentsMargins(12, 6, 12, 6)
        add_l.setSpacing(10)

        lbl_strat = QLabel("Strategy Type:")
        lbl_strat.setStyleSheet("color: #0F766E; font-weight: bold; background: transparent; border: none;")
        add_l.addWidget(lbl_strat)

        self._note_strat_input = QLineEdit()
        self._note_strat_input.setPlaceholderText("e.g. 5Y High Breakout, Trailing SL...")
        self._note_strat_input.setFixedWidth(220)
        self._note_strat_input.setStyleSheet("background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 4px; padding: 4px 8px; color: #0F172A;")

        # Populate completer with strategies from open/closed positions and predefined types
        strat_suggestions = ["5Y High Breakout", "Trailing SL", "Fixed Price SL", "Fixed % Below Buy", "Consolidation Breakout", "EMA Crossover", "Trend Following", "Swing Trade"]
        if hasattr(self, "_pos_model") and hasattr(self._pos_model, "_rows"):
            for p in self._pos_model._rows:
                s = p.get("strategy")
                if s and s not in strat_suggestions:
                    strat_suggestions.append(s)
        self._notes_completer = QCompleter(strat_suggestions)
        self._notes_completer.setCaseSensitivity(Qt.CaseInsensitive)
        self._note_strat_input.setCompleter(self._notes_completer)
        add_l.addWidget(self._note_strat_input)

        lbl_comm = QLabel("Comments:")
        lbl_comm.setStyleSheet("color: #0F766E; font-weight: bold; background: transparent; border: none;")
        add_l.addWidget(lbl_comm)

        self._note_comm_input = QLineEdit()
        self._note_comm_input.setPlaceholderText("Enter comments, observations, trade rationale...")
        self._note_comm_input.setStyleSheet("background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 4px; padding: 4px 8px; color: #0F172A;")
        add_l.addWidget(self._note_comm_input, stretch=1)

        btn_add = GhostButton("➕ Add Note")
        btn_add.setStyleSheet("background: #0D9488; color: white; border: none; padding: 6px 14px; border-radius: 6px; font-weight: bold; font-size: 9pt;")
        btn_add.clicked.connect(self._on_add_note)
        add_l.addWidget(btn_add)

        self._note_strat_input.returnPressed.connect(lambda: self._note_comm_input.setFocus())
        self._note_comm_input.returnPressed.connect(self._on_add_note)
        lay.addWidget(add_w)

        # ── Notes Table ──
        self._notes_model = StrategyNotesModel(C)
        self._notes_model.dataChanged.connect(lambda *_: self._update_notes_summary())
        self._notes_model.rowsInserted.connect(lambda *_: self._update_notes_summary())
        self._notes_model.rowsRemoved.connect(lambda *_: self._update_notes_summary())
        self._notes_proxy = StrategyNotesProxyModel()
        self._notes_proxy.setSourceModel(self._notes_model)

        self._notes_table = QTableView()
        self._notes_table.setModel(self._notes_proxy)
        self._notes_table.setSortingEnabled(True)
        self._notes_table.horizontalHeader().setSortIndicatorShown(True)
        self._notes_table.sortByColumn(0, Qt.DescendingOrder)
        self._notes_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._notes_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._notes_table.setShowGrid(False)
        self._notes_table.verticalHeader().setVisible(False)
        self._notes_table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._notes_table.horizontalHeader().setStretchLastSection(True)
        self._notes_table.verticalHeader().setDefaultSectionSize(48)
        self._notes_table.setStyleSheet("""
            QTableView { background: #FAF8F5; border: 1px solid #CBD5E1; border-radius: 10px; gridline-color: #E7E3DC; selection-background-color: #CCFBF1; font-size: 11pt; font-weight: 500; color: #0F172A; }
            QTableView::item { padding: 0 10px; border: none; }
            QTableView::item:selected { background: #CCFBF1; color: #115E59; }
            QHeaderView::section { background: #E2E8F0; color: #0F172A; font-size: 9.5pt; font-weight: 800; padding: 8px 10px; border: none; border-bottom: 2.5px solid #0D9488; border-right: 1px solid #CBD5E1; text-transform: uppercase; letter-spacing: 0.8px; }
            QHeaderView::section:hover { background: #CBD5E1; color: #0F172A; }
            QHeaderView::section:first { border-top-left-radius: 10px; }
            QHeaderView::section:last { border-right: none; border-top-right-radius: 10px; }
        """)
        self._notes_table.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.SelectedClicked
            | QAbstractItemView.EditKeyPressed
        )

        notes_delegate = NotesCellDelegate(self)
        for c in range(len(NOTE_COLUMNS)):
            self._notes_table.setItemDelegateForColumn(c, notes_delegate)

        self._notes_table.setColumnWidth(0, 120)  # Date
        self._notes_table.setColumnWidth(1, 230)  # Strategy Type
        # Comments stretches to fill remaining space

        self._notes_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._notes_table.customContextMenuRequested.connect(self._on_notes_context_menu)

        lay.addWidget(self._notes_table, stretch=1)
        self._update_notes_summary()
        return panel

    def _update_notes_summary(self):
        count = self._notes_model.rowCount()
        self._notes_summary.setText(
            f"{count} note{'s' if count != 1 else ''} logged  ·  <span style='color:#0F766E;'>click any cell to edit</span>"
        )

    def _on_add_note(self):
        strat = self._note_strat_input.text().strip()
        comm = self._note_comm_input.text().strip()
        if not strat and not comm:
            Toast(self, "Empty Note", "Please enter a strategy type or comments.", "#E11D48")
            return

        # Auto-fetches the date on which the strategy was entered (today's date)
        self._notes_model.add_note(strategy_type=strat, comments=comm)
        self._update_notes_summary()
        self._note_comm_input.clear()
        self._note_strat_input.clear()
        self._note_strat_input.setFocus()
        Toast(self, "Note Saved", f"Strategy note saved for today ({datetime.now().strftime('%d/%b/%y')})", "#0D9488")

    def _on_notes_search_changed(self, text: str):
        self._notes_proxy.set_filter_query(text)

    def _delete_notes(self):
        sel = self._notes_table.selectionModel()
        if not sel:
            return
        selected_indexes = sel.selectedRows()
        if not selected_indexes:
            QMessageBox.information(self, "Nothing Selected", "Select notes to delete.")
            return

        resp = QMessageBox.question(
            self, "Confirm Delete",
            f"Delete {len(selected_indexes)} selected note{'s' if len(selected_indexes) != 1 else ''}?",
            QMessageBox.Yes | QMessageBox.No
        )
        if resp != QMessageBox.Yes:
            return

        note_ids = []
        for proxy_idx in selected_indexes:
            src_idx = self._notes_proxy.mapToSource(proxy_idx)
            row_data = self._notes_model.row_at(src_idx.row())
            if row_data and "id" in row_data:
                note_ids.append(row_data["id"])

        self._notes_model.delete_notes(note_ids)
        self._update_notes_summary()
        Toast(self, "Deleted", f"Deleted {len(note_ids)} note{'s' if len(note_ids) != 1 else ''}", "#E11D48")

    def _export_notes(self):
        if self._notes_model.rowCount() == 0:
            QMessageBox.information(self, "Nothing to Export", "No strategy notes yet.")
            return

        default = f"strategy_notes_{datetime.now().strftime('%Y%m%d')}.xlsx"
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Strategy Notes", default,
            "Excel files (*.xlsx);;CSV files (*.csv)",
        )
        if not path:
            return
        try:
            ok = export_strategy_notes_to_excel(path)
            if ok:
                Toast(self, "Exported", f"Strategy notes exported to {Path(path).name}", "#0D9488")
            else:
                QMessageBox.warning(self, "Export Failed", "Could not export strategy notes.")
        except Exception as e:
            QMessageBox.warning(self, "Export Failed", str(e))

    def _on_notes_context_menu(self, pos):
        idx = self._notes_table.indexAt(pos)
        menu = QMenu(self)
        if idx.isValid():
            src_idx = self._notes_proxy.mapToSource(idx)
            row_data = self._notes_model.row_at(src_idx.row())
            if row_data:
                comm_act = menu.addAction("📋 Copy Comments")
                comm_act.triggered.connect(lambda: QApplication.clipboard().setText(row_data.get("comments", "")))
            del_act = menu.addAction("🗑 Delete Note")
            del_act.triggered.connect(self._delete_notes)
            menu.addSeparator()
        add_act = menu.addAction("➕ Add Note")
        add_act.triggered.connect(lambda: self._note_strat_input.setFocus())
        menu.exec(self._notes_table.viewport().mapToGlobal(pos))


    # ── CACHE BUILD ───────────────────────────────────────────────────────
    def _start_cache_build(self, exchange: str, force: bool):
        if self._cache_worker and self._cache_worker.isRunning():
            return
        if self._scan_worker and self._scan_worker.isRunning():
            QMessageBox.information(self, "Scan Running", "Stop the live scan before rebuilding the cache.")
            return

        self._last_exchange = exchange
        self._sidebar.set_cache_building(True)
        verb = "Force-refreshing" if force else "Building"
        self._set_status(f"{verb} {exchange} cache via yfinance…", C["blue"])

        self._cache_worker = CacheBuilderWorker(exchange, force=force)
        self._cache_worker.progress.connect(self._on_cache_progress)
        self._cache_worker.finished.connect(self._on_cache_done)
        self._cache_worker.error.connect(lambda msg: self._set_status(f"Cache error: {msg}", C["red"]))
        self._cache_worker.start()

    def _on_cache_progress(self, done: int, total: int, symbol: str, skipped: int):
        self._sidebar.set_cache_progress(done, total, symbol, skipped)

    def _on_cache_done(self, succeeded: int, failed: int, skipped: int, duration: float):
        self._sidebar.set_cache_building(False)
        # Re-anchor open positions to the freshly cached 5-year highs so any
        # higher historical high discovered in this rebuild raises the SL basis.
        bumped = self._pos_model.reanchor_from_cache()
        
        # Update autocomplete dropdown suggestions from the fresh cache database
        self._update_completer()

        mins = int(duration // 60); secs = int(duration % 60)
        bump_txt = f"  ·  {bumped} SL basis raised" if bumped else ""
        self._set_status(
            f"✅ Cache ready — {succeeded:,} stocks in {mins}m{secs:02d}s  "
            f"({failed} failed, {skipped} skipped today){bump_txt}",
            C["green"],
        )

    def _on_row(self, row: dict):
        self._model.append_row(row)

    # ── TABLE CLICK → CHART PANEL ────────────────────────────────────────────
    def _on_table_click(self, index):
        """Qty column → open the quantity editor; any other column → chart."""
        if index.column() == QTY_COL:
            # Qt edit triggers (SelectedClicked/DoubleClicked) already open the
            # editor.  Calling edit() again while one is live crashes or resets
            # the value.  Let the edit triggers handle it — just return.
            return
        row = self._model.data(index, Qt.UserRole)
        if row:
            self._chart_panel.show()
            self._chart_panel.load_stock(row)

    # ── WEBSOCKET (real-time) ─────────────────────────────────────────────
    def _start_websocket(self, exchange: str):
        # Ignore internal exchange-changed signal when not live
        if exchange == "__exchange_changed__":
            if self._ticker and self._last_exchange != self._sidebar._exchange():
                exchange = self._sidebar._exchange()
            else:
                return

        if not self._kite_session:
            QMessageBox.warning(self, "Not Connected",
                "Login to Kite first before starting the live feed.")
            return

        # Check cache exists for requested exchange(s)
        exchs = ["NSE", "BSE"] if exchange == "BOTH" else [exchange]
        for e in exchs:
            cov = get_cache_coverage(e)
            if cov["today_cached"] == 0:
                QMessageBox.warning(self, "Cache Empty",
                    f"No {e} cache for today.\nPlease click '📊 Build Cache' first.")
                return

        # Ensure instrument tokens exist
        from .db import _get_conn as _db_conn
        with _db_conn() as conn:
            count = conn.execute(
                "SELECT COUNT(*) as n FROM instrument_map"
            ).fetchone()["n"]
        if count == 0:
            self._set_status("Fetching instrument tokens from Kite…", C["yellow"])
            self._cache_instruments(self._kite_session)

        self._last_exchange = exchange

        if self._ticker:
            # Already live or previously connected — switch subscriptions
            self._model.clear()
            self._empty.hide()
            with self._tick_lock:
                self._tick_count = 0
            ok = self._ticker.change_exchange(exchange)
            if ok:
                self._sidebar.set_ws_live(True)
                self._set_status(f"● Live — {exchange}", C["green"])
                # Populate table immediately with a snapshot rather than waiting
                # for ticks to arrive one by one
                self._ws_initial_snapshot(exchange)
            else:
                self._set_status(f"Failed to switch to {exchange}", C["red"])
            return

        # First ever connect — create ticker and wire signals
        self._model.clear()
        self._empty.hide()
        with self._tick_lock:
            self._tick_count = 0

        if self._ticker is None:
            self._ticker = KiteTickerWorker(self._kite_session, exchange)
            self._ticker.row_added.connect(self._on_ws_row_added)
            self._ticker.row_removed.connect(self._on_ws_row_removed)
            self._ticker.tick_update.connect(self._on_ws_tick_update)
            self._ticker.alert_triggered.connect(self._on_ws_alert)
            self._ticker.ws_connected.connect(self._on_ws_connected)
            self._ticker.ws_disconnected.connect(self._on_ws_disconnected)
            self._ticker.ws_error.connect(self._on_ws_error)
            self._ticker.status_changed.connect(self._on_ws_status)
            self._ticker.position_tick.connect(self._pos_model.update_price)

        self._sync_position_symbols()
        ok = self._ticker.connect() if self._ticker.exchange == exchange              else self._ticker.change_exchange(exchange)
        if ok:
            self._sidebar.set_ws_live(True)
            # Snapshot on first connect too — populates table immediately
            self._ws_initial_snapshot(exchange)

    def _stop_websocket(self):
        if self._ticker:
            self._ticker.disconnect()
        self._sidebar.set_ws_live(False)
        self._sidebar.set_ws_status("● Disconnected", C["muted"])
        self._model.clear()
        self._vol_spike_tracker.clear()
        self._chart_panel.hide()
        stop_parking_alert()
        self._stop_alert_btn.hide()

    # WebSocket signal handlers
    def _on_ws_connected(self):
        self._sidebar.set_ws_status("● Live — receiving ticks", C["green"])
        self._set_status(f"● Live feed active — {self._last_exchange}", C["green"])

    def _on_ws_disconnected(self):
        self._sidebar.set_ws_status("● Disconnected", C["muted"])

    def _on_ws_error(self, msg: str):
        self._sidebar.set_ws_status(f"● Error: {msg[:40]}", C["red"])
        self._set_status(f"WebSocket error: {msg}", C["red"])

    def _on_ws_status(self, msg: str, color_key: str):
        color = C.get(color_key, C["muted"])
        self._sidebar.set_ws_status(msg, color)
        self._set_status(msg, color)

    def _on_vol_spike_calculated(self, symbol: str, spike_pct: float, prev_vol: float, today_vol: float):
        self._model.update_volume_spike(symbol, spike_pct, prev_vol)

    def _on_ws_row_added(self, row: dict):
        self._model.append_row(row)
        with self._tick_lock:
            self._tick_count += 1
        self._sidebar.set_tick_count(len(self._model.all_rows()))
        self._summary_timer.start()   # coalesced rebuild
        if self._kite_session:
            self._vol_spike_tracker.request_symbol(
                row["symbol"],
                row.get("exchange", "NSE"),
                row.get("latest_volume", 0.0),
            )

    def _on_ws_row_removed(self, symbol: str):
        self._model.remove_row(symbol)
        self._sidebar.set_tick_count(len(self._model.all_rows()))
        self._summary_timer.start()   # coalesced rebuild

    def _on_ws_tick_update(self, symbol: str, price: float,
                           volume: float, diff_pct: float, tag: str):
        # Fold the spike value into the row BEFORE update_live_price so the one
        # full-row repaint it emits also refreshes the Vol Spike column — no
        # extra dataChanged per tick.
        if self._kite_session:
            if self._vol_spike_tracker.has_symbol(symbol):
                spike_data = self._vol_spike_tracker.calculate_spike_pct(symbol, volume)
                if spike_data is not None:
                    self._model.set_volume_spike_value(symbol, spike_data[0], spike_data[1])
            else:
                self._vol_spike_tracker.request_symbol(symbol, self._last_exchange, volume)
        self._model.update_live_price(symbol, price, volume)

    def _on_ws_alert(self, symbol: str, company: str,
                     price: float, high_5y: float, diff_pct: float):
        if self._sidebar.beep_enabled():
            start_parking_alert(max(0, diff_pct))
            self._stop_alert_btn.setText(f"🔇 Stop {symbol}")
            self._stop_alert_btn.show()
        self._set_status(f"⛔ ALERT: {symbol} at/above 5Y High! CMP ₹{price:,.2f} (+{diff_pct:.2f}%)", C["red"])
        logger.info(f"ALERT: {symbol} @ ₹{price:,.2f}  ({diff_pct:+.2f}% vs 5Y high)")

    def _ws_initial_snapshot(self, exchange: str):
        """
        Run a quick LTP snapshot immediately after WebSocket connects.
        Populates the table right away instead of waiting for ticks to
        arrive one by one over several minutes.
        Runs in background thread so it doesn't block the UI.
        """
        import threading

        def _snap():
            """Collect screened results in a list, then hand them to the
            main thread via QTimer.singleShot so no Qt signal is emitted
            from a non-Qt thread (which would segfault)."""
            results: list[tuple[str, dict]] = []   # (action, data)
            try:
                exchanges = ["NSE", "BSE"] if exchange == "BOTH" else [exchange]
                for exch in exchanges:
                    from .db import get_all_cached_for_exchange
                    cache_map   = get_all_cached_for_exchange(exch)
                    if not cache_map:
                        continue

                    stocks = get_all_stocks_from_db(exch)
                    if not stocks:
                        from .stocks import NSE_STOCKS, BSE_STOCKS
                        stocks = NSE_STOCKS if exch == "NSE" else BSE_STOCKS
                    company_map = {s: co for s, co in stocks}

                    if self._kite_session:
                        from .engine import KiteProvider
                        provider  = KiteProvider(self._kite_session)
                        sym_list  = list(cache_map.keys())
                        quote_map = provider.fetch_quotes(exch, sym_list)
                    else:
                        quote_map = {}

                    for symbol, cached in cache_map.items():
                        if not self._ticker or not self._ticker._running:
                            return
                        if symbol in quote_map:
                            cmp    = quote_map[symbol]["last_price"]
                            volume = quote_map[symbol]["volume"]
                        else:
                            cmp    = cached.get("last_close", 0)
                            volume = 0
                        result = screen_from_cache(
                            symbol, company_map.get(symbol, symbol),
                            exch, cached, cmp, volume,
                        )
                        if result:
                            results.append((symbol, result))
            except Exception as e:
                logger.warning(f"Initial snapshot failed: {e}")
                return

            # Deliver results on the Qt main thread
            def _deliver():
                if not self._ticker:
                    return
                for symbol, result in results:
                    if not self._ticker._running:
                        break
                    with self._ticker._active_lock:
                        already = symbol in self._ticker._active_symbols
                    if not already:
                        with self._ticker._active_lock:
                            self._ticker._active_symbols[symbol] = result["tag"]
                        self._ticker.row_added.emit(result)
                    else:
                        self._ticker.tick_update.emit(
                            symbol,
                            result["cmp"],
                            result.get("latest_volume", 0),
                            result["diff_pct"],
                            result["tag"],
                        )

            QTimer.singleShot(0, _deliver)

        threading.Thread(target=_snap, daemon=True).start()

    def _update_summary_from_model(self):
        rows   = self._model.all_rows()
        alerts = sum(1 for r in rows if r["tag"] == "alert")
        nears  = sum(1 for r in rows if r["tag"] == "near")
        self._sidebar.set_summary(len(rows), alerts, nears)
        self._refresh_notif_bar(rows)

    def _refresh_notif_bar(self, rows: list[dict] | None = None):
        if rows is None:
            rows = self._model.all_rows()

        hot = [r for r in rows if r["tag"] == "alert" and r.get("volume_passed", False)]

        if not hot:
            self._notif_bar.hide()
            self._notif_scroll_timer.stop()
            return

        symbols = [r["symbol"] for r in sorted(hot, key=lambda x: x["diff_pct"], reverse=True)]
        separator = "    ◆    "
        text = "⚠️ ALERTS:   " + separator.join(symbols)

        self._notif_label.setText(text)
        self._notif_label.adjustSize()

        clip_h = self._notif_clip.height() or 24
        lbl_h  = self._notif_label.height()
        self._notif_label.move(0, max(0, (clip_h - lbl_h) // 2))

        self._notif_bar.show()
        self._notif_scroll_pos = 0.0
        self._notif_scroll_dir = 1
        self._notif_label.move(
            self._notif_clip.width(),
            max(0, (clip_h - lbl_h) // 2)
        )
        self._notif_scroll_timer.start()

    def _tick_notif_scroll(self):
        if (self._notif_bar.underMouse() or
            self._notif_clip.underMouse() or
            self._notif_label.underMouse()):
            return

        clip_w = self._notif_clip.width()
        lbl_w  = self._notif_label.width()

        if lbl_w <= clip_w:
            self._notif_label.move(0, self._notif_label.y())
            self._notif_scroll_timer.stop()
            return

        self._notif_scroll_pos += 4.5
        if self._notif_scroll_pos > lbl_w + 40:
            self._notif_scroll_pos = 0.0

        self._notif_label.move(
            clip_w - int(self._notif_scroll_pos),
            self._notif_label.y(),
        )

    # ── STOP ──────────────────────────────────────────────────────────────
    def _stop_all(self):
        if self._cache_worker and self._cache_worker.isRunning():
            self._cache_worker.stop()
            self._sidebar.set_cache_building(False)
            self._set_status("Cache build stopped", C["yellow"])
        if self._scan_worker and self._scan_worker.isRunning():
            self._scan_worker.stop()
            self._sidebar.set_scanning(False)
            self._set_status("Scan stopped", C["yellow"])
        if self._ticker:
            self._stop_websocket()

    def _stop_alert(self):
        stop_parking_alert()
        self._stop_alert_btn.setText("🔇 Stop Alert")
        self._stop_alert_btn.hide()

    # ── KITE ──────────────────────────────────────────────────────────────
    def _try_restore_kite_session(self):
        try:
            from kiteconnect import KiteConnect
            token = load_access_token()
            if token:
                kite = KiteConnect(api_key=KITE_API_KEY)
                kite.set_access_token(token)
                self._kite_session = kite
                self._vol_spike_tracker.set_kite_session(kite)
                self._chart_panel.set_kite_session(kite)
                if self._ticker:
                    self._ticker.set_kite_session(kite)
                self._sidebar.set_kite_status(True)
                logger.info("Kite session restored from saved token")
                # Re-cache instruments if table is empty
                threading.Thread(
                    target=self._ensure_instruments_cached,
                    args=(kite,), daemon=True
                ).start()
        except Exception as e:
            logger.warning(f"Could not restore Kite session: {e}")

    def _connect_with_access_token(self, access_token: str):
        """Connect to Kite using a directly provided access_token (no request_token exchange)."""
        if not is_configured():
            QMessageBox.warning(self, "Not Configured",
                "Set KITE_API_KEY in config.py first.")
            return
        try:
            from kiteconnect import KiteConnect
            kite = KiteConnect(api_key=KITE_API_KEY)
            kite.set_access_token(access_token)
            # Validate by making a lightweight API call
            profile = kite.profile()
            save_access_token(access_token)
            self._kite_session = kite
            self._vol_spike_tracker.set_kite_session(kite)
            self._chart_panel.set_kite_session(kite)
            if self._ticker:
                self._ticker.set_kite_session(kite)   # live feed follows the new token
            self._sidebar.set_kite_status(True)
            self._set_status(
                f"Kite connected as {profile.get('user_name', '')} — live prices enabled",
                C["green"],
            )
            # Cache instruments in background
            threading.Thread(target=self._cache_instruments, args=(kite,), daemon=True).start()
        except ImportError:
            QMessageBox.critical(self, "Missing Library", "Run: pip install kiteconnect")
        except Exception as e:
            QMessageBox.critical(self, "Connection Failed",
                f"Could not connect with the provided access token:\n{e}")

    def _cache_instruments(self, kite):
        """Always fetch and save fresh instrument tokens (called after login)."""
        try:
            save_instruments(kite.instruments("NSE"))
            save_instruments(kite.instruments("BSE"))
            logger.info("Instrument tokens cached from Kite")
        except Exception as e:
            logger.error(f"Instrument cache failed: {e}")

    def _ensure_instruments_cached(self, kite):
        """
        Called on session restore.
        Checks if BSE instruments are in the new scrip-code format.
        Re-caches if missing or in old tradingsymbol format.
        """
        from .db import _get_conn
        with _get_conn() as conn:
            total = conn.execute(
                "SELECT COUNT(*) as n FROM instrument_map"
            ).fetchone()["n"]
    
            # Check if BSE instruments are stored with numeric scrip codes (new format)
            bse_scrip_count = conn.execute(
                "SELECT COUNT(*) as n FROM instrument_map "
                "WHERE exchange='BSE' AND symbol GLOB '[0-9]*'"
            ).fetchone()["n"]

        if total == 0:
            logger.info("Instrument map empty — fetching from Kite…")
            self._cache_instruments(kite)
        elif bse_scrip_count == 0:
            logger.info("BSE instruments in old format — re-caching…")
            self._cache_instruments(kite)
        else:
            logger.info(
                f"Instrument map OK: {total} total, {bse_scrip_count} BSE scrip-coded"
            )

    # ── DB INFO ───────────────────────────────────────────────────────────
    def _show_db_info(self):
        DbInfoDialog(self).exec()

    # ── FILTER ────────────────────────────────────────────────────────────
    def _apply_filter(self):
        if hasattr(self, "_filter_group"):
            checked = self._filter_group.checkedButton()
            if checked: self._model.set_filter(checked.value)

    # ── STATUS ────────────────────────────────────────────────────────────
    def _set_status(self, msg: str, color: str = None):
        color = color or C["muted"]
        self._status_badge.setText(f"● {msg}")
        self._status_badge.setStyleSheet(f"color: {color}; background: {C['card']}; border: 1px solid {C['border']}; border-radius: 14px; font-size: 8pt; font-weight: bold; padding: 4px 16px;")
        self._sb_left.setText(msg)
        self._sb_left.setStyleSheet(f"color: {color}; background: transparent;")

    def changeEvent(self, event):
        """Stop the scroll timer when minimized to save CPU; restart on restore."""
        super().changeEvent(event)
        if event.type() == event.Type.WindowStateChange:
            if self.isMinimized():
                self._notif_scroll_timer.stop()
            elif self._notif_bar.isVisible():
                self._notif_scroll_timer.start()

    def closeEvent(self, event):
        stop_parking_alert()
        self._notif_scroll_timer.stop()
        self._chart_panel.shutdown()   # wait out any in-flight chart fetch
        # Don't call ticker.disconnect() on close — just let the daemon thread die
        for w in (self._cache_worker, self._scan_worker, self._bonus_worker):
            if w and w.isRunning():
                w.stop(); w.wait(3000)
        event.accept()


# =============================================================================
# ENTRY POINT
# =============================================================================
def main():
    import os
    from .config import LOG_FILE

    # 1. High-DPI scaling: Set PassThrough rounding policy before creating QApplication
    # This ensures fractional scaling (125%, 150%) on Windows laptops displays sharp fonts and borders.
    if hasattr(Qt, "HighDpiScaleFactorRoundingPolicy"):
        QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication(sys.argv)

    # 2. Force Fusion style engine across all platforms.
    # On Windows, PySide6 defaults to "windowsvista", which draws native 3D buttons,
    # headers, and scrollbars that conflict with custom stylesheets.
    # "Fusion" guarantees 100% pixel-perfect stylesheet fidelity on Windows, Mac, and Linux.
    app.setStyle("Fusion")

    app.setApplicationName("5YearHigh")
    app.setFont(QFont("Segoe UI", 10))

    # Startup asset checks
    missing_assets = []
    for asset in ["up_arrow.svg", "down_arrow.svg"]:
        if not os.path.exists(resource_path(asset)):
            missing_assets.append(asset)
    if missing_assets:
        logger.warning(f"Optional UI assets missing: {', '.join(missing_assets)}")

    # One copy at a time (also excludes the Finance Suite's 5YearHigh tab)
    from ..core import single_instance
    if not single_instance.acquire_or_explain(["5yearhigh"], "5YearHigh Pro"):
        sys.exit(1)

    win = MainWindow()
    win.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()