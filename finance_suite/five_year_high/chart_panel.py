"""
chart_panel.py — Stock detail chart panel for 5YearHigh Pro
============================================================
Click any row in the table to reveal a slide-in panel showing:
  • Google Finance-style gradient area chart
  • Timeframe selector: 1D / 1W / 1M / 3M / 6M / 1Y / 5Y
  • 5Y-High reference line (dashed accent colour)
  • Previous-close reference line (1D only)
  • Key stats grid: Open, High, Low, Prev Close, 52W High/Low, 5Y High, Diff %
"""

import logging
from datetime import datetime, timedelta
import numpy as np
import pandas as pd

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QButtonGroup, QSizePolicy, QScrollArea, QListWidget, QListWidgetItem, QStackedWidget
)

try:
    import matplotlib
    matplotlib.use("QtAgg")
    matplotlib.rcParams.update({
        "font.family":  "sans-serif",
        "font.size":    7.5,
        "font.weight":  "medium",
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

try:
    from tvDatafeed import TvDatafeed, Interval
except Exception:
    TvDatafeed = None
    Interval = None

try:
    from .news_fetcher import NewsFetchWorker, HAS_HTTPX
except ImportError:
    HAS_HTTPX = False
    NewsFetchWorker = None

from .db import get_cached_filings, get_tradingsymbols_for_scrip

logger = logging.getLogger("5yearhigh.chart")

# ── Colour palette (matches main.py vibrant light aesthetic)
C = {
    "bg":        "#E8EEF5",   # main background (cool slate, elegant contrast)
    "surface":   "#FFFFFF",   # topbar, header, sidebar base
    "card":      "#FFFFFF",   # cards, chart canvas, price strip
    "border":    "#CBD5E1",   # crisp slate borders
    "accent":    "#2563EB",   # vibrant electric cobalt
    "green":     "#059669",   # vibrant emerald green for up moves
    "yellow":    "#D97706",   # vibrant amber gold
    "red":       "#E11D48",   # vibrant rose / crimson for down moves
    "blue":      "#2563EB",   # vibrant cobalt blue
    "purple":    "#7C3AED",   # vibrant electric violet
    "text":      "#0F172A",   # deep crisp slate typography
    "muted":     "#64748B",   # slate muted text
}

# label, tv interval, tv bars
TIMEFRAMES = [
    ("1D",  "in_5_minute",  75),
    ("1W",  "in_30_minute", 130),
    ("1M",  "in_daily",     22),
    ("3M",  "in_daily",     65),
    ("6M",  "in_daily",     130),
    ("1Y",  "in_daily",     260),
    ("5Y",  "in_weekly",    260),
]

# label -> (yfinance period, yfinance interval)
YF_TIMEFRAME_MAP = {
    "1D": ("5d",  "5m"),
    "1W": ("5d",  "15m"),
    "1M": ("1mo", "1d"),
    "3M": ("3mo", "1d"),
    "6M": ("6mo", "1d"),
    "1Y": ("1y",  "1d"),
    "5Y": ("5y",  "1wk"),
}

# label -> (kite interval, days of history to request). Last-resort fallback
# using the app's already-authenticated Kite session (free with the Kite
# subscription, most reliable source for the exact NSE/BSE instruments tracked).
KITE_TIMEFRAME_MAP = {
    "1D": ("5minute",  5),
    "1W": ("15minute", 7),
    "1M": ("day",      32),
    "3M": ("day",      95),
    "6M": ("day",      190),
    "1Y": ("day",      370),
    "5Y": ("week",     1830),
}

_tv_client = None


# =============================================================================
# BACKGROUND FETCH WORKER
# =============================================================================
class ChartFetchWorker(QThread):
    """Fetches OHLCV history using tvDatafeed with seamless yfinance fallback."""

    data_ready = Signal(object, str, dict, int)   # DataFrame, tf_label, info, req_id
    error      = Signal(str, int)                 # message, req_id

    def __init__(self, symbol: str, exchange: str, tf_label: str, req_id: int, tv_5y_high=None, kite=None):
        super().__init__()
        self.symbol   = symbol
        self.exchange = exchange
        self.tf_label = tf_label
        self.req_id   = req_id
        self.tv_5y_high = tv_5y_high
        self.kite     = kite   # optional Kite session for the 3rd-tier fallback

    def _fetch_from_kite(self) -> pd.DataFrame | None:
        """Third-tier fallback: fetch OHLCV from the app's authenticated Kite
        session. Free (part of the Kite subscription) and the most reliable
        source for these exact NSE/BSE instruments, but only available when the
        user is logged in. Returns a DataFrame shaped like the yfinance path."""
        if self.kite is None:
            return None
        from .db import get_instrument_token
        token = get_instrument_token(self.symbol, self.exchange)
        if not token:
            return None

        interval, days_back = KITE_TIMEFRAME_MAP.get(self.tf_label, ("day", 32))
        now = datetime.now()
        from_date = now - timedelta(days=days_back)

        from ..core.ratelimit import KITE_HISTORICAL
        KITE_HISTORICAL.wait()
        records = self.kite.historical_data(
            instrument_token=token,
            from_date=from_date.strftime("%Y-%m-%d %H:%M:%S"),
            to_date=now.strftime("%Y-%m-%d %H:%M:%S"),
            interval=interval,
        )
        if not records:
            return None

        df = pd.DataFrame(records)
        if df.empty or "date" not in df.columns:
            return None

        df = df.set_index("date")
        df.columns = df.columns.str.lower()
        keep = [c for c in ("open", "high", "low", "close", "volume") if c in df.columns]
        df = df[keep]

        if df.index.tz is None:
            df.index = df.index.tz_localize("Asia/Kolkata")
        else:
            df.index = df.index.tz_convert("Asia/Kolkata")

        if self.tf_label == "1D" and not df.empty:
            latest_date = df.index[-1].date()
            df = df[df.index.date == latest_date]

        return df if not df.empty else None

    def _fetch_from_yf(self, ticker) -> pd.DataFrame | None:
        period, interval = YF_TIMEFRAME_MAP.get(self.tf_label, ("1mo", "1d"))
        df = ticker.history(period=period, interval=interval)
        if df is None or df.empty:
            return None

        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df.columns = df.columns.str.lower()

        if df.index.tz is None:
            df.index = df.index.tz_localize("Asia/Kolkata")
        else:
            df.index = df.index.tz_convert("Asia/Kolkata")

        if self.tf_label == "1D":
            latest_date = df.index[-1].date()
            df = df[df.index.date == latest_date]

        return df if (df is not None and not df.empty) else None

    def run(self):
        try:
            import yfinance as yf
            global _tv_client

            # Resolve ticker for yfinance (BSE numeric scrip codes -> tradingsymbol)
            yf_symbol = self.symbol
            if self.exchange == "BSE" and self.symbol.isdigit():
                try:
                    ts_map = get_tradingsymbols_for_scrip([self.symbol], exchange="BSE")
                    if self.symbol in ts_map:
                        yf_symbol = ts_map[self.symbol]
                except Exception:
                    pass

            suffix = ".NS" if self.exchange == "NSE" else ".BO"
            yf_sym = f"{yf_symbol}{suffix}"
            ticker = yf.Ticker(yf_sym)

            df = None

            # Attempt tvDatafeed if available, exchange is NSE, and symbol is not purely numeric
            if TvDatafeed is not None and self.exchange == "NSE" and not self.symbol.isdigit():
                try:
                    if _tv_client is None:
                        _tv_client = TvDatafeed()

                    tf_map = {t[0]: (t[1], t[2]) for t in TIMEFRAMES}
                    interval_str, n_bars = tf_map.get(self.tf_label, ("in_daily", 22))
                    interval_enum = getattr(Interval, interval_str)

                    df_tv = _tv_client.get_hist(self.symbol, exchange=self.exchange, interval=interval_enum, n_bars=n_bars)
                    if df_tv is not None and not df_tv.empty:
                        df_tv.columns = df_tv.columns.str.lower()
                        if df_tv.index.tz is None:
                            df_tv.index = df_tv.index.tz_localize("Asia/Kolkata")
                        else:
                            df_tv.index = df_tv.index.tz_convert("Asia/Kolkata")

                        if self.tf_label == "1D":
                            latest_date = df_tv.index[-1].date()
                            df_tv = df_tv[df_tv.index.date == latest_date]

                        if df_tv is not None and len(df_tv) >= 2:
                            df = df_tv
                except Exception as tv_exc:
                    logger.debug(f"tvDatafeed fetch failed for {self.symbol}, falling back to yfinance: {tv_exc}")

            # If tvDatafeed returned no data or failed, use yfinance
            if df is None or df.empty or len(df) < 2:
                try:
                    df = self._fetch_from_yf(ticker)
                except Exception as yf_exc:
                    logger.debug(f"yfinance fetch failed for {yf_sym}: {yf_exc}")

            # Third-tier fallback: if tvDatafeed and yfinance both came up empty,
            # try the app's Kite session (free, reliable for these instruments).
            if (df is None or df.empty or len(df) < 2) and self.kite is not None:
                try:
                    df = self._fetch_from_kite()
                except Exception as k_exc:
                    logger.debug(f"Kite fallback fetch failed for {self.symbol}: {k_exc}")

            if df is None or df.empty:
                self.error.emit(f"No data returned for {self.symbol}", self.req_id)
                return

            tv_5y_high = self.tv_5y_high
            if tv_5y_high is None:
                # 1. Try 5Y high from ticker 5Y history
                try:
                    df_5y = ticker.history(period="5y", interval="1wk")
                    if df_5y is not None and not df_5y.empty:
                        if isinstance(df_5y.columns, pd.MultiIndex):
                            df_5y.columns = df_5y.columns.get_level_values(0)
                        df_5y.columns = df_5y.columns.str.lower()
                        tv_5y_high = float(df_5y["high"].max())
                except Exception:
                    pass

                # 2. Try tvDatafeed as fallback for 5Y high if NSE
                if tv_5y_high is None and _tv_client is not None and self.exchange == "NSE":
                    try:
                        df_tv_5y = _tv_client.get_hist(self.symbol, exchange=self.exchange, interval=Interval.in_daily, n_bars=1300)
                        if df_tv_5y is not None and not df_tv_5y.empty:
                            df_tv_5y.columns = df_tv_5y.columns.str.lower()
                            tv_5y_high = float(df_tv_5y["high"].max())
                    except Exception:
                        pass

                # 3. Try Kite for the 5Y high as a last resort.
                if tv_5y_high is None and self.kite is not None:
                    try:
                        from .db import get_instrument_token
                        token = get_instrument_token(self.symbol, self.exchange)
                        if token:
                            now = datetime.now()
                            from ..core.ratelimit import KITE_HISTORICAL
                            KITE_HISTORICAL.wait()
                            recs = self.kite.historical_data(
                                instrument_token=token,
                                from_date=(now - timedelta(days=1830)).strftime("%Y-%m-%d"),
                                to_date=now.strftime("%Y-%m-%d"),
                                interval="week",
                            )
                            if recs:
                                tv_5y_high = max(float(r["high"]) for r in recs)
                    except Exception:
                        pass

            info = {"tv_5y_high": tv_5y_high}
            try:
                fi = ticker.fast_info
                info["prev_close"]   = getattr(fi, "previous_close", None)
                info["52wk_high"]    = getattr(fi, "year_high",       None)
                info["52wk_low"]     = getattr(fi, "year_low",        None)
                finite_df = df[np.isfinite(df["close"].values)]
                info["period_open"]  = float(finite_df["open"].iloc[0]) if not finite_df.empty else None
                info["period_high"]  = float(finite_df["high"].max()) if not finite_df.empty else None
                info["period_low"]   = float(finite_df["low"].min()) if not finite_df.empty else None

                vol_sum = np.nansum(df["volume"])
                info["total_vol"]    = int(vol_sum) if np.isfinite(vol_sum) else 0
            except Exception:
                pass

            self.data_ready.emit(df, self.tf_label, info, self.req_id)

        except Exception as exc:
            logger.warning(f"ChartFetchWorker error: {exc}")
            self.error.emit(str(exc), self.req_id)


# =============================================================================
# TIMEFRAME BUTTON
# =============================================================================
class TFBtn(QPushButton):
    def __init__(self, label: str, parent=None):
        super().__init__(label, parent)
        self.setCheckable(True)
        self.setFixedSize(46, 30)
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self._refresh()
        self.toggled.connect(lambda _: self._refresh())

    def _refresh(self):
        if self.isChecked():
            self.setStyleSheet(
                f"QPushButton {{"
                f"  background: #EFF6FF;"
                f"  color: {C['accent']};"
                f"  border: 1px solid #93C5FD;"
                f"  border-radius: 6px;"
                f"  font-weight: bold; font-size: 8.5pt;"
                f"}}"
            )
        else:
            self.setStyleSheet(
                f"QPushButton {{"
                f"  background: #D8E1EC;"
                f"  color: #334155;"
                f"  border: 1px solid #BAC7D5;"
                f"  border-radius: 6px;"
                f"  font-size: 8.5pt;"
                f"}}"
                f"QPushButton:hover {{ background: #CAD5E2; color: {C['text']}; }}"
            )


# =============================================================================
# CHART PANEL
# =============================================================================
class StockChartPanel(QWidget):
    """
    Right-side panel that slides in when a stock row is clicked.
    Shows a gradient area chart + key metrics inspired by Google Finance.
    """

    close_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(440)
        self.setStyleSheet(
            f"background: {C['surface']};"
            f"border-left: 1px solid {C['border']};"
        )
        self._row        = None
        self._worker     = None
        self._retired    = []     # in-flight workers kept alive until they finish
        self._current_tf = "1D"
        self._req_seq    = 0      # bumped per fetch; only the latest may render

        self._news_worker   = None
        self._news_retired  = []   # same retire pattern as self._retired
        self._news_req_seq  = 0

        # Hover crosshair state — set on each successful draw, cleared on
        # placeholder/error so the hover handler can safely no-op.
        self._chart_x        = None
        self._chart_close    = None
        self._chart_idx      = None
        self._chart_date_fmt = None
        self._hover_vline    = None
        self._hover_dot      = None
        self._hover_annot    = None
        self._tv_5y_high     = None
        self._kite           = None   # set via set_kite_session for 3rd-tier fallback

        self._build()

    def set_kite_session(self, kite):
        """Provide the authenticated Kite session used as the last-resort chart
        data source when tvDatafeed and yfinance both fail."""
        self._kite = kite

    # ── Build UI ─────────────────────────────────────────────────────────────
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Header: exchange badge + symbol + close button ─────────────────
        hdr = QWidget()
        hdr.setFixedHeight(52)
        hdr.setStyleSheet(
            f"background: {C['surface']};"
            f"border-bottom: 1px solid {C['border']};"
        )
        hl = QHBoxLayout(hdr); hl.setContentsMargins(14, 0, 10, 0); hl.setSpacing(8)

        self._exch_badge = QLabel("NSE")
        self._exch_badge.setStyleSheet(
            f"color: {C['blue']}; background: #EFF6FF;"
            f"border: 1px solid #BFDBFE; border-radius: 4px;"
            f"font-size: 7.5pt; font-weight: bold; padding: 2px 8px;"
        )
        hl.addWidget(self._exch_badge)

        self._sym_lbl = QLabel("—")
        self._sym_lbl.setStyleSheet(
            f"color: {C['text']}; font-size: 12pt; font-weight: bold;"
            f" background: transparent;"
        )
        hl.addWidget(self._sym_lbl)
        hl.addStretch()

        close_btn = QPushButton("✕")
        close_btn.setFixedSize(30, 30)
        close_btn.setCursor(QCursor(Qt.PointingHandCursor))
        close_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {C['muted']};"
            f" border: none; font-size: 11pt; border-radius: 15px; }}"
            f"QPushButton:hover {{ background: {C['border']}; color: {C['text']}; }}"
        )
        close_btn.clicked.connect(self.close_requested)
        hl.addWidget(close_btn)
        root.addWidget(hdr)

        # ── Company sub-title ─────────────────────────────────────────────
        self._company_lbl = QLabel("")
        self._company_lbl.setWordWrap(True)
        self._company_lbl.setStyleSheet(
            f"color: {C['muted']}; font-size: 8pt;"
            f"background: {C['surface']};"
            f"padding: 0 14px 7px 14px;"
            f"border-bottom: 1px solid {C['border']};"
        )
        root.addWidget(self._company_lbl)

        # ── Price strip ───────────────────────────────────────────────────
        price_w = QWidget()
        price_w.setFixedHeight(72)
        price_w.setStyleSheet(f"background: {C['card']}; border-bottom: 1px solid {C['border']};")
        pl = QHBoxLayout(price_w); pl.setContentsMargins(14, 8, 14, 8); pl.setSpacing(10)

        self._price_lbl = QLabel("—")
        self._price_lbl.setStyleSheet(
            f"color: {C['text']}; font-size: 22pt; font-weight: bold;"
            f" background: transparent;"
        )
        pl.addWidget(self._price_lbl)

        self._chg_badge = QLabel("")
        self._chg_badge.setStyleSheet(
            f"background: rgba(21,128,61,0.10); color: {C['green']};"
            f"border-radius: 5px; font-size: 8pt; font-weight: bold; padding: 4px 9px;"
        )
        pl.addWidget(self._chg_badge)

        self._ref_lbl = QLabel("")
        self._ref_lbl.setStyleSheet(
            f"color: {C['muted']}; font-size: 7.5pt; background: transparent;"
        )
        pl.addWidget(self._ref_lbl)
        pl.addStretch()
        root.addWidget(price_w)

        # ── Main Tabs ─────────────────────────────────────────────────────
        tab_bar = QWidget()
        tab_bar.setFixedHeight(40)
        tab_bar.setStyleSheet(
            f"background: {C['surface']};"
            f"border-bottom: 1px solid {C['border']};"
        )
        tab_l = QHBoxLayout(tab_bar); tab_l.setContentsMargins(14, 0, 14, 0); tab_l.setSpacing(10)
        
        self._main_tabs = QButtonGroup(self)
        self._main_tabs.setExclusive(True)
        
        self._tab_chart = TFBtn("Chart")
        self._tab_chart.setChecked(True)
        self._main_tabs.addButton(self._tab_chart)
        tab_l.addWidget(self._tab_chart)
        
        self._tab_news = TFBtn("News")
        self._main_tabs.addButton(self._tab_news)
        tab_l.addWidget(self._tab_news)
        
        tab_l.addStretch()
        root.addWidget(tab_bar)

        self._stack = QStackedWidget()
        root.addWidget(self._stack, stretch=1)
        
        self._tab_chart.clicked.connect(lambda: self._stack.setCurrentIndex(0))
        self._tab_news.clicked.connect(lambda: self._stack.setCurrentIndex(1))

        # ── Page 0: Chart ─────────────────────────────────────────────────
        chart_page = QWidget()
        chart_page.setStyleSheet("background: transparent;")
        chart_layout = QVBoxLayout(chart_page)
        chart_layout.setContentsMargins(0, 0, 0, 0)
        chart_layout.setSpacing(0)

        # ── Timeframe pill buttons ────────────────────────────────────────
        tf_bar = QWidget()
        tf_bar.setFixedHeight(40)
        tf_bar.setStyleSheet(
            f"background: {C['surface']};"
            f"border-bottom: 1px solid {C['border']};"
        )
        tfl = QHBoxLayout(tf_bar); tfl.setContentsMargins(10, 0, 10, 0); tfl.setSpacing(2)

        self._tf_group = QButtonGroup(self)
        self._tf_group.setExclusive(True)
        for label, _, _ in TIMEFRAMES:
            btn = TFBtn(label)
            if label == self._current_tf:
                btn.setChecked(True)
            self._tf_group.addButton(btn)
            tfl.addWidget(btn)
            btn.clicked.connect(lambda _, lbl=label: self._switch_tf(lbl))
        tfl.addStretch()
        chart_layout.addWidget(tf_bar)

        # ── Chart canvas (or fallback) ────────────────────────────────────
        if HAS_MPL:
            self._fig = Figure(facecolor=C["card"])
            self._fig.subplots_adjust(left=0.13, right=0.93, top=0.93, bottom=0.13)
            self._ax  = self._fig.add_subplot(111)
            self._canvas = FigureCanvas(self._fig)
            self._canvas.setStyleSheet("background: transparent;")
            self._canvas.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            chart_layout.addWidget(self._canvas, stretch=1)
            self._canvas.mpl_connect("motion_notify_event", self._on_hover)
            self._canvas.mpl_connect("axes_leave_event", self._hide_hover)
            self._draw_placeholder()
        else:
            self._canvas = None
            placeholder = QLabel(
                "📦  matplotlib not installed\n\n"
                "Run:  pip install matplotlib"
            )
            placeholder.setAlignment(Qt.AlignCenter)
            placeholder.setStyleSheet(
                f"color: {C['muted']}; font-size: 7.5pt; background: {C['card']};"
            )
            chart_layout.addWidget(placeholder, stretch=1)

        self._loading_lbl = QLabel("⏳   Loading chart…")
        self._loading_lbl.setAlignment(Qt.AlignCenter)
        self._loading_lbl.setStyleSheet(
            f"color: {C['muted']}; font-size: 7.5pt; background: {C['card']};"
        )
        self._loading_lbl.hide()
        chart_layout.addWidget(self._loading_lbl)

        # ── Stats grid ────────────────────────────────────────────────────
        sg_frame = QFrame()
        sg_frame.setFrameShape(QFrame.NoFrame)
        sg_frame.setStyleSheet(
            f"QFrame {{ background: {C['surface']}; border-top: 1px solid {C['border']}; }}"
        )
        sg_frame.setFixedHeight(110)
        sg = QHBoxLayout(sg_frame); sg.setContentsMargins(14, 8, 14, 8); sg.setSpacing(0)

        stat_cols = [
            [("Open",    "period_open"),
              ("High",    "period_high"),
              ("Low",     "period_low"),
              ("Prev Cl", "prev_close")],
            [("52W ↑",  "52wk_high"),
              ("52W ↓",  "52wk_low"),
              ("Period High", "5y_high"),
              ("vs High", "diff_pct")],
        ]
        self._stats: dict[str, QLabel] = {}
        for col_def in stat_cols:
            col_w = QWidget(); col_w.setStyleSheet("background: transparent;")
            cl = QVBoxLayout(col_w); cl.setContentsMargins(0, 0, 0, 0); cl.setSpacing(2)
            for lbl_text, key in col_def:
                rw = QWidget(); rw.setStyleSheet("background: transparent;")
                rl = QHBoxLayout(rw); rl.setContentsMargins(0, 0, 0, 0); rl.setSpacing(0)
                k_lbl = QLabel(lbl_text)
                k_lbl.setFixedWidth(64)
                k_lbl.setStyleSheet(
                    f"color: {C['muted']}; font-size: 7pt; font-weight: 600; background: transparent;"
                )
                v_lbl = QLabel("—")
                v_lbl.setStyleSheet(
                    f"color: {C['text']}; font-size: 7.5pt; font-weight: bold;"
                    f" background: transparent;"
                )
                rl.addWidget(k_lbl); rl.addWidget(v_lbl)
                cl.addWidget(rw)
                self._stats[key] = v_lbl
            sg.addWidget(col_w, stretch=1)
        chart_layout.addWidget(sg_frame)
        self._stack.addWidget(chart_page)

        # ── Page 1: News ──────────────────────────────────────────────────
        news_page = QWidget()
        news_page.setStyleSheet("background: transparent;")
        nl = QVBoxLayout(news_page); nl.setContentsMargins(14, 14, 14, 14); nl.setSpacing(8)
        
        nh_lay = QHBoxLayout(); nh_lay.setContentsMargins(0, 0, 0, 0)
        n_lbl = QLabel("📢 Corporate Events & Filings")
        n_lbl.setStyleSheet(f"color: {C['text']}; font-size: 9pt; font-weight: bold; background: transparent;")
        nh_lay.addWidget(n_lbl)
        
        self._news_stale_lbl = QLabel("")
        self._news_stale_lbl.setStyleSheet(f"color: {C['yellow']}; font-size: 6.5pt; background: transparent;")
        self._news_stale_lbl.hide()
        nh_lay.addWidget(self._news_stale_lbl)
        nh_lay.addStretch()
        nl.addLayout(nh_lay)
        
        self._news_loading_lbl = QLabel("⏳ Loading news…")
        self._news_loading_lbl.setStyleSheet(f"color: {C['muted']}; font-size: 7.5pt; background: transparent;")
        self._news_loading_lbl.hide()
        nl.addWidget(self._news_loading_lbl)
        
        self._news_error_lbl = QLabel("⚠️ Could not fetch news")
        self._news_error_lbl.setStyleSheet(f"color: {C['red']}; font-size: 7.5pt; background: transparent;")
        self._news_error_lbl.hide()
        nl.addWidget(self._news_error_lbl)
        
        self._news_list = QListWidget()
        self._news_list.setSelectionMode(QListWidget.NoSelection)
        self._news_list.setStyleSheet(
            f"QListWidget {{ background: transparent; border: none; outline: none; }}"
            f"QListWidget::item {{ padding: 4px 0; border-bottom: 1px solid {C['border']}; }}"
        )
        nl.addWidget(self._news_list, stretch=1)
        
        self._news_more_lbl = QLabel("Show all…")
        self._news_more_lbl.setStyleSheet(f"color: {C['blue']}; font-size: 7pt; background: transparent;")
        self._news_more_lbl.setCursor(QCursor(Qt.PointingHandCursor))
        self._news_more_lbl.hide()
        nl.addWidget(self._news_more_lbl)
        
        if not HAS_HTTPX:
            hint = QLabel("Install httpx for live news")
            hint.setStyleSheet(f"color: {C['muted']}; font-size: 7pt; font-style: italic; background: transparent;")
            nl.addWidget(hint)
            
        self._stack.addWidget(news_page)

    # ── Public API ────────────────────────────────────────────────────────────
    def load_stock(self, row: dict):
        """Called when the user clicks a table row."""
        self._stack.setCurrentIndex(0)
        self._tab_chart.setChecked(True)
        
        self._row = row
        self._tv_5y_high = None   # reset cached 5Y high for the newly loaded stock
        symbol  = row["symbol"]
        company = row.get("company", symbol)
        exch    = row["exchange"]
        cmp     = row["cmp"]
        high_5y = row.get("high_5y", 0)
        diff    = row.get("diff_pct", 0)

        # Exchange badge
        ec = C["blue"] if exch == "NSE" else C["purple"]
        ebg = "#EFF6FF" if exch == "NSE" else "#FAF5FF"
        ebrd = "#BFDBFE" if exch == "NSE" else "#E9D5FF"
        self._exch_badge.setText(exch)
        self._exch_badge.setStyleSheet(
            f"color: {ec}; background: {ebg};"
            f"border: 1px solid {ebrd}; border-radius: 4px;"
            f"font-size: 7.5pt; font-weight: bold; padding: 2px 8px;"
        )
        self._sym_lbl.setText(symbol)
        self._company_lbl.setText(company)
        self._price_lbl.setText(f"₹{cmp:,.2f}")

        # Change badge
        is_up = diff >= 0
        sgn   = "▲" if is_up else "▼"
        bc    = C["green"] if is_up else C["red"]
        bbg   = "#ECFDF5" if is_up else "#FFE4E6"
        bbrd  = "#A7F3D0" if is_up else "#FDA4AF"
        self._chg_badge.setText(f"{sgn} {abs(diff):.2f}%  vs Period High")
        self._chg_badge.setStyleSheet(
            f"background: {bbg}; color: {bc};"
            f"border: 1px solid {bbrd};"
            f"border-radius: 6px; font-size: 8pt; font-weight: bold; padding: 3px 9px;"
        )
        self._ref_lbl.setText(f"Period High  ₹{high_5y:,.2f}")

        # Static stats
        self._set_stat("5y_high", f"₹{high_5y:,.2f}")
        diff_c = C["green"] if is_up else C["red"]
        self._stats["diff_pct"].setText(f"{diff:+.2f}%")
        self._stats["diff_pct"].setStyleSheet(
            f"color: {diff_c}; font-size: 7.5pt; font-weight: bold; background: transparent;"
        )
        for k in ("period_open", "period_high", "period_low",
                  "prev_close", "52wk_high", "52wk_low"):
            self._set_stat(k, "—")

        self._fetch(symbol, exch, self._current_tf)
        self._fetch_news(symbol, exch)

    def _fetch_news(self, symbol: str, exchange: str):
        self._news_req_seq += 1
        req_id = self._news_req_seq
        
        if self._news_worker is not None:
            try:
                self._news_worker.news_ready.disconnect()
                self._news_worker.error.disconnect()
            except RuntimeError:
                pass
            if self._news_worker.isRunning():
                w = self._news_worker
                self._news_retired.append(w)
                w.finished.connect(lambda w=w: self._retire_news_worker(w))
            self._news_worker = None
            
        self._news_list.clear()
        self._news_error_lbl.hide()
        self._news_more_lbl.hide()
        self._news_stale_lbl.hide()
        self._news_loading_lbl.show()
        
        filings, is_stale = get_cached_filings(symbol, exchange)
        if filings:
            self._on_news_ready(filings, req_id, is_stale)
            
        if NewsFetchWorker is None or not HAS_HTTPX:
            self._news_loading_lbl.hide()
            return
            
        self._news_worker = NewsFetchWorker(symbol, exchange, req_id)
        self._news_worker.news_ready.connect(self._on_news_ready)
        self._news_worker.error.connect(self._on_news_error)
        self._news_worker.start()

    def _on_news_ready(self, filings: list, req_id: int, is_stale: bool = False):
        if req_id != self._news_req_seq:
            return
        self._news_loading_lbl.hide()
        self._news_list.clear()
        
        if not filings:
            item = QListWidgetItem("No recent events found")
            item.setForeground(Qt.gray)
            self._news_list.addItem(item)
            return
            
        for f in filings[:10]:
            cat = f.get("category", "")
            title = f.get("title", "").title()
            date = f.get("announcement_date", "").split(" ")[0]
            link = f.get("link", "")
            
            title_html = f"<span style='color:{C['text']};'>{title}</span>"
            if link:
                title_html = f"<a href='{link}' style='color:{C['blue']}; text-decoration: underline;'>{title} (PDF)</a>"
            
            lbl = QLabel(f"<span style='color:{C['muted']}; font-size: 11pt;'>{date}</span> &nbsp; "
                         f"<span style='color:{C['purple']}; font-size: 11pt;'>[{cat}]</span> <br/> "
                         f"<span style='font-size: 13pt; line-height: 1.4;'>{title_html}</span>")
            lbl.setWordWrap(True)
            lbl.setOpenExternalLinks(True)
            lbl.setStyleSheet("background: transparent;")
            lbl.setContentsMargins(0, 8, 0, 8)
            
            # Allow label to calculate height based on width
            lbl.adjustSize()
            
            item = QListWidgetItem()
            self._news_list.addItem(item)
            # Give item a hint so it doesn't collapse
            item.setSizeHint(lbl.sizeHint())
            self._news_list.setItemWidget(item, lbl)
            
        if len(filings) > 10:
            self._news_more_lbl.show()
            
        if is_stale:
            try:
                newest = max(f["fetched_at"] for f in filings)
                from datetime import datetime
                newest_dt = datetime.strptime(newest, "%Y-%m-%d %H:%M:%S")
                days = (datetime.now() - newest_dt).days
                self._news_stale_lbl.setText(f"(cached · last updated {days} days ago)")
                self._news_stale_lbl.show()
            except Exception:
                pass
        else:
            self._news_stale_lbl.hide()

    def _on_news_error(self, msg: str, req_id: int):
        if req_id != self._news_req_seq:
            return
        self._news_loading_lbl.hide()
        if self._news_list.count() == 0:
            self._news_error_lbl.setText(f"⚠️ Could not fetch news: {msg[:50]}")
            self._news_error_lbl.show()
            
    def _retire_news_worker(self, w):
        try:
            w.wait()
        except RuntimeError:
            pass
        if w in self._news_retired:
            self._news_retired.remove(w)

    def shutdown(self):
        """Wait for any in-flight fetch workers to finish so no running QThread
        is destroyed on app close (which would abort the process). Call from
        the main window's closeEvent."""
        workers = [w for w in ([self._worker] + self._retired) if w is not None]
        news_workers = [w for w in ([self._news_worker] + self._news_retired) if w is not None]
        for w in workers + news_workers:
            try:
                if w.isRunning():
                    w.wait(5000)
            except RuntimeError:
                pass

    # ── Internal ──────────────────────────────────────────────────────────────
    def _switch_tf(self, label: str):
        self._current_tf = label
        if self._row:
            self._fetch(self._row["symbol"], self._row["exchange"], label)

    def _fetch(self, symbol: str, exchange: str, tf: str):
        """Retire any in-flight worker (without blocking the UI), then start a
        fresh one.

        ChartFetchWorker.run() does a blocking yfinance call, so quit()/wait()
        cannot stop it — wait() merely times out. Dropping a still-running
        QThread makes Qt abort the whole app with "QThread: Destroyed while
        thread is still running". Instead we disconnect the old worker so its
        result is ignored, and keep a reference to it until it emits finished()
        so it is never destroyed mid-run.

        Correctness no longer depends on that disconnect succeeding: every fetch
        bumps self._req_seq, and _on_data/_on_error ignore any result whose
        req_id is stale. Even a cross-thread signal already queued before the
        disconnect (which disconnect does NOT cancel) is dropped on arrival.
        """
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
                self._retired.append(w)
                w.finished.connect(lambda w=w: self._retire_worker(w))
            self._worker = None

        self._show_loading(True)
        self._worker = ChartFetchWorker(symbol, exchange, tf, req_id, self._tv_5y_high, self._kite)
        self._worker.data_ready.connect(self._on_data)
        self._worker.error.connect(self._on_error)
        self._worker.start()

    def _retire_worker(self, w):
        """finished() fires just before the underlying OS thread fully exits.
        wait() here blocks briefly (near-instant, since finished already fired)
        to close that race before dropping the last Python reference."""
        try:
            w.wait()
        except RuntimeError:
            pass
        if w in self._retired:
            self._retired.remove(w)

    def _on_data(self, df, tf: str, info: dict, req_id: int):
        if req_id != self._req_seq:
            return   # result for a stock the user already switched away from
        self._show_loading(False)
        
        if info.get("tv_5y_high") is not None:
            self._tv_5y_high = info["tv_5y_high"]
            self._set_stat("5y_high", f"₹{self._tv_5y_high:,.2f}")
            self._ref_lbl.setText(f"5Y High  ₹{self._tv_5y_high:,.2f}")

        def _fmt(v):
            if v is None: return "—"
            return f"₹{v:,.2f}"

        self._set_stat("period_open", _fmt(info.get("period_open")))
        self._set_stat("period_high", _fmt(info.get("period_high")))
        self._set_stat("period_low",  _fmt(info.get("period_low")))
        self._set_stat("prev_close",  _fmt(info.get("prev_close")))
        self._set_stat("52wk_high",   _fmt(info.get("52wk_high")))
        self._set_stat("52wk_low",    _fmt(info.get("52wk_low")))

        if HAS_MPL:
            self._draw_chart(df, tf, info)

    def _on_error(self, msg: str, req_id: int):
        if req_id != self._req_seq:
            return   # error for a stock the user already switched away from
        self._show_loading(False)
        if HAS_MPL:
            self._draw_placeholder(f"Data unavailable\n{msg[:55]}")

    # ── Chart rendering ───────────────────────────────────────────────────────
    def _draw_chart(self, df, tf: str, info: dict):
        ax = self._ax
        ax.clear()
        self._fig.patch.set_facecolor(C["card"])
        ax.set_facecolor(C["card"])

        # yfinance returns NaN bars for halted/illiquid stocks, gaps, and the
        # current incomplete intraday bar. A single NaN propagates through
        # close.min()/max() into the axis limits and crashes imshow with
        # "Axis limits cannot be NaN or Inf", so drop non-finite rows first.
        df    = df[np.isfinite(df["close"].values)]
        close = df["close"].values.astype(float)
        n     = len(close)
        if n < 2:
            self._draw_placeholder("Insufficient data for this period")
            return

        x = np.arange(n, dtype=float)

        # Direction & colours
        is_up    = close[-1] >= close[0]
        line_col = C["green"] if is_up else C["red"]
        rgb      = mcolors.to_rgb(line_col)

        # Y bounds with padding
        y_min = close.min()
        y_max = close.max()
        span  = max(y_max - y_min, y_max * 0.005)
        ypad  = span * 0.10

        # ── Gradient fill (imshow + polygon clip) ─────────────────────────
        grad = np.zeros((256, 1, 4), dtype=float)
        grad[:, :, :3] = rgb
        grad[:, :, 3]  = np.linspace(0.28, 0.0, 256)[:, None]

        y_bot = y_min - ypad
        y_top = y_max + ypad * 2.5
        if not (np.isfinite(y_bot) and np.isfinite(y_top) and y_top > y_bot):
            self._draw_placeholder("Insufficient data for this period")
            return
        im = ax.imshow(
            grad, aspect="auto",
            extent=[x[0], x[-1], y_bot, y_top],
            origin="upper", zorder=2,
        )
        verts = ([(x[0], y_bot)]
                 + list(zip(x, close))
                 + [(x[-1], y_bot)])
        clip_poly = MplPolygon(verts, facecolor="none", edgecolor="none")
        ax.add_patch(clip_poly)
        im.set_clip_path(clip_poly)

        # ── Price line ────────────────────────────────────────────────────
        ax.plot(x, close, color=line_col, linewidth=1.8, zorder=4)

        # ── Start/end price dots ────────────────────────────────────────────
        ax.scatter([x[0]], [close[0]],
                   color=line_col, s=16, zorder=5, linewidths=0, alpha=0.55)
        ax.scatter([x[-1]], [close[-1]],
                   color=line_col, s=38, zorder=5, linewidths=0)

        # ── 5Y High reference line ────────────────────────────────────────
        # Label is pinned to the axes' right edge (x in axes-fraction, y in
        # data coords) via the blended transform, so it always renders inside
        # the visible plot instead of hanging past it and getting clipped by
        # the panel border.
        if self._row:
            h5y = self._tv_5y_high if getattr(self, "_tv_5y_high", None) else self._row.get("high_5y", 0)
            if h5y and y_bot <= h5y <= y_top:
                ax.axhline(h5y, color=C["accent"], linewidth=0.9,
                           linestyle="--", zorder=3, alpha=0.8)
                ax.text(0.985, h5y, f"5Y ₹{h5y:,.0f}",
                        transform=ax.get_yaxis_transform(),
                        color=C["accent"], fontsize=8, va="bottom",
                        ha="right", zorder=5)

        # ── Previous-close reference (1D only) ────────────────────────────
        if tf == "1D" and info.get("prev_close"):
            pc = info["prev_close"]
            if y_bot <= pc <= y_top:
                ax.axhline(pc, color=C["muted"], linewidth=0.7,
                           linestyle=":", zorder=3, alpha=0.5)
                ax.text(0.015, pc, f"Prev ₹{pc:,.0f}",
                        transform=ax.get_yaxis_transform(),
                        color=C["muted"], fontsize=7.5, va="bottom",
                        ha="left", zorder=5)

        # ── Grid & spines ─────────────────────────────────────────────────
        ax.yaxis.grid(True, color="#E2E8F0", linewidth=0.8, zorder=0, alpha=1.0)
        ax.set_axisbelow(True)
        for sp in ("top", "right"):
            ax.spines[sp].set_visible(False)
        ax.spines["left"].set_color(C["border"]); ax.spines["left"].set_linewidth(0.5)
        ax.spines["bottom"].set_color(C["border"]); ax.spines["bottom"].set_linewidth(0.5)

        # ── Y-axis ────────────────────────────────────────────────────────
        ax.tick_params(axis="y", colors=C["muted"], labelsize=8.5,
                       length=0, pad=4)
        ax.yaxis.set_major_formatter(
            mticker.FuncFormatter(lambda v, _: f"₹{v:,.0f}")
        )
        ax.set_ylim(y_bot, y_top)

        # ── X-axis date labels ────────────────────────────────────────────
        if tf == "1D":
            fmt = "%H:%M"
        elif tf in ("1W", "1M"):
            fmt = "%d %b"
        else:
            fmt = "%b'%y"

        idx  = df.index
        step = max(1, n // 5)
        ticks  = list(range(0, n, step))
        labels = []
        for i in ticks:
            try:
                labels.append(idx[i].strftime(fmt))
            except Exception:
                labels.append("")

        ax.set_xticks(ticks)
        ax.set_xticklabels(labels, color=C["muted"], fontsize=8)
        ax.tick_params(axis="x", length=0, pad=4)
        ax.set_xlim(-0.5, n - 0.5)

        # ── Hover crosshair (created hidden; ax.clear() wipes it on redraw,
        # so it's recreated every time fresh data is drawn) ────────────────
        self._chart_x        = x
        self._chart_close    = close
        self._chart_idx      = idx
        self._chart_date_fmt = fmt
        self._hover_vline = ax.axvline(x[0], color=C["muted"], linewidth=0.7,
                                        alpha=0.0, zorder=6)
        self._hover_dot,  = ax.plot([x[0]], [close[0]], "o", color=C["text"],
                                     markersize=5, alpha=0.0, zorder=7)
        self._hover_annot = ax.annotate(
            "", xy=(x[0], close[0]), xytext=(0, 12), textcoords="offset points",
            ha="center", fontsize=8.5, color=C["text"], alpha=0.0, zorder=8,
            bbox=dict(boxstyle="round,pad=0.3", fc=C["card"], ec=C["border"], lw=0.7),
        )

        self._canvas.draw()

    def _draw_placeholder(self, msg="Click a stock row to view its chart"):
        if not HAS_MPL:
            return
        # ax.clear() below wipes the hover artists; drop chart data too so
        # the hover handler no-ops instead of hovering over stale points.
        self._chart_close = None
        self._hover_vline = self._hover_dot = self._hover_annot = None
        ax = self._ax
        ax.clear()
        self._fig.patch.set_facecolor(C["card"])
        ax.set_facecolor(C["card"])
        for sp in ax.spines.values():
            sp.set_visible(False)
        ax.set_xticks([]); ax.set_yticks([])
        ax.text(0.5, 0.5, msg,
                transform=ax.transAxes,
                ha="center", va="center",
                color=C["muted"], fontsize=9,
                alpha=0.65, linespacing=1.8)
        self._canvas.draw()

    # ── Hover crosshair ──────────────────────────────────────────────────────
    def _on_hover(self, event):
        """Move the crosshair/dot/tooltip to the nearest data point under the
        cursor. No-ops (never raises) whenever there's nothing to hover over,
        so a stray mouse event can't crash the chart."""
        if self._chart_close is None or self._hover_annot is None:
            return
        if event.inaxes is not self._ax or event.xdata is None:
            self._hide_hover()
            return

        x, close, idx = self._chart_x, self._chart_close, self._chart_idx
        i = int(round(event.xdata))
        i = max(0, min(len(close) - 1, i))
        px, py = x[i], close[i]

        try:
            t_lbl = idx[i].strftime(self._chart_date_fmt)
        except Exception:
            t_lbl = ""

        self._hover_vline.set_xdata([px, px])
        self._hover_vline.set_alpha(0.5)
        self._hover_dot.set_data([px], [py])
        self._hover_dot.set_alpha(1.0)
        self._hover_annot.xy = (px, py)
        self._hover_annot.set_text(f"₹{py:,.2f}\n{t_lbl}")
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
