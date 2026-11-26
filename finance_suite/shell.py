"""
Finance Suite — one window hosting both screeners as tabs.

    python -m finance_suite                       (from the repo root)
    FINANCE_SUITE_TABS=5yearhigh python -m finance_suite      (one tab only)

Each screener's existing MainWindow is embedded unchanged, so all of its own
logic, timers and workers keep running exactly as when it runs standalone.
Running both in ONE process is what lets them share the single Kite
WebSocket (core/tickhub.py), the single Kite rate limiter (core/ratelimit.py)
and the single alert stream (core/alerts.py).

What the shell has to take care of because the windows are embedded:
* Theme isolation — 5YearHigh (light theme) normally sets its stylesheet and
  palette on the whole QApplication; embedded, it scopes them to its own
  window so they cannot restyle Consolidation (dark theme).
* Shutdown — an embedded window gets no closeEvent when the top-level window
  closes, so the shell calls close() on each one, which runs its existing
  closeEvent (stop workers, alerts, chart threads).
* Fault isolation — if one screener fails to build, the other still opens
  and the failed tab shows the error (full traceback in the log).
* Background alerts — Consolidation only counts alerts in its header; when
  its tab is not visible the tab title shows the count, so they aren't missed.
* Logging — 5YearHigh configures the root logger at import; Consolidation's
  basicConfig would then be a no-op, so its screener.log handler is attached
  here explicitly.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QTabWidget, QWidget

logger = logging.getLogger("finance_suite.shell")

APP_TITLE = "Finance Suite"


@dataclass
class TabSpec:
    key: str                                            # used by FINANCE_SUITE_TABS
    title: str
    factory: Callable[[], QMainWindow]
    alert_signal: Optional[Callable[[QMainWindow], object]] = None   # -> Qt signal or None


class SuiteWindow(QMainWindow):
    def __init__(self, specs: List[TabSpec]):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(1460, 920)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.setCentralWidget(self.tabs)

        self._titles: Dict[QWidget, str] = {}
        self._unseen: Dict[QWidget, int] = {}
        self.embedded: List[QMainWindow] = []
        self.failed: Dict[str, str] = {}

        for spec in specs:
            page = self._build(spec)
            self._titles[page] = spec.title
            self.tabs.addTab(page, spec.title)

        self.tabs.currentChanged.connect(self._on_tab_changed)
        self._on_tab_changed(self.tabs.currentIndex())

    # ── construction ─────────────────────────────────────────────────────────
    def _build(self, spec: TabSpec) -> QWidget:
        try:
            win = spec.factory()
        except Exception as e:
            logger.exception(f"Could not start the {spec.title} tab")
            self.failed[spec.key] = f"{type(e).__name__}: {e}"
            msg = QLabel(f"⚠️  {spec.title} could not start.\n\n{type(e).__name__}: {e}\n\n"
                         "The other screener is unaffected. Details are in the log file.")
            msg.setAlignment(Qt.AlignCenter)
            msg.setWordWrap(True)
            return msg

        win.setWindowFlags(Qt.Widget)        # embed the QMainWindow as a plain child widget
        self.embedded.append(win)
        if spec.alert_signal is not None:
            try:
                sig = spec.alert_signal(win)
                if sig is not None:
                    sig.connect(lambda *_a, w=win: self._on_background_alert(w))
            except Exception:
                logger.exception(f"Could not hook {spec.title} alerts to the tab badge")
        return win

    # ── tab badges ───────────────────────────────────────────────────────────
    def _on_background_alert(self, page: QWidget):
        if self.tabs.currentWidget() is page:
            return
        self._unseen[page] = self._unseen.get(page, 0) + 1
        self.tabs.setTabText(self.tabs.indexOf(page), f"{self._titles[page]}  🔔 {self._unseen[page]}")

    def _on_tab_changed(self, index: int):
        page = self.tabs.widget(index)
        if page is None:
            return
        if self._unseen.pop(page, None):
            self.tabs.setTabText(index, self._titles[page])
        self.setWindowTitle(f"{APP_TITLE} — {self._titles[page]}")

    # ── shutdown ─────────────────────────────────────────────────────────────
    def closeEvent(self, event):
        # Embedded windows get no closeEvent of their own; close() delivers it,
        # running each screener's existing shutdown logic.
        for win in self.embedded:
            try:
                accepted = win.close()
            except Exception:
                logger.exception(f"Error while closing {win.windowTitle()!r}")
                accepted = True
            if not accepted:
                logger.info(f"{win.windowTitle()!r} declined to close; keeping the suite open")
                event.ignore()
                return
        event.accept()


# ── the real tabs ────────────────────────────────────────────────────────────
def _make_5yearhigh() -> QMainWindow:
    from .five_year_high import main as fyh_main
    win = fyh_main.MainWindow(embedded=True)
    win.setFont(QFont("Segoe UI", 10))   # what 5YearHigh's standalone main() sets app-wide
    return win


def _make_consolidation() -> QMainWindow:
    _attach_consolidation_log()
    from .consolidation.ui_main import MainWindow
    return MainWindow()


def _attach_consolidation_log():
    """Keep writing Consolidation's own screener.log, as when it runs standalone."""
    from .consolidation.config import LOG_FILE
    root = logging.getLogger()
    if not root.handlers:
        # 5YearHigh tab disabled: configure logging exactly as Consolidation does
        from .consolidation.main import setup_logging
        setup_logging()
        return
    cons = logging.getLogger("consolidation")
    if any(getattr(h, "baseFilename", None) == os.path.abspath(str(LOG_FILE)) for h in cons.handlers):
        return
    fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] (%(name)s) %(message)s"))
    cons.addHandler(fh)
    cons.setLevel(logging.INFO)


DEFAULT_TABS = [
    TabSpec("5yearhigh", "5YearHigh Pro", _make_5yearhigh),
    TabSpec("consolidation", "Consolidation", _make_consolidation,
            alert_signal=lambda w: getattr(getattr(w, "ticker_worker", None), "visual_alert", None)),
]


def selected_tabs(specs: List[TabSpec] = None, env: Optional[str] = None) -> List[TabSpec]:
    """FINANCE_SUITE_TABS=key1,key2 picks tabs (kill switch); empty = all."""
    specs = DEFAULT_TABS if specs is None else specs
    raw = os.environ.get("FINANCE_SUITE_TABS", "") if env is None else env
    wanted = [k.strip().lower() for k in raw.split(",") if k.strip()]
    if not wanted:
        return list(specs)
    known = {s.key: s for s in specs}
    for k in wanted:
        if k not in known:
            logger.warning(f"FINANCE_SUITE_TABS: unknown tab {k!r} (known: {', '.join(known)})")
    chosen = [known[k] for k in wanted if k in known]
    return chosen or list(specs)


def main():
    # PassThrough DPI rounding — set before the QApplication exists (both apps did this)
    if hasattr(Qt, "HighDpiScaleFactorRoundingPolicy"):
        QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")               # 5YearHigh relies on Fusion for stylesheet fidelity on Windows
    app.setApplicationName("FinanceSuite")
    app.setOrganizationName("FinanceSuite")

    win = SuiteWindow(selected_tabs())
    if win.failed and not win.embedded:
        logger.error(f"No screener could start: {win.failed}")
    win.show()
    sys.exit(app.exec())
