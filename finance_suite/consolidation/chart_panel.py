"""
Consolidation — Stock Detail Chart Panel (chart_panel.py)
==========================================================
Interactive slide-in chart panel for Consolidation screener.
Features:
- 100% local cache loading using data/Daily/*.parquet (instantaneous, zero API limits).
- Sleek dark aesthetic tailored to the application UI.
- Gradient area chart with directional color (emerald green / crimson).
- Screener overlays: Base Corridor (±20% band), Max Close (Buy Trigger), Peak High reference, and DMAs.
- Multi-timeframe selector: Base Window, 1M, 3M, 6M, 1Y, 3Y, 5Y.
- Interactive hover crosshair with date/price/volume/boundary tooltip.
- Key quantitative metrics grid.
- Real-time price sync with Kite ticker WebSocket updates.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple

import numpy as np
import pandas as pd
from PySide6.QtCore import Qt, QThread, Signal, QSize
from PySide6.QtGui import QCursor, QFont, QColor
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFrame,
    QButtonGroup,
    QSizePolicy,
    QScrollArea,
)

try:
    import matplotlib
    matplotlib.use("QtAgg")
    matplotlib.rcParams.update({
        "font.family": "sans-serif",
        "font.size": 8.0,
        "font.weight": "medium",
        "axes.unicode_minus": False,
    })
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
    import matplotlib.ticker as mticker
    import matplotlib.colors as mcolors
    from matplotlib.patches import Polygon as MplPolygon
    HAS_MPL = True
except ImportError:
    HAS_MPL = False

from .config import DAILY_DIR, DATA_DIR
from .db import load_all_historical_dfs

logger = logging.getLogger("consolidation.chart")

# ── Color Palette (Matches ui_main.py sleek dark theme) ──────────────────────
C = {
    "bg": "#0F141C",
    "surface": "#161D27",
    "card": "#1E2634",
    "border": "#2B3545",
    "accent": "#3B82F6",
    "accent_hover": "#2563EB",
    "green": "#10B981",
    "green_bg": "#064E3B",
    "red": "#EF4444",
    "red_bg": "#7F1D1D",
    "amber": "#F59E0B",
    "purple": "#8B5CF6",
    "cyan": "#06B6D4",
    "text": "#F1F5F9",
    "text_sec": "#94A3B8",
    "muted": "#64748B",
    "corridor_fill": "#1E3A8A",
    "corridor_line": "#60A5FA",
}

# (label, id, lookback_bars)
TIMEFRAMES: List[Tuple[str, str, int]] = [
    ("Base", "base", 0),   # dynamically determined by candidate's base_window_days
    ("1M", "1m", 22),
    ("3M", "3m", 65),
    ("6M", "6m", 130),
    ("1Y", "1y", 252),
    ("3Y", "3y", 756),
    ("5Y", "5y", 1260),
]


# =============================================================================
# BACKGROUND LOCAL DATA LOADER WORKER
# =============================================================================

class ChartDataLoaderWorker(QThread):
    """
    Loads OHLCV DataFrame from in-memory cache or local parquet files in a background thread.
    Prevents any UI stutter when switching symbols or long historical timeframes.
    """
    data_ready = Signal(object, str, dict, int)   # DataFrame, tf_label, candidate_info, req_id
    error = Signal(str, int)                      # error_msg, req_id

    def __init__(
        self,
        symbol: str,
        candidate_info: dict,
        tf_label: str,
        req_id: int,
        base_window_days: int = 60,
    ):
        super().__init__()
        self.symbol = symbol
        self.candidate_info = dict(candidate_info)
        self.tf_label = tf_label
        self.req_id = req_id
        self.base_window_days = base_window_days

    def run(self):
        try:
            clean_sym = self.symbol.replace(".NS", "").replace(".BO", "").strip().upper()
            df: Optional[pd.DataFrame] = None

            # 1. First check in-memory cached DataFrames if already populated
            try:
                from .db import _in_memory_dfs, _dfs_lock
                with _dfs_lock:
                    if _in_memory_dfs and clean_sym in _in_memory_dfs:
                        df = _in_memory_dfs[clean_sym].copy()
            except Exception as e:
                logger.debug(f"Could not fetch from in-memory cache: {e}")

            # 2. If not found in memory, load directly from local parquet file
            if df is None or df.empty:
                candidates_paths = [
                    DAILY_DIR / f"{clean_sym}_daily.parquet",
                    DAILY_DIR / f"{clean_sym}.parquet",
                    DATA_DIR / f"{clean_sym}_daily.parquet",
                    DATA_DIR / f"{clean_sym}.parquet",
                ]
                for p in candidates_paths:
                    if p.exists():
                        try:
                            df = pd.read_parquet(p)
                            df.columns = [c.capitalize() for c in df.columns]
                            if not isinstance(df.index, pd.DatetimeIndex):
                                dcol = "Date" if "Date" in df.columns else ("date" if "date" in df.columns else None)
                                if dcol:
                                    df[dcol] = pd.to_datetime(df[dcol])
                                    df.set_index(dcol, inplace=True)
                                else:
                                    df.index = pd.to_datetime(df.index)
                            break
                        except Exception as pe:
                            logger.debug(f"Error reading parquet {p}: {pe}")

            if df is None or df.empty:
                self.error.emit(f"No historical data found for {clean_sym}", self.req_id)
                return

            # Ensure column naming standard
            col_map = {c: c.capitalize() for c in df.columns}
            df.rename(columns=col_map, inplace=True)

            required = {"High", "Low", "Close"}
            if not required.issubset(set(df.columns)):
                self.error.emit(f"Missing required columns in dataset for {clean_sym}", self.req_id)
                return

            # Clean and ensure finite values
            for col in ["Open", "High", "Low", "Close", "Volume"]:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce")
            if "Open" not in df.columns:
                df["Open"] = df["Close"]
            if "Volume" not in df.columns:
                df["Volume"] = 0

            df = df.dropna(subset=["High", "Low", "Close"]).sort_index()

            if len(df) < 5:
                self.error.emit(f"Insufficient historical data ({len(df)} bars) for {clean_sym}", self.req_id)
                return

            # Determine number of bars to slice
            if self.tf_label == "Base":
                n_bars = max(10, self.base_window_days)
            else:
                tf_map = {t[0]: t[2] for t in TIMEFRAMES}
                n_bars = tf_map.get(self.tf_label, 130)

            sliced_df = df.iloc[-n_bars:].copy() if len(df) > n_bars else df.copy()

            # Calculate 10 DMA and 21 DMA if full df has enough history
            if len(df) >= 21:
                sliced_df["DMA10"] = df["Close"].rolling(10).mean().iloc[-len(sliced_df):]
                sliced_df["DMA21"] = df["Close"].rolling(21).mean().iloc[-len(sliced_df):]
            else:
                sliced_df["DMA10"] = np.nan
                sliced_df["DMA21"] = np.nan

            self.data_ready.emit(sliced_df, self.tf_label, self.candidate_info, self.req_id)

        except Exception as exc:
            logger.warning(f"ChartDataLoaderWorker exception for {self.symbol}: {exc}")
            self.error.emit(str(exc), self.req_id)


# =============================================================================
# TIMEFRAME BUTTON WIDGET
# =============================================================================

class TFButton(QPushButton):
    """Pill button for timeframe selection matching the sleek dark theme."""

    def __init__(self, label: str, parent=None):
        super().__init__(label, parent)
        self.setCheckable(True)
        self.setFixedSize(42, 26)
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self._refresh()
        self.toggled.connect(lambda _: self._refresh())

    def _refresh(self):
        if self.isChecked():
            self.setStyleSheet(
                f"QPushButton {{"
                f"  background: #1D4ED8;"
                f"  color: #FFFFFF;"
                f"  border: 1px solid #3B82F6;"
                f"  border-radius: 4px;"
                f"  font-weight: bold; font-size: 7.5pt;"
                f"}}"
            )
        else:
            self.setStyleSheet(
                f"QPushButton {{"
                f"  background: {C['card']};"
                f"  color: {C['text_sec']};"
                f"  border: 1px solid {C['border']};"
                f"  border-radius: 4px;"
                f"  font-size: 7.5pt;"
                f"}}"
                f"QPushButton:hover {{ background: #263143; color: {C['text']}; border-color: #3E4D64; }}"
            )


# =============================================================================
# STOCK DETAIL CHART PANEL
# =============================================================================

class StockChartPanel(QWidget):
    """
    Slide-in panel displaying an interactive gradient stock chart,
    consolidation corridor overlays, breakout targets, and real-time metrics.
    """

    close_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(460)
        self.setStyleSheet(
            f"background: {C['surface']};"
            f"border-left: 1px solid {C['border']};"
        )

        self._candidate_info: Optional[dict] = None
        self._worker: Optional[ChartDataLoaderWorker] = None
        self._retired_workers: List[ChartDataLoaderWorker] = []
        self._current_tf = "Base"
        self._req_seq = 0
        self._base_window_days = 60

        # Hover state
        self._chart_x = None
        self._chart_close = None
        self._chart_high = None
        self._chart_low = None
        self._chart_vol = None
        self._chart_idx = None
        self._chart_date_fmt = "%d %b %Y"
        self._hover_vline = None
        self._hover_dot = None
        self._hover_annot = None

        self._build_ui()

    # ── UI Construction ───────────────────────────────────────────────────────

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── 1. Unified Single Top Bar (Header + Price + Badges + Timeframes) ──
        top_bar = QWidget()
        top_bar.setFixedHeight(46)
        top_bar.setStyleSheet(
            f"background: {C['surface']};"
            f"border-bottom: 1px solid {C['border']};"
        )
        tbl = QHBoxLayout(top_bar)
        tbl.setContentsMargins(10, 0, 8, 0)
        tbl.setSpacing(6)

        # Symbol Label
        self._sym_lbl = QLabel("—")
        self._sym_lbl.setStyleSheet(
            f"color: {C['text']}; font-size: 12pt; font-weight: 800;"
            f"background: transparent;"
        )
        tbl.addWidget(self._sym_lbl)

        # CMP Price Label
        self._price_lbl = QLabel("—")
        self._price_lbl.setStyleSheet(
            f"color: #38BDF8; font-size: 13pt; font-weight: 800;"
            f"background: transparent;"
        )
        tbl.addWidget(self._price_lbl)

        # Drop % Badge
        self._chg_badge = QLabel("")
        self._chg_badge.setStyleSheet(
            f"background: {C['red_bg']}; color: {C['red']};"
            f"border: 1px solid rgba(239, 68, 68, 0.4); border-radius: 4px;"
            f"font-size: 7.5pt; font-weight: bold; padding: 2px 6px;"
        )
        tbl.addWidget(self._chg_badge)

        tbl.addStretch(1)

        # Timeframe Pill Buttons
        self._tf_group = QButtonGroup(self)
        self._tf_group.setExclusive(True)

        for label, _, _ in TIMEFRAMES:
            btn = TFButton(label)
            if label == self._current_tf:
                btn.setChecked(True)
            self._tf_group.addButton(btn)
            tbl.addWidget(btn)
            btn.clicked.connect(lambda _, lbl=label: self._switch_timeframe(lbl))

        # Peak / Breakout Reference info
        self._ref_lbl = QLabel("")
        self._ref_lbl.setStyleSheet(
            f"color: {C['text_sec']}; font-size: 7.5pt; background: transparent; padding-left: 2px;"
        )
        tbl.addWidget(self._ref_lbl)

        # Close Button
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(QCursor(Qt.PointingHandCursor))
        close_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {C['muted']};"
            f" border: none; font-size: 11pt; border-radius: 13px; }}"
            f"QPushButton:hover {{ background: {C['card']}; color: {C['text']}; }}"
        )
        close_btn.clicked.connect(self.close_requested)
        tbl.addWidget(close_btn)

        root.addWidget(top_bar)

        # ── 4. Matplotlib Chart Canvas ────────────────────────────────────────
        chart_container = QWidget()
        chart_container.setStyleSheet(f"background: {C['bg']};")
        chart_layout = QVBoxLayout(chart_container)
        chart_layout.setContentsMargins(0, 0, 0, 0)
        chart_layout.setSpacing(0)

        if HAS_MPL:
            self._fig = Figure(facecolor=C["bg"])
            # Tight margins to utilize maximum screen space along both X and Y axes
            self._fig.subplots_adjust(left=0.08, right=0.98, top=0.96, bottom=0.06)
            self._ax = self._fig.add_subplot(111)
            self._canvas = FigureCanvas(self._fig)
            self._canvas.setStyleSheet("background: transparent;")
            self._canvas.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            chart_layout.addWidget(self._canvas, stretch=1)

            self._canvas.mpl_connect("motion_notify_event", self._on_hover)
            self._canvas.mpl_connect("axes_leave_event", self._hide_hover)
            self._draw_placeholder("Click any candidate row to view consolidation chart")
        else:
            self._canvas = None
            placeholder = QLabel("📦 matplotlib not installed.\nPlease run: pip install matplotlib")
            placeholder.setAlignment(Qt.AlignCenter)
            placeholder.setStyleSheet(f"color: {C['muted']}; font-size: 9pt; background: {C['bg']};")
            chart_layout.addWidget(placeholder, stretch=1)

        self._loading_lbl = QLabel("⏳  Loading historical cache…")
        self._loading_lbl.setAlignment(Qt.AlignCenter)
        self._loading_lbl.setStyleSheet(f"color: {C['text_sec']}; font-size: 9pt; background: {C['bg']};")
        self._loading_lbl.hide()
        chart_layout.addWidget(self._loading_lbl)

        root.addWidget(chart_container, stretch=1)

        # Retain empty stats map for backwards-safe no-op updates
        self._stats: Dict[str, QLabel] = {}

    # ── Public API ────────────────────────────────────────────────────────────

    def load_stock(self, candidate_info: dict, base_window_days: int = 60):
        """
        Loads candidate metrics and triggers fast local cache fetching for chart rendering.
        """
        self._candidate_info = dict(candidate_info)
        self._base_window_days = base_window_days

        symbol = candidate_info.get("Symbol", "—")
        cmp_val = float(candidate_info.get("CMP", 0.0))
        peak_high = float(candidate_info.get("Peak High", 0.0))
        drop_pct = float(candidate_info.get("Drop %", 0.0))
        to_breakout = float(candidate_info.get("To Breakout %", 0.0))
        to_max_c = float(candidate_info.get("To Max C %", candidate_info.get("To Peak %", 0.0)))
        stage = str(candidate_info.get("Stage", "Consolidating"))

        self._sym_lbl.setText(symbol)
        self._price_lbl.setText(f"₹{cmp_val:,.2f}")

        # Change Badge
        self._chg_badge.setText(f"-{drop_pct:.1f}% vs Peak")
        self._ref_lbl.setText(f"Peak ₹{peak_high:,.0f}  ·  Breakout in {to_breakout:+.1f}%")

        # Static candidate stats from scan
        self._set_stat("peak_high", f"₹{peak_high:,.2f}")
        self._set_stat("drop_pct", f"-{drop_pct:.1f}%")
        self._set_stat("to_breakout_pct", f"{to_breakout:+.1f}%")
        self._set_stat("base_mean", f"₹{float(candidate_info.get('Base Mean', 0.0)):,.2f}")
        self._set_stat("base_low", f"₹{float(candidate_info.get('Base Low', 0.0)):,.2f}")
        self._set_stat("base_high", f"₹{float(candidate_info.get('Base High', 0.0)):,.2f}")
        self._set_stat("max_close", f"₹{float(candidate_info.get('Max Close', 0.0)):,.2f}")
        self._set_stat("in_range_pct", f"{float(candidate_info.get('In-Range %', 0.0)):.1f}%")

        dma_flag = candidate_info.get("DMA 10 > 21", "❌")
        self._set_stat("dma_status", f"{dma_flag} (10>{candidate_info.get('DMA 10', '—')})")

        # Fetch and render chart for currently active timeframe
        self._fetch_and_render(symbol, self._current_tf)

    def update_live_price(self, cmp_val: float, drop_pct: float, to_breakout_pct: float, stage: str):
        """
        Dynamically updates the displayed price and metrics when a live Kite tick arrives.
        """
        if not self._candidate_info:
            return

        self._candidate_info["CMP"] = cmp_val
        self._candidate_info["Drop %"] = drop_pct
        self._candidate_info["To Breakout %"] = to_breakout_pct
        self._candidate_info["Stage"] = stage

        self._price_lbl.setText(f"₹{cmp_val:,.2f}")
        self._chg_badge.setText(f"-{drop_pct:.1f}% vs Peak")
        self._set_stat("drop_pct", f"-{drop_pct:.1f}%")
        self._set_stat("to_breakout_pct", f"{to_breakout_pct:+.1f}%")

        # If chart is rendered, update the last price dot in real time
        if HAS_MPL and self._chart_close is not None and len(self._chart_close) > 0:
            self._chart_close[-1] = cmp_val
            if self._canvas:
                self._canvas.draw_idle()

    def shutdown(self):
        """Clean up background workers on window close."""
        workers = [w for w in ([self._worker] + self._retired_workers) if w is not None]
        for w in workers:
            try:
                if w.isRunning():
                    w.wait(2000)
            except RuntimeError:
                pass

    # ── Timeframe & Fetching ──────────────────────────────────────────────────

    def _switch_timeframe(self, tf_label: str):
        self._current_tf = tf_label
        if self._candidate_info:
            symbol = self._candidate_info.get("Symbol", "")
            if symbol:
                self._fetch_and_render(symbol, tf_label)

    def _fetch_and_render(self, symbol: str, tf_label: str):
        self._req_seq += 1
        req_id = self._req_seq

        if self._worker is not None:
            try:
                self._worker.data_ready.disconnect()
                self._worker.error.disconnect()
            except RuntimeError:
                pass
            if self._worker.isRunning():
                w = self._worker
                self._retired_workers.append(w)
                w.finished.connect(lambda w=w: self._retire_worker(w))
            self._worker = None

        self._show_loading(True)
        self._worker = ChartDataLoaderWorker(
            symbol=symbol,
            candidate_info=self._candidate_info or {},
            tf_label=tf_label,
            req_id=req_id,
            base_window_days=self._base_window_days,
        )
        self._worker.data_ready.connect(self._on_data_ready)
        self._worker.error.connect(self._on_data_error)
        self._worker.start()

    def _retire_worker(self, w):
        try:
            w.wait()
        except RuntimeError:
            pass
        if w in self._retired_workers:
            self._retired_workers.remove(w)

    def _on_data_ready(self, df: pd.DataFrame, tf_label: str, info: dict, req_id: int):
        if req_id != self._req_seq:
            return

        self._show_loading(False)

        # Update period stats
        if not df.empty:
            p_open = float(df["Open"].iloc[0])
            p_high = float(df["High"].max())
            p_low = float(df["Low"].min())
            self._set_stat("period_open", f"₹{p_open:,.2f}")
            self._set_stat("period_high", f"₹{p_high:,.2f}")
            self._set_stat("period_low", f"₹{p_low:,.2f}")

        if HAS_MPL:
            self._draw_chart(df, tf_label, info)

    def _on_data_error(self, err_msg: str, req_id: int):
        if req_id != self._req_seq:
            return
        self._show_loading(False)
        if HAS_MPL:
            self._draw_placeholder(f"Historical data unavailable\n{err_msg[:60]}")

    # ── Chart Drawing Engine ──────────────────────────────────────────────────

    def _draw_chart(self, df: pd.DataFrame, tf_label: str, info: dict):
        ax = self._ax
        ax.clear()
        self._fig.patch.set_facecolor(C["bg"])
        ax.set_facecolor(C["bg"])

        # Extract finite arrays
        df_valid = df.dropna(subset=["Close"]).copy()
        if len(df_valid) < 2:
            self._draw_placeholder("Insufficient data for this timeframe")
            return

        close = df_valid["Close"].values.astype(float)
        high = df_valid["High"].values.astype(float)
        low = df_valid["Low"].values.astype(float)
        vol = df_valid["Volume"].values.astype(float) if "Volume" in df_valid.columns else np.zeros_like(close)
        n = len(close)
        x = np.arange(n, dtype=float)

        # Determine price trajectory & gradient color
        is_up = close[-1] >= close[0]
        line_color = C["green"] if is_up else C["red"]
        rgb = mcolors.to_rgb(line_color)

        # Y Bounds calculation
        y_min = float(low.min())
        y_max = float(high.max())

        # Include corridor boundaries in Y bounds if available
        base_low = float(info.get("Base Low", 0.0))
        base_high = float(info.get("Base High", 0.0))
        peak_high = float(info.get("Peak High", 0.0))
        max_close = float(info.get("Max Close", 0.0))

        if base_low > 0:
            y_min = min(y_min, base_low * 0.99)
        if base_high > 0 and (tf_label in ("Base", "1M", "3M") or y_max >= base_high * 0.95):
            y_max = max(y_max, base_high * 1.01)
        if max_close > 0 and (tf_label in ("Base", "1M", "3M")):
            y_max = max(y_max, max_close * 1.01)
        if peak_high > 0 and tf_label in ("1Y", "3Y", "5Y"):
            y_max = max(y_max, peak_high * 1.01)

        span = max(y_max - y_min, y_max * 0.01)
        ypad = span * 0.03
        y_bot = max(0.0, y_min - ypad)
        y_top = y_max + ypad

        # ── 1. Consolidation Corridor Band (Shaded ±20% zone) ────────────────
        if base_low > 0 and base_high > 0 and y_bot <= base_low <= y_top:
            ax.axhspan(
                base_low,
                min(base_high, y_top),
                color="#1E3A8A",
                alpha=0.22,
                zorder=1,
                label="Base Corridor",
            )
            # Upper & Lower corridor borders
            ax.axhline(base_high, color=C["corridor_line"], linewidth=0.9, linestyle="--", alpha=0.85, zorder=3)
            ax.axhline(base_low, color=C["corridor_line"], linewidth=0.8, linestyle=":", alpha=0.6, zorder=3)

            # Labeled Boundary on right edge
            ax.text(
                0.97, base_high, f"Upper Base ₹{base_high:,.1f}",
                transform=ax.get_yaxis_transform(),
                color="#93C5FD", fontsize=7.5, va="bottom", ha="right", zorder=6,
                bbox=dict(boxstyle="round,pad=0.2", fc="#1E293B", ec="#3B82F6", lw=0.6, alpha=0.9)
            )

        # ── 2. Max Close Reference Line ──────────────────────────────────────
        if max_close > 0 and y_bot <= max_close <= y_top:
            ax.axhline(max_close, color=C["green"], linewidth=0.8, linestyle="-.", alpha=0.65, zorder=3)

        # ── 3. Peak High Reference Line (Shown in longer timeframes) ─────────
        if peak_high > 0 and tf_label in ("6M", "1Y", "3Y", "5Y") and y_bot <= peak_high <= y_top:
            ax.axhline(peak_high, color=C["accent"], linewidth=1.0, linestyle="--", alpha=0.8, zorder=3)
            ax.text(
                0.97, peak_high, f"Peak ₹{peak_high:,.1f}",
                transform=ax.get_yaxis_transform(),
                color="#60A5FA", fontsize=8, va="bottom", ha="right", zorder=6,
                bbox=dict(boxstyle="round,pad=0.2", fc="#1E293B", ec="#2563EB", lw=0.6, alpha=0.9)
            )

        # ── 4. Gradient Fill Area Under Price Curve ──────────────────────────
        grad = np.zeros((256, 1, 4), dtype=float)
        grad[:, :, :3] = rgb
        grad[:, :, 3] = np.linspace(0.35, 0.0, 256)[:, None]

        im = ax.imshow(
            grad, aspect="auto",
            extent=[x[0], x[-1], y_bot, y_top],
            origin="upper", zorder=2,
        )
        verts = [(x[0], y_bot)] + list(zip(x, close)) + [(x[-1], y_bot)]
        clip_poly = MplPolygon(verts, facecolor="none", edgecolor="none")
        ax.add_patch(clip_poly)
        im.set_clip_path(clip_poly)

        # ── 5. Moving Averages (10 DMA & 21 DMA) ──────────────────────────────
        if "DMA10" in df_valid.columns and not df_valid["DMA10"].isna().all():
            dma10 = df_valid["DMA10"].values
            valid_idx = np.where(~np.isnan(dma10))[0]
            if len(valid_idx) > 1:
                ax.plot(x[valid_idx], dma10[valid_idx], color=C["amber"], linewidth=1.1, linestyle=":", alpha=0.75, zorder=4)

        if "DMA21" in df_valid.columns and not df_valid["DMA21"].isna().all():
            dma21 = df_valid["DMA21"].values
            valid_idx = np.where(~np.isnan(dma21))[0]
            if len(valid_idx) > 1:
                ax.plot(x[valid_idx], dma21[valid_idx], color=C["purple"], linewidth=1.1, linestyle="--", alpha=0.75, zorder=4)

        # ── 6. Main Price Line & Dots ────────────────────────────────────────
        ax.plot(x, close, color=line_color, linewidth=1.9, zorder=5)
        ax.scatter([x[0]], [close[0]], color=line_color, s=18, zorder=6, linewidths=0, alpha=0.6)
        ax.scatter([x[-1]], [close[-1]], color=line_color, s=42, zorder=6, linewidths=0)

        # ── 7. Grid & Clean Spines ───────────────────────────────────────────
        ax.yaxis.grid(True, color=C["border"], linewidth=0.6, linestyle=":", zorder=0, alpha=0.7)
        ax.xaxis.grid(False)
        ax.set_axisbelow(True)

        for sp in ("top", "right"):
            ax.spines[sp].set_visible(False)
        ax.spines["left"].set_color(C["border"])
        ax.spines["left"].set_linewidth(0.6)
        ax.spines["bottom"].set_color(C["border"])
        ax.spines["bottom"].set_linewidth(0.6)

        # Y-Axis Formatting
        ax.tick_params(axis="y", colors=C["text_sec"], labelsize=8.0, length=0, pad=2)
        ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda v, _: f"₹{v:,.0f}"))
        ax.set_ylim(y_bot, y_top)

        # X-Axis Date Formatting
        idx = df_valid.index
        if tf_label in ("Base", "1M", "3M"):
            fmt = "%d %b"
        elif tf_label in ("6M", "1Y"):
            fmt = "%b '%y"
        else:
            fmt = "%Y"

        step = max(1, n // 5)
        ticks = list(range(0, n, step))
        labels = []
        for i in ticks:
            try:
                labels.append(idx[i].strftime(fmt))
            except Exception:
                labels.append("")

        ax.set_xticks(ticks)
        ax.set_xticklabels(labels, color=C["text_sec"], fontsize=7.5)
        ax.tick_params(axis="x", length=0, pad=2)
        ax.set_xlim(-0.5, n - 0.5)

        # ── 8. Interactive Hover Crosshair Setup ──────────────────────────────
        self._chart_x = x
        self._chart_close = close
        self._chart_high = high
        self._chart_low = low
        self._chart_vol = vol
        self._chart_idx = idx
        self._chart_date_fmt = "%d %b %Y"

        self._hover_vline = ax.axvline(x[0], color="#94A3B8", linewidth=0.8, linestyle="--", alpha=0.0, zorder=7)
        self._hover_dot, = ax.plot([x[0]], [close[0]], "o", color="#FFFFFF", markersize=5.5, alpha=0.0, zorder=8)
        self._hover_annot = ax.annotate(
            "", xy=(x[0], close[0]), xytext=(0, 14), textcoords="offset points",
            ha="center", fontsize=8.0, color=C["text"], alpha=0.0, zorder=9,
            bbox=dict(boxstyle="round,pad=0.35", fc=C["card"], ec=C["border"], lw=0.8),
        )

        self._canvas.draw()

    def _draw_placeholder(self, msg: str = "Click a candidate row to view chart"):
        if not HAS_MPL:
            return
        self._chart_close = None
        self._hover_vline = self._hover_dot = self._hover_annot = None
        ax = self._ax
        ax.clear()
        self._fig.patch.set_facecolor(C["bg"])
        ax.set_facecolor(C["bg"])
        for sp in ax.spines.values():
            sp.set_visible(False)
        ax.set_xticks([])
        ax.set_yticks([])
        ax.text(
            0.5, 0.5, msg,
            transform=ax.transAxes,
            ha="center", va="center",
            color=C["muted"], fontsize=9,
            alpha=0.75, linespacing=1.8,
        )
        self._canvas.draw()

    # ── Hover Crosshair Tracking ──────────────────────────────────────────────

    def _on_hover(self, event):
        if self._chart_close is None or self._hover_annot is None:
            return
        if event.inaxes is not self._ax or event.xdata is None:
            self._hide_hover()
            return

        x = self._chart_x
        close = self._chart_close
        high = self._chart_high
        low = self._chart_low
        vol = self._chart_vol
        idx = self._chart_idx

        i = int(round(event.xdata))
        i = max(0, min(len(close) - 1, i))

        px, py = x[i], close[i]
        hi, lo = high[i], low[i]
        vl = vol[i]

        try:
            date_str = idx[i].strftime(self._chart_date_fmt)
        except Exception:
            date_str = ""

        # Format volume
        if vl >= 10_000_000:
            vol_str = f"{vl / 10_000_000:.2f} Cr"
        elif vl >= 100_000:
            vol_str = f"{vl / 100_000:.1f} L"
        elif vl > 0:
            vol_str = f"{int(vl):,}"
        else:
            vol_str = "0"

        # Prevent tooltip from overflowing canvas edges
        n_total = len(close)
        if i > n_total * 0.65:
            self._hover_annot.set_ha("right")
            xt = -10
        elif i < n_total * 0.35:
            self._hover_annot.set_ha("left")
            xt = 10
        else:
            self._hover_annot.set_ha("center")
            xt = 0

        # Flip below if near the top of the axis
        y_lims = self._ax.get_ylim()
        yt = 12 if py < y_lims[0] + (y_lims[1] - y_lims[0]) * 0.75 else -55

        self._hover_vline.set_xdata([px, px])
        self._hover_vline.set_alpha(0.6)
        self._hover_dot.set_data([px], [py])
        self._hover_dot.set_alpha(1.0)
        self._hover_annot.xy = (px, py)
        self._hover_annot.set_position((xt, yt))
        self._hover_annot.set_text(
            f"Date: {date_str}\n"
            f"Close: ₹{py:,.2f}\n"
            f"High / Low: ₹{hi:,.2f} / ₹{lo:,.2f}\n"
            f"Vol: {vol_str}"
        )
        self._hover_annot.set_alpha(1.0)
        self._canvas.draw_idle()

    def _hide_hover(self, event=None):
        if self._hover_annot is None:
            return
        self._hover_vline.set_alpha(0.0)
        self._hover_dot.set_alpha(0.0)
        self._hover_annot.set_alpha(0.0)
        self._canvas.draw_idle()

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _set_stat(self, key: str, value: str):
        lbl = self._stats.get(key)
        if lbl:
            lbl.setText(value)

    def _show_loading(self, show: bool):
        if self._canvas is None:
            return
        if show:
            self._canvas.hide()
            self._loading_lbl.show()
        else:
            self._loading_lbl.hide()
            self._canvas.show()
