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
* One token for both tabs — the shared token file is watched; when a new
  token for today appears (pasted into either tab, or saved by KiteLogin
  while the suite is open), every tab that doesn't already have it connects
  with it, so you never paste twice.
* Logging — configured once, before either app is imported
  (core/logsetup.py): each app keeps its own capped log file, Consolidation's
  lines go only to screener.log, 5YearHigh's only to 5yearhigh.log, and the
  shared core's to both.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import QFileSystemWatcher, QObject, Qt, QTimer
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
    has_token: Optional[Callable[[QMainWindow, str], bool]] = None    # already using / logging in with it?
    adopt_token: Optional[Callable[[QMainWindow, str], None]] = None  # connect this tab with the token


class TokenSync(QObject):
    """
    Watches the shared Kite token file. When a new token for today appears,
    every tab that doesn't already have it adopts it (connects with it).

    The file is replaced atomically on save (os.replace), which drops it from
    some file watchers, so the folder is watched too and the file re-added
    after each change. Changes are debounced: one save can fire several events,
    and the saving tab finishes its own bookkeeping first.
    """

    def __init__(self, targets: List[tuple], token_file, load_token: Callable[[], Optional[str]],
                 debounce_ms: int = 600, parent=None):
        super().__init__(parent)
        self._targets = targets                  # [(TabSpec, window)]
        self._file = str(token_file)
        self._load = load_token
        self._last = load_token()                # tabs restore the startup token themselves
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(debounce_ms)
        self._timer.timeout.connect(self.check)
        self._watcher = QFileSystemWatcher(self)
        os.makedirs(os.path.dirname(self._file), exist_ok=True)
        self._watcher.addPath(os.path.dirname(self._file))
        self._rewatch()
        self._watcher.fileChanged.connect(lambda *_: self._timer.start())
        self._watcher.directoryChanged.connect(lambda *_: self._timer.start())

    def _rewatch(self):
        if os.path.exists(self._file) and self._file not in self._watcher.files():
            self._watcher.addPath(self._file)

    def check(self):
        self._rewatch()
        token = self._load()
        if not token or token == self._last:
            return
        self._last = token
        for spec, win in self._targets:
            try:
                if spec.has_token(win, token):
                    continue
                logger.info(f"New Kite token saved; connecting the {spec.title} tab with it")
                spec.adopt_token(win, token)
            except Exception:
                logger.exception(f"Could not hand the new Kite token to the {spec.title} tab")


class SuiteWindow(QMainWindow):
    def __init__(self, specs: List[TabSpec], token_sync_file=None,
                 token_loader: Optional[Callable[[], Optional[str]]] = None):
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
        self.token_sync: Optional[TokenSync] = None

        token_targets = []
        for spec in specs:
            page = self._build(spec)
            self._titles[page] = spec.title
            self.tabs.addTab(page, spec.title)
            if page in self.embedded and spec.has_token and spec.adopt_token:
                token_targets.append((spec, page))

        self.tabs.currentChanged.connect(self._on_tab_changed)
        self._on_tab_changed(self.tabs.currentIndex())

        if token_sync_file is not None and token_targets:
            self.token_sync = TokenSync(token_targets, token_sync_file, token_loader, parent=self)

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
    from .consolidation.ui_main import MainWindow
    return MainWindow()


def configure_logging():
    """Routed, capped logging for both apps. Must run before either app's
    main module is imported (5YearHigh sets up logging at import time)."""
    from .core import logsetup
    from .five_year_high.config import LOG_FILE as FYH_LOG
    from .consolidation.config import LOG_FILE as CON_LOG
    if logsetup.is_configured():
        return
    for path, e in logsetup.configure_suite(FYH_LOG, CON_LOG):
        sys.stderr and print(f"Finance Suite: could not open log file {path}: {e!r}", file=sys.stderr)
    logger.info(f"Finance Suite starting — logs: {FYH_LOG} and {CON_LOG}")


def _session_token(win, attr):
    return getattr(getattr(win, attr, None), "access_token", None)


def _consolidation_has_token(win, token):
    if _session_token(win, "kite_session") == token:
        return True
    worker = getattr(win, "auth_worker", None)       # a login with this token is in progress
    return bool(worker and worker.isRunning() and getattr(worker, "token", None) == token)


def _consolidation_adopt(win, token):
    win.token_input.setText(token)
    win.connect_kite_with_token()                    # validates in the background, then goes live


DEFAULT_TABS = [
    TabSpec("5yearhigh", "5YearHigh Pro", _make_5yearhigh,
            has_token=lambda w, t: _session_token(w, "_kite_session") == t,
            adopt_token=lambda w, t: w._connect_with_access_token(t)),
    TabSpec("consolidation", "Consolidation", _make_consolidation,
            alert_signal=lambda w: getattr(getattr(w, "ticker_worker", None), "visual_alert", None),
            has_token=_consolidation_has_token,
            adopt_token=_consolidation_adopt),
]


def _load_shared_token() -> Optional[str]:
    from .core import kite_auth
    from .five_year_high.config import TOKEN_FILE as FYH_TOKEN
    from .consolidation.config import TOKEN_FILE as CON_TOKEN
    return kite_auth.load_access_token(legacy_files=[FYH_TOKEN, CON_TOKEN])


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
    configure_logging()
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")               # 5YearHigh relies on Fusion for stylesheet fidelity on Windows
    app.setApplicationName("FinanceSuite")
    app.setOrganizationName("FinanceSuite")

    tabs = selected_tabs()
    # One copy at a time: excludes a second suite and standalone copies of
    # the screeners it opens (same databases, same Kite connection).
    from .core import single_instance
    if not single_instance.acquire_or_explain([t.key for t in tabs], APP_TITLE):
        sys.exit(1)

    from .core.kite_auth import SHARED_TOKEN_FILE
    win = SuiteWindow(tabs, token_sync_file=SHARED_TOKEN_FILE, token_loader=_load_shared_token)
    if win.failed and not win.embedded:
        logger.error(f"No screener could start: {win.failed}")
    win.show()
    sys.exit(app.exec())
