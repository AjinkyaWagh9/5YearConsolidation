"""
Consolidation — PySide6 Desktop User Interface (ui_main.py)
===========================================================
Main Window, Table Models, Control Panels, and Toast Notification System.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Dict, List, Optional, Any
import pandas as pd

from PySide6.QtCore import (
    Qt,
    QThread,
    Signal,
    QTimer,
    QPoint,
    QPropertyAnimation,
    QEasingCurve,
    QAbstractTableModel,
    QModelIndex,
    QSize,
    QRegularExpression,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QCursor,
    QPainter,
    QBrush,
    QPen,
    QRegularExpressionValidator,
)
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QComboBox,
    QLineEdit,
    QTableView,
    QHeaderView,
    QProgressBar,
    QFrame,
    QSplitter,
    QCheckBox,
    QMessageBox,
    QGraphicsOpacityEffect,
    QListWidget,
    QListWidgetItem,
    QDialog,
    QTextEdit,
)

from .config import (
    LOOKBACK_OPTIONS,
    DEFAULT_LOOKBACK_BARS,
    DROP_PCT_OPTIONS,
    DEFAULT_DROP_PCT,
    WINDOW_DAYS_OPTIONS,
    DEFAULT_WINDOW_DAYS,
    VOLUME_OPTIONS,
    DEFAULT_MIN_VOLUME,
    DEFAULT_MIN_TURNOVER,
    PRICE_OPTIONS,
    DEFAULT_MIN_PRICE,
    CORRIDOR_BAND_PCT,
    IN_RANGE_TOLERANCE,
    RECOVERY_GUARD_RATIO,
    PROXIMITY_ALERT_PCT,
    load_access_token,
    is_configured,
)
from .db import (
    init_db,
    load_all_historical_dfs,
    get_cached_symbols_count,
    get_meta,
    set_meta,
    get_cache_date_summary,
)
from .engine import evaluate_base_candidate, update_candidate_live
from .cache_builder import CacheBuilderWorker
from .ticker import ConsolidationTickerWorker, FallenGiantsTickerWorker
from .chart_panel import StockChartPanel

logger = logging.getLogger("consolidation.ui")

# ── Visual Color Tokens ─────────────────────────────────────────────────────
COLOR_BG_DARK = "#0F141C"
COLOR_BG_PANEL = "#161D27"
COLOR_BG_CARD = "#1E2634"
COLOR_BORDER = "#2B3545"
COLOR_TEXT_PRIMARY = "#F1F5F9"
COLOR_TEXT_SECONDARY = "#94A3B8"
COLOR_TEXT_MUTED = "#64748B"
COLOR_ACCENT_BLUE = "#3B82F6"
COLOR_ACCENT_HOVER = "#2563EB"
COLOR_GREEN = "#10B981"
COLOR_GREEN_BG = "#064E3B"
COLOR_RED = "#EF4444"
COLOR_RED_BG = "#7F1D1D"
COLOR_AMBER = "#F59E0B"
COLOR_PURPLE = "#8B5CF6"


# =============================================================================
# Turnover Input Parser
# =============================================================================

def parse_turnover_input(text: str) -> float:
    """
    Parses user input for 30D average daily turnover.
    Supports:
    - Suffixes: 'Cr', 'Crore', 'L', 'Lakh', 'k', 'M'
    - Indian and international commas: '1,00,00,000' or '10,000,000'
    - Currency symbols: '₹', 'Rs', '$'
    - Plain numbers: '5000000'
    - Empty or 0: returns 0.0 (disabled)
    """
    if not text:
        return 0.0
    s = text.strip().lower()
    for prefix in ["₹", "rs.", "rs", "$", "inr"]:
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
    s = s.replace(",", "")
    if not s:
        return 0.0

    multiplier = 1.0
    if s.endswith("crores") or s.endswith("crore") or s.endswith("cr"):
        multiplier = 10_000_000.0
        for suffix in ["crores", "crore", "cr"]:
            if s.endswith(suffix):
                s = s[:-len(suffix)].strip()
                break
    elif s.endswith("lakhs") or s.endswith("lakh") or s.endswith("lac") or s.endswith("l"):
        multiplier = 100_000.0
        for suffix in ["lakhs", "lakh", "lac", "l"]:
            if s.endswith(suffix):
                s = s[:-len(suffix)].strip()
                break
    elif s.endswith("m") or s.endswith("million"):
        multiplier = 1_000_000.0
        for suffix in ["million", "m"]:
            if s.endswith(suffix):
                s = s[:-len(suffix)].strip()
                break
    elif s.endswith("k") or s.endswith("thousand"):
        multiplier = 1_000.0
        for suffix in ["thousand", "k"]:
            if s.endswith(suffix):
                s = s[:-len(suffix)].strip()
                break

    try:
        val = float(s)
        return max(0.0, val * multiplier)
    except ValueError:
        return 0.0


# =============================================================================
# Background Screener Worker Thread
# =============================================================================

class KiteAuthWorker(QThread):
    """
    Authenticates with Zerodha Kite in background thread to prevent UI freezing.
    """
    auth_success = Signal(object, str)  # (kite, user_name)
    auth_failed = Signal(str)           # error_msg
    status_update = Signal(str)

    def __init__(self, token: str, parent=None):
        super().__init__(parent)
        self.token = token

    def run(self):
        try:
            from kiteconnect import KiteConnect
            from .config import KITE_API_KEY, save_access_token
            from .db import save_instruments, get_instrument_tokens, init_db

            kite = KiteConnect(api_key=KITE_API_KEY)
            kite.set_access_token(self.token)

            self.status_update.emit("Validating Kite access token...")
            user_name = "User"
            try:
                profile = kite.profile()
                user_name = profile.get("user_name", "User")
                user_id = profile.get("user_id", "")
                logger.info(f"Kite authenticated successfully as {user_name} ({user_id})")
            except Exception as pe:
                logger.warning(f"Profile check notice: {pe}")
                err_str = str(pe).lower()
                if "token" in err_str or "session" in err_str or "invalid" in err_str or "403" in err_str:
                    raise pe

            save_access_token(self.token)

            init_db()
            from .db import get_meta, set_meta
            from datetime import datetime
            today_str = datetime.now().strftime("%Y-%m-%d")
            last_sync = get_meta("last_instrument_sync_date")
            tokens_check = get_instrument_tokens(["RELIANCE", "TCS"], "NSE")
            if not tokens_check or last_sync != today_str:
                self.status_update.emit("Syncing NSE instrument tokens from Kite...")
                try:
                    nse_insts = kite.instruments("NSE")
                    if nse_insts:
                        save_instruments(nse_insts, "NSE")
                        set_meta("last_instrument_sync_date", today_str)
                        logger.info(f"Synced active NSE instrument tokens")
                except Exception as ie:
                    logger.warning(f"Instrument token sync notice: {ie}")

            self.auth_success.emit(kite, user_name)
        except Exception as e:
            self.auth_failed.emit(str(e))


class ScreenerScanWorker(QThread):
    """
    Evaluates all cached stocks in memory using the given quantitative parameters.
    Emits progress and results without blocking the UI thread.
    """
    progress = Signal(int, int)
    finished = Signal(list, float)  # candidates, duration
    error = Signal(str)

    def __init__(
        self,
        lookback_bars: int,
        drop_pct: float,
        window_days: int,
        min_turnover: float = 0.0,
        min_volume: int = 0,
        min_price: float = DEFAULT_MIN_PRICE,
        parent=None,
    ):
        super().__init__(parent)
        self.lookback_bars = lookback_bars
        self.drop_pct = drop_pct
        self.window_days = window_days
        self.min_turnover = min_turnover
        self.min_volume = min_volume
        self.min_price = min_price
        self._is_stopped = False

    def stop(self):
        self._is_stopped = True

    def run(self):
        t0 = time.monotonic()
        self.progress.emit(0, 0)
        dfs = load_all_historical_dfs("NSE")
        if self._is_stopped:
            return

        total = len(dfs)
        if total == 0:
            self.error.emit("No cached stocks found in database. Please click 'Update Cache' first.")
            return

        candidates = []
        done = 0

        for sym, df in dfs.items():
            if self._is_stopped:
                return

            done += 1
            if done % 50 == 0:
                self.progress.emit(done, total)

            try:
                res = evaluate_base_candidate(
                    df=df,
                    symbol=sym,
                    lookback_days=self.lookback_bars,
                    min_drop_pct=self.drop_pct,
                    base_window_days=self.window_days,
                    band_pct=CORRIDOR_BAND_PCT,
                    tolerance_pct=IN_RANGE_TOLERANCE,
                    min_avg_turnover=self.min_turnover,
                    min_avg_volume=self.min_volume,
                    min_price=self.min_price,
                    recovery_guard_ratio=RECOVERY_GUARD_RATIO,
                )
                if res is not None:
                    candidates.append(res)
            except Exception as e:
                logger.debug(f"Error screening {sym}: {e}")

        if self._is_stopped:
            return

        # Sort candidates by distance to Max C ascending by default
        candidates.sort(key=lambda x: x.get("To Max C %", x.get("To Peak %", 0.0)))
        dur = time.monotonic() - t0
        self.finished.emit(candidates, dur)


# =============================================================================
# Custom Sortable Table Model for Candidates
# =============================================================================

COLUMNS = [
    ("Symbol", "Symbol"),
    ("Peak (₹)", "Peak High"),
    ("Peak Date", "Peak Date"),
    ("CMP (₹)", "CMP"),
    ("Drop %", "Drop %"),
    ("Base Range", "Base Range"),
    ("Min C", "Min Close"),
    ("Max C", "Max Close"),
    ("In-Range %", "In-Range %"),
    ("To Max C", "To Max C %"),
    ("Avg Turn.", "30D Avg Turnover"),
    ("DMA Cross", "DMA 10 > 21"),
]


class CandidateTableModel(QAbstractTableModel):
    def __init__(self, data: List[Dict[str, Any]] = None, parent=None):
        super().__init__(parent)
        self._raw_data: List[Dict[str, Any]] = data or []
        self._filtered_data: List[Dict[str, Any]] = list(self._raw_data)
        self._sym_to_filtered_idx: Dict[str, int] = {
            item["Symbol"]: i for i, item in enumerate(self._filtered_data) if "Symbol" in item
        }
        self._flash_symbols: Dict[str, float] = {}  # symbol -> flash expiry timestamp

    def _rebuild_sym_map(self):
        self._sym_to_filtered_idx = {
            item["Symbol"]: i for i, item in enumerate(self._filtered_data) if "Symbol" in item
        }

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self._filtered_data)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(COLUMNS)

    def headerData(self, section: int, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal or orientation == 1:
            if role in (Qt.ItemDataRole.DisplayRole, 0):
                return COLUMNS[section][0]
            elif role in (Qt.ItemDataRole.ToolTipRole, 3):
                col_name, col_key = COLUMNS[section]
                if col_key == "Min Close":
                    return "Lowest Close Price on the Base Window"
                elif col_key == "Max Close":
                    return "Highest Close Price on the Base Window"
                elif col_key in ("To Max C %", "To Peak %"):
                    return "Distance of CMP to Base Window Max Close (Max C): ((Max Close - CMP) / CMP) * 100"
                elif col_key == "30D Avg Turnover":
                    return "30-Day Average Daily Turnover"
                return col_name
            elif role in (Qt.ItemDataRole.TextAlignmentRole, 7):
                return int(Qt.AlignmentFlag.AlignCenter)
            elif role in (Qt.ItemDataRole.SizeHintRole, 13):
                return QSize(100, 38)
            elif role in (Qt.ItemDataRole.FontRole, 6):
                font = QFont("SF Pro Text", 12)
                font.setBold(True)
                return font
        return None

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None

        row = index.row()
        col = index.column()
        item = self._filtered_data[row]
        key = COLUMNS[col][1]
        val = item.get(key, "")

        if role in (Qt.ItemDataRole.DisplayRole, 0):
            if key in ("Peak High", "CMP", "Min Close", "Max Close"):
                return f"₹{float(val):,.2f}"
            elif key in ("To Max C %", "To Peak %"):
                try:
                    fval = float(val)
                    if fval <= 0.0:
                        return "BUY 🟢"
                    return f"+{fval:.1f}%"
                except (ValueError, TypeError):
                    return str(val)
            elif key in ("Drop %", "To Breakout %"):
                return f"{float(val):+.1f}%" if key == "To Breakout %" else f"-{float(val):.1f}%"
            elif key == "In-Range %":
                return f"{float(val):.1f}%"
            elif key == "30D Avg Turnover":
                try:
                    v = float(val)
                    if v >= 10_000_000:
                        return f"₹{v / 10_000_000:.2f} Cr"
                    elif v >= 100_000:
                        return f"₹{v / 100_000:.2f} L"
                    elif v > 0:
                        return f"₹{v:,.0f}"
                    return "₹0"
                except (ValueError, TypeError):
                    return str(val)
            elif key == "30D Avg Vol":
                return f"{int(val):,}"
            return str(val)

        if role in (Qt.ItemDataRole.ToolTipRole, 3):
            if key == "30D Avg Turnover":
                try:
                    v = float(val)
                    vol = item.get("30D Avg Vol", 0)
                    return f"30D Avg Daily Turnover: ₹{v:,.2f}\n(30D Avg Vol: {int(vol):,} shares)"
                except (ValueError, TypeError):
                    return ""
            elif key == "Min Close":
                try:
                    return f"Lowest Close (Base Window): ₹{float(val):,.2f}"
                except (ValueError, TypeError):
                    return ""
            elif key == "Max Close":
                try:
                    return f"Highest Close (Base Window): ₹{float(val):,.2f}"
                except (ValueError, TypeError):
                    return ""
            elif key in ("To Max C %", "To Peak %"):
                try:
                    cmp_v = item.get("CMP", 0)
                    max_c_v = item.get("Max Close", 0)
                    fval = float(val)
                    if fval <= 0.0:
                        return f"BUY TRIGGER ACTIVATED!\nCMP ₹{float(cmp_v):,.2f} reached/exceeded Max Close ₹{float(max_c_v):,.2f}"
                    return f"Distance to Max Close: +{fval:.1f}%\n(CMP ₹{float(cmp_v):,.2f} → Max Close ₹{float(max_c_v):,.2f})"
                except (ValueError, TypeError):
                    return ""

        if role == Qt.ItemDataRole.TextAlignmentRole:
            if key == "Symbol":
                return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            if key in ("DMA 10 > 21", "Peak Date"):
                return Qt.AlignmentFlag.AlignCenter
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter

        if role == Qt.ItemDataRole.ForegroundRole:
            if key == "Symbol":
                return QColor(COLOR_TEXT_PRIMARY)
            elif key == "CMP":
                return QColor("#38BDF8")  # Sky blue
            elif key == "Drop %":
                return QColor(COLOR_RED)
            elif key in ("To Max C %", "To Peak %"):
                try:
                    if float(val) <= 0.0:
                        return QColor(COLOR_GREEN)
                except (ValueError, TypeError):
                    pass
                return QColor(COLOR_TEXT_PRIMARY)
            elif key == "To Breakout %":
                return QColor(COLOR_TEXT_PRIMARY)
            elif key == "In-Range %":
                return QColor(COLOR_TEXT_PRIMARY)
            return QColor(COLOR_TEXT_SECONDARY)

        if role == Qt.ItemDataRole.FontRole:
            font = QFont("SF Pro Text", 12)
            if key in ("Symbol", "CMP", "To Max C %", "To Peak %", "To Breakout %"):
                font.setBold(True)
            return font

        if role == Qt.ItemDataRole.BackgroundRole:
            sym = item.get("Symbol")
            now = time.monotonic()
            # Flash only the price cell on live tick rather than the entire row
            if key == "CMP" and sym in self._flash_symbols and now < self._flash_symbols[sym]:
                return QColor("#064E3B")
            if row % 2 == 1:
                return QColor("#121822")
            return QColor(COLOR_BG_PANEL)

        return None

    def update_live_ticks_batch(self, batch: List[tuple]):
        """Efficiently applies a batch of live ticks to table model in a single Qt notification."""
        if not batch:
            return

        min_row = len(self._filtered_data)
        max_row = -1
        now = time.monotonic()

        for symbol, cmp, drop_pct, to_breakout_pct, to_max_c_pct, stage in batch:
            idx = self._sym_to_filtered_idx.get(symbol)
            if idx is not None and 0 <= idx < len(self._filtered_data):
                row = self._filtered_data[idx]
                row["CMP"] = cmp
                row["Drop %"] = drop_pct
                row["To Breakout %"] = to_breakout_pct
                row["To Max C %"] = to_max_c_pct
                row["To Peak %"] = to_max_c_pct
                row["Stage"] = stage
                self._flash_symbols[symbol] = now + 0.4
                if idx < min_row:
                    min_row = idx
                if idx > max_row:
                    max_row = idx

        if max_row >= min_row:
            top_left = self.index(min_row, 3)
            bottom_right = self.index(max_row, len(COLUMNS) - 1)
            self.dataChanged.emit(top_left, bottom_right)

    def update_live_tick(self, symbol: str, cmp: float, drop_pct: float, to_breakout_pct: float, stage: str):
        """Update live candidate values for a single tick."""
        idx = self._sym_to_filtered_idx.get(symbol)
        if idx is not None and 0 <= idx < len(self._filtered_data):
            row = self._filtered_data[idx]
            row["CMP"] = cmp
            row["Drop %"] = drop_pct
            row["To Breakout %"] = to_breakout_pct
            max_c = float(row.get("Max Close", 0))
            if cmp > 0 and max_c > 0:
                pct_to_max_c = round(((max_c - cmp) / cmp) * 100.0, 1)
                row["To Max C %"] = pct_to_max_c
                row["To Peak %"] = pct_to_max_c
            row["Stage"] = stage
            self._flash_symbols[symbol] = time.monotonic() + 0.4
            top_left = self.index(idx, 3)
            bottom_right = self.index(idx, len(COLUMNS) - 1)
            self.dataChanged.emit(top_left, bottom_right)

    def set_data(self, data: List[Dict[str, Any]]):
        self.beginResetModel()
        self._raw_data = list(data)
        self._filtered_data = list(data)
        self._rebuild_sym_map()
        self.endResetModel()

    def filter_by_text_and_flags(self, query: str, bullish_only: bool, near_breakout_only: bool):
        self.beginResetModel()
        filtered = []
        q = query.strip().upper()
        for item in self._raw_data:
            sym = item.get("Symbol", "").upper()
            if q and q not in sym:
                continue
            if bullish_only and item.get("DMA 10 > 21") != "✅":
                continue
            if near_breakout_only and float(item.get("To Breakout %", 99.0)) > PROXIMITY_ALERT_PCT:
                continue
            filtered.append(item)
        self._filtered_data = filtered
        self._rebuild_sym_map()
        self.endResetModel()

    def get_candidate_by_row(self, row: int) -> Optional[Dict[str, Any]]:
        if 0 <= row < len(self._filtered_data):
            return dict(self._filtered_data[row])
        return None

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder):
        if column < 0 or column >= len(COLUMNS):
            return
        key = COLUMNS[column][1]
        self.beginResetModel()
        reverse = (order == Qt.SortOrder.DescendingOrder)

        def _sort_key(item):
            v = item.get(key, 0)
            if key in ("Peak High", "CMP", "Min Close", "Max Close", "Drop %", "In-Range %", "To Max C %", "To Peak %", "To Breakout %", "30D Avg Turnover", "30D Avg Vol"):
                try:
                    return float(v)
                except (ValueError, TypeError):
                    return 0.0
            return str(v)

        self._filtered_data.sort(key=_sort_key, reverse=reverse)
        self._rebuild_sym_map()
        self.endResetModel()



# =============================================================================

# =============================================================================
# Main Application Window
# =============================================================================

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Consolidation")
        self.resize(1420, 840)
        self.setMinimumSize(1080, 680)

        init_db()

        # Components & Workers
        self.scan_worker: Optional[ScreenerScanWorker] = None
        self.cache_worker: Optional[CacheBuilderWorker] = None
        self.ticker_worker: Optional[ConsolidationTickerWorker] = None
        self.auth_worker: Optional[KiteAuthWorker] = None
        self.kite_session = None

        self._active_candidates: List[Dict[str, Any]] = []
        self._alert_log: List[Dict[str, Any]] = []

        self._setup_styles()
        self._init_ui()
        self._init_ticker()
        self._check_initial_cache()

    def _setup_styles(self):
        self.setStyleSheet(f"""
            QMainWindow {{
                background-color: {COLOR_BG_DARK};
            }}
            QWidget {{
                color: {COLOR_TEXT_PRIMARY};
                font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            }}
            QFrame#topBar, QFrame#filterBar, QFrame#statusBar {{
                background-color: {COLOR_BG_PANEL};
                border: 1px solid {COLOR_BORDER};
                border-radius: 8px;
            }}
            QLabel {{
                font-size: 12px;
                color: {COLOR_TEXT_SECONDARY};
            }}
            QLabel#heading {{
                font-size: 16px;
                font-weight: bold;
                color: {COLOR_TEXT_PRIMARY};
            }}
            QComboBox {{
                background-color: {COLOR_BG_CARD};
                border: 1px solid {COLOR_BORDER};
                border-radius: 6px;
                padding: 4px 18px 4px 8px;
                font-size: 12px;
                color: {COLOR_TEXT_PRIMARY};
                height: 32px;
            }}
            QComboBox::drop-down {{
                border: none;
                width: 18px;
            }}
            QComboBox QAbstractItemView {{
                background-color: {COLOR_BG_CARD};
                border: 1px solid {COLOR_BORDER};
                selection-background-color: {COLOR_ACCENT_BLUE};
                selection-color: #FFFFFF;
                color: {COLOR_TEXT_PRIMARY};
            }}
            QLineEdit {{
                background-color: {COLOR_BG_CARD};
                border: 1px solid {COLOR_BORDER};
                border-radius: 6px;
                padding: 4px 8px;
                font-size: 12px;
                color: {COLOR_TEXT_PRIMARY};
                height: 32px;
            }}
            QLineEdit:focus {{
                border: 1px solid {COLOR_ACCENT_BLUE};
            }}
            QPushButton {{
                background-color: {COLOR_BG_CARD};
                border: 1px solid {COLOR_BORDER};
                border-radius: 6px;
                padding: 4px 12px;
                font-size: 12px;
                font-weight: 600;
                color: {COLOR_TEXT_PRIMARY};
                height: 32px;
            }}
            QPushButton:hover {{
                background-color: #283344;
                border-color: #3F4F66;
            }}
            QPushButton#primaryBtn {{
                background-color: {COLOR_ACCENT_BLUE};
                border: 1px solid #2563EB;
                color: #FFFFFF;
            }}
            QPushButton#primaryBtn:hover {{
                background-color: {COLOR_ACCENT_HOVER};
            }}
            QPushButton#successBtn {{
                background-color: #059669;
                border: 1px solid #047857;
                color: #FFFFFF;
            }}
            QPushButton#successBtn:hover {{
                background-color: #10B981;
            }}
            QPushButton#warnBtn {{
                background-color: #78350F;
                border: 1px solid #B45309;
                color: #FDE68A;
                padding: 3px 8px;
                font-size: 11px;
                font-weight: bold;
                border-radius: 4px;
                height: 24px;
            }}
            QPushButton#warnBtn:hover {{
                background-color: #92400E;
                border-color: #D97706;
            }}
            QTableView {{
                background-color: {COLOR_BG_PANEL};
                border: 1px solid {COLOR_BORDER};
                border-radius: 8px;
                gridline-color: #1F2734;
                selection-background-color: #1E3A8A;
                selection-color: #FFFFFF;
                outline: none;
            }}
            QHeaderView::section {{
                background-color: #1E2634;
                color: #F1F5F9;
                padding: 6px 8px;
                font-size: 12px;
                font-weight: bold;
                border: none;
                border-right: 1px solid #2B3545;
                border-bottom: 2px solid #3B82F6;
            }}
            QProgressBar {{
                border: 1px solid {COLOR_BORDER};
                border-radius: 4px;
                text-align: center;
                background-color: {COLOR_BG_CARD};
                color: {COLOR_TEXT_PRIMARY};
                font-size: 10px;
                height: 12px;
            }}
            QProgressBar::chunk {{
                background-color: {COLOR_ACCENT_BLUE};
                border-radius: 3px;
            }}
            QCheckBox {{
                font-size: 12px;
                color: {COLOR_TEXT_SECONDARY};
                spacing: 6px;
            }}
            QCheckBox::indicator {{
                width: 16px;
                height: 16px;
                border-radius: 4px;
                border: 1px solid {COLOR_BORDER};
                background: {COLOR_BG_CARD};
            }}
            QCheckBox::indicator:checked {{
                background: {COLOR_ACCENT_BLUE};
                border-color: {COLOR_ACCENT_BLUE};
            }}
        """)

    def _init_ui(self):
        central = QWidget(self)
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(16, 14, 16, 14)
        main_layout.setSpacing(10)

        # ── 1. Top Brand & Connection Bar ────────────────────────────────────
        top_bar = QFrame()
        top_bar.setObjectName("topBar")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(16, 10, 16, 10)
        top_layout.setSpacing(14)

        # Brand / Title
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        app_title = QLabel("CONSOLIDATION")
        app_title.setStyleSheet("font-size: 18px; font-weight: 800; color: #38BDF8; letter-spacing: 0.5px;")
        sub_title = QLabel("Corridor Consolidation Engine • Stage Screener")
        sub_title.setStyleSheet("font-size: 11px; color: #94A3B8;")
        title_box.addWidget(app_title)
        title_box.addWidget(sub_title)
        top_layout.addLayout(title_box)

        top_layout.addStretch()

        # Kite Access Token Input & Connect Button
        token_lbl = QLabel("Kite Token:")
        token_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #CBD5E1;")
        top_layout.addWidget(token_lbl)

        self.token_input = QLineEdit()
        self.token_input.setPlaceholderText("Paste daily Access Token...")
        self.token_input.setFixedWidth(240)
        self.token_input.setFixedHeight(32)
        self.token_input.setToolTip("Paste today's generated Zerodha Kite access token")
        self.token_input.returnPressed.connect(self.connect_kite_with_token)
        top_layout.addWidget(self.token_input)

        self.kite_connect_btn = QPushButton("⚡ Connect")
        self.kite_connect_btn.setObjectName("successBtn")
        self.kite_connect_btn.setFixedHeight(32)
        self.kite_connect_btn.setToolTip("Authenticate & start live WebSocket feed")
        self.kite_connect_btn.clicked.connect(self.connect_kite_with_token)
        top_layout.addWidget(self.kite_connect_btn)

        self.cache_btn = QPushButton("📥 Update Cache")
        self.cache_btn.setFixedHeight(32)
        self.cache_btn.setToolTip("Incrementally update historical daily candles up to today via Zerodha Kite API")
        self.cache_btn.clicked.connect(self.prompt_cache_update)
        top_layout.addWidget(self.cache_btn)

        self.alert_hist_btn = QPushButton("🔔 Alerts (0)")
        self.alert_hist_btn.setFixedHeight(32)
        self.alert_hist_btn.clicked.connect(self.show_alert_history)
        top_layout.addWidget(self.alert_hist_btn)

        main_layout.addWidget(top_bar)

        # ── 2. Dedicated Quantitative Filter Panel ───────────────────────────
        filter_panel = QFrame()
        filter_panel.setObjectName("filterBar")
        filter_layout = QHBoxLayout(filter_panel)
        filter_layout.setContentsMargins(14, 8, 14, 8)
        filter_layout.setSpacing(14)

        # Filter 1: Lookback
        f1_box = QHBoxLayout()
        f1_box.setSpacing(6)
        lbl_lookback = QLabel("Peak Lookback:")
        lbl_lookback.setStyleSheet("font-weight: 600; color: #CBD5E1;")
        self.lookback_cb = QComboBox()
        self.lookback_cb.setFixedWidth(180)
        self.lookback_cb.setFixedHeight(32)
        for label, bars in LOOKBACK_OPTIONS.items():
            self.lookback_cb.addItem(label, bars)
        self.lookback_cb.setCurrentIndex(2)  # Default 3 Years
        f1_box.addWidget(lbl_lookback)
        f1_box.addWidget(self.lookback_cb)
        filter_layout.addLayout(f1_box)

        # Filter 2: Drop %
        f2_box = QHBoxLayout()
        f2_box.setSpacing(6)
        lbl_drop = QLabel("Min Drop %:")
        lbl_drop.setStyleSheet("font-weight: 600; color: #CBD5E1;")
        self.drop_cb = QComboBox()
        self.drop_cb.setFixedWidth(80)
        self.drop_cb.setFixedHeight(32)
        self.drop_cb.setToolTip("Minimum peak-to-trough price drop percentage")
        for label, pct in DROP_PCT_OPTIONS.items():
            self.drop_cb.addItem(label, pct)
        self.drop_cb.setCurrentIndex(2)  # Default 50%
        f2_box.addWidget(lbl_drop)
        f2_box.addWidget(self.drop_cb)
        filter_layout.addLayout(f2_box)

        # Filter 3: Consolidation Window (Custom input box instead of dropdown, default 60)
        f3_box = QHBoxLayout()
        f3_box.setSpacing(6)
        lbl_window = QLabel("Base Window (Days):")
        lbl_window.setStyleSheet("font-weight: 600; color: #CBD5E1;")
        self.window_input = QLineEdit("60")
        self.window_input.setPlaceholderText("60")
        self.window_input.setFixedWidth(60)
        self.window_input.setFixedHeight(32)
        self.window_input.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.window_input.setValidator(QRegularExpressionValidator(QRegularExpression(r"^\d+$"), self))
        self.window_input.setToolTip("Base consolidation corridor window in trading days (e.g. 60).")
        self.window_input.returnPressed.connect(self.run_screener)
        f3_box.addWidget(lbl_window)
        f3_box.addWidget(self.window_input)
        filter_layout.addLayout(f3_box)

        # Filter 4: 30D Avg Turnover (Numeric input + Cr/Lakh dropdown, default 1 Cr)
        f4_box = QHBoxLayout()
        f4_box.setSpacing(4)
        lbl_turnover = QLabel("30D Avg Turnover:")
        lbl_turnover.setStyleSheet("font-weight: 600; color: #CBD5E1;")
        self.turnover_val_input = QLineEdit("1")
        self.turnover_val_input.setPlaceholderText("1")
        self.turnover_val_input.setFixedWidth(55)
        self.turnover_val_input.setFixedHeight(32)
        self.turnover_val_input.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.turnover_val_input.setValidator(QRegularExpressionValidator(QRegularExpression(r"^\d*\.?\d*$"), self))
        self.turnover_val_input.setToolTip("Enter numeric value for 30D average turnover (e.g. 1, 10, 50, 0.5). Enter 0 to disable.")
        self.turnover_val_input.returnPressed.connect(self.run_screener)

        self.turnover_unit_cb = QComboBox()
        self.turnover_unit_cb.setFixedWidth(75)
        self.turnover_unit_cb.setFixedHeight(32)
        self.turnover_unit_cb.addItem("Cr", 10_000_000.0)
        self.turnover_unit_cb.addItem("Lakh", 100_000.0)
        self.turnover_unit_cb.setCurrentIndex(0)  # Default 1 Cr
        self.turnover_unit_cb.setToolTip("Select turnover unit: Cr (₹1 Crore = 10,000,000) or Lakh (₹1 Lakh = 100,000)")

        # Alias for backward compatibility
        self.turnover_input = self.turnover_val_input

        f4_box.addWidget(lbl_turnover)
        f4_box.addWidget(self.turnover_val_input)
        f4_box.addWidget(self.turnover_unit_cb)
        filter_layout.addLayout(f4_box)

        # Filter 5: Min Price (Custom input box instead of dropdown, default ₹50)
        f5_box = QHBoxLayout()
        f5_box.setSpacing(6)
        lbl_price = QLabel("Min Price (₹):")
        lbl_price.setStyleSheet("font-weight: 600; color: #CBD5E1;")
        self.price_input = QLineEdit("50")
        self.price_input.setPlaceholderText("50")
        self.price_input.setFixedWidth(60)
        self.price_input.setFixedHeight(32)
        self.price_input.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.price_input.setValidator(QRegularExpressionValidator(QRegularExpression(r"^\d*\.?\d*$"), self))
        self.price_input.setToolTip("Minimum CMP floor price (e.g. 50). Enter 0 or leave blank to disable floor price filter.")
        self.price_input.returnPressed.connect(self.run_screener)

        f5_box.addWidget(lbl_price)
        f5_box.addWidget(self.price_input)
        filter_layout.addLayout(f5_box)

        # Scan Button (Compact 'Scan' button directly alongside filters)
        self.scan_btn = QPushButton("🔍 Scan")
        self.scan_btn.setObjectName("primaryBtn")
        self.scan_btn.setFixedWidth(85)
        self.scan_btn.setFixedHeight(32)
        self.scan_btn.clicked.connect(self.run_screener)
        filter_layout.addWidget(self.scan_btn)

        filter_layout.addStretch()

        main_layout.addWidget(filter_panel)

        # ── 3. Table Search & Quick Filter Bar ───────────────────────────────
        search_bar = QFrame()
        search_bar.setObjectName("searchBar")
        search_bar.setStyleSheet(f"""
            QFrame#searchBar {{
                background-color: {COLOR_BG_PANEL};
                border: 1px solid {COLOR_BORDER};
                border-radius: 6px;
            }}
        """)
        search_layout = QHBoxLayout(search_bar)
        search_layout.setContentsMargins(14, 6, 14, 6)
        search_layout.setSpacing(16)

        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Filter by Symbol (e.g. RELIANCE)...")
        self.search_box.setMinimumWidth(260)
        self.search_box.setFixedHeight(30)
        self.search_box.textChanged.connect(self._apply_table_filters)
        search_layout.addWidget(self.search_box)

        self.bullish_chk = QCheckBox("Bullish DMA (10 > 21) only")
        self.bullish_chk.stateChanged.connect(self._apply_table_filters)
        search_layout.addWidget(self.bullish_chk)

        self.near_breakout_chk = QCheckBox(f"Near Breakout (≤ {PROXIMITY_ALERT_PCT}%) only")
        self.near_breakout_chk.stateChanged.connect(self._apply_table_filters)
        search_layout.addWidget(self.near_breakout_chk)

        search_layout.addStretch()

        self.stats_label = QLabel("Database: 0 stocks | Candidates: 0")
        self.stats_label.setStyleSheet("color: #94A3B8; font-weight: 600; font-size: 12px;")
        search_layout.addWidget(self.stats_label)

        main_layout.addWidget(search_bar)

        # ── 4. Central Table View ────────────────────────────────────────────
        self.table_model = CandidateTableModel()
        self.table_view = QTableView()
        self.table_view.setModel(self.table_model)
        self.table_view.setSortingEnabled(True)
        self.table_view.setShowGrid(True)
        self.table_view.setAlternatingRowColors(True)
        self.table_view.verticalHeader().setVisible(False)
        self.table_view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)

        # Configure Horizontal Header
        hh = self.table_view.horizontalHeader()
        hh.setVisible(True)
        hh.setFixedHeight(38)
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setStretchLastSection(True)

        # Set specific column widths
        col_widths = [110, 105, 105, 105, 90, 150, 90, 90, 95, 105, 120, 95, 130]
        for col_idx, width in enumerate(col_widths):
            self.table_view.setColumnWidth(col_idx, width)

        # Connect row click to open interactive chart panel
        self.table_view.clicked.connect(self._on_table_row_clicked)

        # Central Splitter: Table on left, Slide-in Chart Panel on right
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self.table_view)

        self.chart_panel = StockChartPanel(parent=self)
        self.chart_panel.hide()
        self.chart_panel.close_requested.connect(self._close_chart_panel)
        self.splitter.addWidget(self.chart_panel)
        self.splitter.setCollapsible(0, False)
        self.splitter.setCollapsible(1, True)

        main_layout.addWidget(self.splitter, stretch=1)

        # ── 4. Bottom Status & Progress Bar ──────────────────────────────────
        status_bar = QFrame()
        status_bar.setObjectName("statusBar")
        status_layout = QHBoxLayout(status_bar)
        status_layout.setContentsMargins(14, 6, 14, 6)
        status_layout.setSpacing(12)

        self.status_ws = QLabel("● Offline (Kite Disconnected)")
        self.status_ws.setStyleSheet("color: #EF4444; font-weight: bold;")
        status_layout.addWidget(self.status_ws)

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        self.progress_bar.setMaximumWidth(300)
        status_layout.addWidget(self.progress_bar)

        self.status_msg = QLabel("Ready.")
        status_layout.addWidget(self.status_msg)

        status_layout.addStretch()

        # Failed Stocks Button (shows badge when downloads fail, clickable for detailed list)
        self.failed_stocks_btn = QPushButton("⚠️ 0 Failed")
        self.failed_stocks_btn.setObjectName("warnBtn")
        self.failed_stocks_btn.setVisible(False)
        self.failed_stocks_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.failed_stocks_btn.setToolTip("Click to inspect stocks that failed to download/update from Kite")
        self.failed_stocks_btn.clicked.connect(self.show_failed_stocks_dialog)
        status_layout.addWidget(self.failed_stocks_btn)

        self.cache_info_label = QLabel("📅 Cache: Loading...")
        self.cache_info_label.setStyleSheet("color: #CBD5E1; font-size: 11px; font-weight: 500;")
        status_layout.addWidget(self.cache_info_label)

        main_layout.addWidget(status_bar)

    def update_cache_footer_display(self):
        """Updates footer label with exact start date, end date, duration span, and sync timestamp."""
        summary = get_cache_date_summary()
        min_date = summary.get("min_date")
        max_date = summary.get("max_date")
        years = summary.get("years", 0.0)
        total_stocks = summary.get("total_stocks", 0)
        last_sync = get_meta("last_cache_update", "")

        if min_date and max_date:
            sync_info = f"Last Sync: {last_sync}" if last_sync else f"Up to: {max_date}"
            self.cache_info_label.setText(
                f"📅 Cache: {min_date} to {max_date} ({years} Yrs) | {sync_info}"
            )
            self.cache_info_label.setStyleSheet("color: #CBD5E1; font-size: 11px; font-weight: 500;")
            self.cache_info_label.setToolTip(
                f"Historical Data Cache Details:\n"
                f"• Start Date: {min_date}\n"
                f"• Latest Date: {max_date}\n"
                f"• Historical Span: {years} Years\n"
                f"• Cached Equities: {total_stocks:,} stocks\n"
                f"• Last API Sync: {last_sync if last_sync else 'Loaded from local parquet cache'}"
            )
        else:
            self.cache_info_label.setText("📅 Cache: No historical data (Click 'Update Cache')")
            self.cache_info_label.setStyleSheet("color: #F59E0B; font-size: 11px; font-weight: 500;")

        # Check for failed symbols in metadata
        try:
            failed_json = get_meta("last_failed_symbols", "[]")
            failed_list = json.loads(failed_json) if failed_json else []
            if failed_list:
                self.failed_stocks_btn.setText(f"⚠️ {len(failed_list)} Failed Downloads")
                self.failed_stocks_btn.setVisible(True)
            else:
                self.failed_stocks_btn.setVisible(False)
        except Exception:
            self.failed_stocks_btn.setVisible(False)

    def show_failed_stocks_dialog(self):
        """Shows dialog displaying stocks that failed to download during cache sync."""
        try:
            failed_json = get_meta("last_failed_symbols", "[]")
            failed_list = json.loads(failed_json) if failed_json else []
        except Exception:
            failed_list = []

        dialog = QDialog(self)
        dialog.setWindowTitle("Failed Stock Downloads Report")
        dialog.resize(520, 380)
        dialog.setStyleSheet(f"background-color: {COLOR_BG_DARK}; color: {COLOR_TEXT_PRIMARY};")

        dlg_layout = QVBoxLayout(dialog)
        dlg_layout.setContentsMargins(16, 16, 16, 16)
        dlg_layout.setSpacing(12)

        header = QLabel(f"⚠️ {len(failed_list)} Stocks Failed to Download")
        header.setStyleSheet("font-size: 14px; font-weight: bold; color: #F59E0B;")
        dlg_layout.addWidget(header)

        sub = QLabel("These symbols could not be fetched from Zerodha Kite (e.g. delisted, suspended, or missing token):")
        sub.setStyleSheet("font-size: 11px; color: #94A3B8;")
        sub.setWordWrap(True)
        dlg_layout.addWidget(sub)

        text_edit = QTextEdit()
        text_edit.setReadOnly(True)
        text_edit.setStyleSheet(f"""
            QTextEdit {{
                background-color: {COLOR_BG_PANEL};
                border: 1px solid {COLOR_BORDER};
                border-radius: 6px;
                padding: 8px;
                color: #F1F5F9;
                font-family: monospace;
                font-size: 12px;
            }}
        """)
        text_edit.setText(", ".join(failed_list) if failed_list else "No failed stocks recorded.")
        dlg_layout.addWidget(text_edit)

        btn_row = QHBoxLayout()
        btn_copy = QPushButton("📋 Copy Symbols")
        def _copy():
            clipboard = QApplication.clipboard()
            clipboard.setText(", ".join(failed_list))
            btn_copy.setText("✓ Copied!")
            QTimer.singleShot(1500, lambda: btn_copy.setText("📋 Copy Symbols"))
        btn_copy.clicked.connect(_copy)
        btn_row.addWidget(btn_copy)

        btn_row.addStretch()

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(dialog.close)
        btn_row.addWidget(btn_close)

        dlg_layout.addLayout(btn_row)
        dialog.exec()

    def _check_initial_cache(self):
        """Checks if cache has stocks, runs automatic initial scan if available."""
        count = get_cached_symbols_count("NSE")
        self.stats_label.setText(f"Database: {count:,} stocks cached | Candidates: 0")
        self.update_cache_footer_display()
        if count > 0:
            self.status_msg.setText(f"Loaded {count:,} cached stocks. Starting screening...")
            QTimer.singleShot(100, self.run_screener)
        else:
            self.status_msg.setText("No historical data found in cache. Please click 'Update Cache' to download.")

    # ── Kite Integration ────────────────────────────────────────────────────

    def _init_ticker(self):
        """Initializes Kite ticker worker and pre-populates today's saved token."""
        self.ticker_worker = ConsolidationTickerWorker(kite_session=self.kite_session, parent=self)
        self.ticker_worker.candidates_batch_updated.connect(self.table_model.update_live_ticks_batch)
        self.ticker_worker.candidates_batch_updated.connect(self._on_ticks_batch_for_chart)
        self.ticker_worker.candidate_updated.connect(self.table_model.update_live_tick)
        self.ticker_worker.visual_alert.connect(self.show_visual_alert)
        self.ticker_worker.status_changed.connect(self._on_ticker_status)

        # Pre-populate token input if saved token exists for today
        token = load_access_token()
        if token:
            self.token_input.setText(token)
            # Automatically connect in background using saved token
            QTimer.singleShot(400, self.connect_kite_with_token)

    def connect_kite_with_token(self):
        """Authenticates with the pasted daily access token in background to avoid UI freezing."""
        token = self.token_input.text().strip()
        if not token:
            QMessageBox.warning(
                self,
                "Access Token Required",
                "Please paste your daily generated Zerodha Kite access token into the input box.",
            )
            return

        if self.auth_worker and self.auth_worker.isRunning():
            return

        self.status_msg.setText("Connecting to Zerodha Kite...")
        self.kite_connect_btn.setEnabled(False)
        self.kite_connect_btn.setText("⏳ Connecting...")

        self.auth_worker = KiteAuthWorker(token, parent=self)
        self.auth_worker.status_update.connect(lambda msg: self.status_msg.setText(msg))
        self.auth_worker.auth_success.connect(self._on_kite_auth_success)
        self.auth_worker.auth_failed.connect(self._on_kite_auth_failed)
        self.auth_worker.start()

    def _on_kite_auth_success(self, kite, user_name: str):
        self.kite_session = kite
        self.ticker_worker.set_kite_session(kite)
        ok = self.ticker_worker.connect()
        if ok:
            if self._active_candidates:
                self.ticker_worker.subscribe_candidates(self._active_candidates)
            self.kite_connect_btn.setText("✅ Connected")
            self.kite_connect_btn.setStyleSheet("background-color: #059669; color: #FFFFFF;")
            self.status_msg.setText(f"Connected to Kite as {user_name}. Live streaming active.")
        else:
            self.kite_connect_btn.setText("⚡ Connect")
            self.kite_connect_btn.setStyleSheet("")
            self.status_msg.setText("WebSocket connection failed. Verify network.")
        self.kite_connect_btn.setEnabled(True)

    def _on_kite_auth_failed(self, error_msg: str):
        logger.warning(f"Kite authentication failed: {error_msg}")
        self.kite_connect_btn.setEnabled(True)
        self.kite_connect_btn.setText("⚡ Connect")
        self.kite_connect_btn.setStyleSheet("")
        self.status_msg.setText(f"Kite token error: {error_msg}")
        self.status_ws.setText("● Offline (Token Expired / Invalid)")
        self.status_ws.setStyleSheet("color: #EF4444; font-weight: bold;")

    def _on_ticker_status(self, message: str, color_key: str):
        color_map = {
            "green": COLOR_GREEN,
            "yellow": COLOR_AMBER,
            "red": COLOR_RED,
            "muted": COLOR_TEXT_MUTED,
        }
        c = color_map.get(color_key, COLOR_TEXT_SECONDARY)
        self.status_ws.setText(message)
        self.status_ws.setStyleSheet(f"color: {c}; font-weight: bold;")

    def get_min_turnover(self) -> float:
        """Calculates minimum 30D turnover in ₹ based on numeric input and unit dropdown (Cr/Lakh)."""
        if not hasattr(self, "turnover_val_input"):
            return DEFAULT_MIN_TURNOVER
        text = self.turnover_val_input.text().strip().replace(",", "")
        if not text:
            return 0.0
        try:
            val = float(text)
            if val <= 0:
                return 0.0
            mult = self.turnover_unit_cb.currentData() if hasattr(self, "turnover_unit_cb") else 10_000_000.0
            return val * (float(mult) if mult is not None else 10_000_000.0)
        except ValueError:
            return 0.0

    def get_min_price(self) -> float:
        """Calculates minimum floor price (₹ CMP) from custom input box."""
        if hasattr(self, "price_input"):
            text = self.price_input.text().strip().replace(",", "")
            if not text:
                return 0.0
            try:
                val = float(text)
                return max(0.0, val)
            except ValueError:
                return 0.0
        elif hasattr(self, "price_cb"):
            return self.price_cb.currentData() or 0.0
        return DEFAULT_MIN_PRICE

    def get_base_window_days(self) -> int:
        """Calculates base consolidation window in days from custom input box."""
        if hasattr(self, "window_input"):
            text = self.window_input.text().strip()
            try:
                val = int(text)
                return max(1, val)
            except ValueError:
                return DEFAULT_WINDOW_DAYS
        elif hasattr(self, "window_cb"):
            return self.window_cb.currentData() or DEFAULT_WINDOW_DAYS
        return DEFAULT_WINDOW_DAYS

    # ── Screener Execution ──────────────────────────────────────────────────

    def run_screener(self):
        """Runs the quantitative screener across cached stocks in background."""
        if self.scan_worker and self.scan_worker.isRunning():
            return

        lookback_bars = self.lookback_cb.currentData()
        drop_pct = self.drop_cb.currentData()
        window_days = self.get_base_window_days()
        min_turnover = self.get_min_turnover()
        min_price = self.get_min_price()

        self.scan_btn.setEnabled(False)
        self.scan_btn.setText("⏳ Scan...")
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.status_msg.setText("Screening candidates against quantitative corridors...")

        self.scan_worker = ScreenerScanWorker(
            lookback_bars=lookback_bars,
            drop_pct=drop_pct,
            window_days=window_days,
            min_turnover=min_turnover,
            min_price=min_price,
            parent=self,
        )
        self.scan_worker.progress.connect(self._on_scan_progress)
        self.scan_worker.finished.connect(self._on_scan_finished)
        self.scan_worker.error.connect(self._on_scan_error)
        self.scan_worker.start()

    def _on_scan_progress(self, done: int, total: int):
        if total == 0:
            self.progress_bar.setRange(0, 0)
            self.status_msg.setText("Loading cached stock data into memory...")
            return
        self.progress_bar.setRange(0, 100)
        pct = int((done / total) * 100)
        self.progress_bar.setValue(pct)
        self.status_msg.setText(f"Screening: {done}/{total} stocks ({pct}%)")

    def _on_scan_finished(self, candidates: List[Dict[str, Any]], duration: float):
        self.scan_btn.setEnabled(True)
        self.scan_btn.setText("🔍 Scan")
        self.progress_bar.setVisible(False)

        self._active_candidates = candidates
        self.table_model.set_data(candidates)
        self._apply_table_filters()

        total_cached = get_cached_symbols_count("NSE")
        near_count = sum(1 for c in candidates if float(c.get("To Breakout %", 99.0)) <= PROXIMITY_ALERT_PCT)

        self.stats_label.setText(
            f"Database: {total_cached:,} stocks | Candidates: {len(candidates):,} | Near Breakout: {near_count}"
        )
        self.status_msg.setText(f"Screening complete: {len(candidates)} candidates found in {duration:.2f}s")

        # Subscribe qualifying candidates to live Kite Ticker (Option A)
        if self.ticker_worker:
            self.ticker_worker.subscribe_candidates(candidates)

    def _on_scan_error(self, err: str):
        self.scan_btn.setEnabled(True)
        self.scan_btn.setText("🔍 Scan")
        self.progress_bar.setVisible(False)
        self.status_msg.setText(f"Error: {err}")
        QMessageBox.warning(self, "Screener Notice", err)

    def _apply_table_filters(self):
        """Applies text search, bullish DMA filter, and near-breakout filter to table view."""
        query = self.search_box.text()
        bullish_only = self.bullish_chk.isChecked()
        near_breakout_only = self.near_breakout_chk.isChecked()
        self.table_model.filter_by_text_and_flags(query, bullish_only, near_breakout_only)

    def _on_table_row_clicked(self, index: QModelIndex):
        """Opens and populates the chart panel with the clicked candidate's data."""
        if not index.isValid():
            return
        row = index.row()
        candidate = self.table_model.get_candidate_by_row(row)
        if candidate:
            try:
                base_window_days = int(self.window_combo.currentText().split()[0])
            except Exception:
                base_window_days = 60
            self.chart_panel.show()
            self.chart_panel.load_stock(candidate, base_window_days=base_window_days)
            total_w = self.splitter.width()
            if total_w > 900:
                self.splitter.setSizes([int(total_w * 0.58), int(total_w * 0.42)])
            else:
                self.splitter.setSizes([550, 450])

    def _close_chart_panel(self):
        """Hides the chart panel and returns full width to the screener table."""
        self.chart_panel.hide()

    def _on_ticks_batch_for_chart(self, batch: list):
        """Dispatches live price ticks to the visible chart panel if currently tracking that symbol."""
        if not hasattr(self, "chart_panel") or not self.chart_panel.isVisible():
            return
        current_sym = self.chart_panel._sym_lbl.text().strip()
        if not current_sym or current_sym == "—":
            return
        for symbol, cmp, drop_pct, to_breakout_pct, to_max_c_pct, stage in batch:
            if symbol == current_sym:
                self.chart_panel.update_live_price(cmp, drop_pct, to_breakout_pct, stage)
                break

    # ── Cache Update ────────────────────────────────────────────────────────

    def prompt_cache_update(self):
        token = load_access_token()
        if not self.kite_session and not token:
            QMessageBox.warning(
                self,
                "Zerodha Kite Login Required",
                "To update or build historical data, an active Zerodha Kite session is required.\n\n"
                "Please enter your access token in the 'Kite Token' box and click Connect first.",
            )
            return

        reply = QMessageBox.question(
            self,
            "Update Historical Cache via Zerodha Kite",
            "This will update historical daily candles for all NSE stocks using the Zerodha Kite API.\n"
            "Stocks with existing data will be incrementally updated up to today.\n\n"
            "Proceed with Kite cache update?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.start_cache_builder()

    def start_cache_builder(self):
        if self.cache_worker and self.cache_worker.isRunning():
            return

        self.cache_btn.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.status_msg.setText("Connecting to Zerodha Kite historical API...")

        self.cache_worker = CacheBuilderWorker(kite_session=self.kite_session, parent=self)
        self.cache_worker.progress.connect(self._on_cache_progress)
        self.cache_worker.finished.connect(self._on_cache_finished)
        self.cache_worker.error.connect(self._on_cache_error)
        self.cache_worker.start()

    def _on_cache_progress(self, done: int, total: int, symbol: str, updated: int, skipped: int):
        pct = int((done / total) * 100) if total > 0 else 0
        self.progress_bar.setValue(pct)
        self.status_msg.setText(
            f"Kite Cache Sync: {done}/{total} ({pct}%) [{symbol}] | {updated} updated, {skipped} up to date"
        )

    def _on_cache_finished(self, updated: int, skipped: int, failed: int, duration: float, failed_symbols: Optional[List[str]] = None):
        self.cache_btn.setEnabled(True)
        self.progress_bar.setVisible(False)
        mins = duration / 60.0

        if failed_symbols is None and hasattr(self, "cache_worker") and self.cache_worker:
            failed_symbols = getattr(self.cache_worker, "failed_symbols", [])

        if failed > 0 and failed_symbols:
            sample_failed = ", ".join(failed_symbols[:5])
            if len(failed_symbols) > 5:
                sample_failed += f" (+{len(failed_symbols)-5} more)"
            self.status_msg.setText(
                f"Kite Sync complete: {updated:,} updated, {skipped:,} up to date, {failed:,} failed ({sample_failed}) in {mins:.1f}m"
            )
        else:
            self.status_msg.setText(
                f"Kite Cache Sync complete: {updated:,} updated, {skipped:,} up to date in {mins:.1f}m"
            )

        self.update_cache_footer_display()
        self._check_initial_cache()

        if failed > 0 and failed_symbols:
            self.show_failed_stocks_dialog()

    def _on_cache_error(self, err: str):
        self.cache_btn.setEnabled(True)
        self.progress_bar.setVisible(False)
        self.status_msg.setText(f"Cache update error: {err}")
        QMessageBox.critical(self, "Cache Error", err)

    # ── Visual Alert System ─────────────────────────────────────────────────

    def show_visual_alert(self, alert_info: Dict[str, Any]):
        """Records alert in session log and updates header counter without intrusive floating popup banners."""
        self._alert_log.append({**alert_info, "time": time.strftime("%H:%M:%S")})
        self.alert_hist_btn.setText(f"🔔 Alerts ({len(self._alert_log)})")

    def show_alert_history(self):
        """Shows dialog with historical alerts triggered during this session."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Triggered Visual Alerts History")
        dialog.resize(500, 400)
        dialog.setStyleSheet(f"background-color: {COLOR_BG_DARK}; color: {COLOR_TEXT_PRIMARY};")

        layout = QVBoxLayout(dialog)
        list_widget = QListWidget()
        list_widget.setStyleSheet(f"""
            background-color: {COLOR_BG_PANEL};
            border: 1px solid {COLOR_BORDER};
            border-radius: 6px;
            padding: 8px;
        """)

        if not self._alert_log:
            item = QListWidgetItem("No alerts triggered in this session yet.")
            list_widget.addItem(item)
        else:
            for a in reversed(self._alert_log):
                item_text = f"[{a.get('time', '')}] {a.get('title', '')} — {a.get('message', '')}"
                item = QListWidgetItem(item_text)
                if a.get("type") in ("BREAKOUT", "BUY_TRIGGER"):
                    item.setForeground(QColor(COLOR_GREEN))
                else:
                    item.setForeground(QColor(COLOR_AMBER))
                list_widget.addItem(item)

        layout.addWidget(list_widget)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dialog.close)
        layout.addWidget(close_btn)
        dialog.exec()

    def closeEvent(self, event):
        """Ensures all background threads are cleanly stopped before exit."""
        try:
            if hasattr(self, "auth_worker") and self.auth_worker and self.auth_worker.isRunning():
                self.auth_worker.quit()
                self.auth_worker.wait(500)
        except Exception:
            pass

        try:
            if hasattr(self, "cache_worker") and self.cache_worker and self.cache_worker.isRunning():
                self.cache_worker.stop()
                self.cache_worker.wait(1000)
        except Exception:
            pass

        try:
            if hasattr(self, "scan_worker") and self.scan_worker and self.scan_worker.isRunning():
                self.scan_worker.stop()
                self.scan_worker.wait(1000)
        except Exception:
            pass

        try:
            if hasattr(self, "ticker_worker") and self.ticker_worker:
                if hasattr(self.ticker_worker, "stop"):
                    self.ticker_worker.stop()
                elif hasattr(self.ticker_worker, "disconnect"):
                    self.ticker_worker.disconnect()
        except Exception:
            pass

        try:
            if hasattr(self, "chart_panel") and self.chart_panel:
                self.chart_panel.shutdown()
        except Exception:
            pass

        event.accept()
