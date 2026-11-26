"""
Finance Suite shell — embedding, shutdown, fault isolation, alert badges.

Uses stand-in windows only: the real screeners are never constructed here
(that would start workers, Kite sessions and network fetches).
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication, QMainWindow

from finance_suite import shell
from finance_suite.shell import SuiteWindow, TabSpec


@pytest.fixture(scope="module", autouse=True)
def qapp():
    return QApplication.instance() or QApplication([])


class StubWindow(QMainWindow):
    alert = Signal(dict)

    def __init__(self, name, log, accept_close=True):
        super().__init__()
        self.setWindowTitle(name)
        self._log, self._accept = log, accept_close

    def closeEvent(self, event):
        self._log.append(self.windowTitle())
        event.accept() if self._accept else event.ignore()


def _suite(log, accept=(True, True), fail_second=False):
    def second():
        if fail_second:
            raise RuntimeError("parquet folder missing")
        return StubWindow("B", log, accept[1])
    return SuiteWindow([
        TabSpec("a", "Alpha", lambda: StubWindow("A", log, accept[0])),
        TabSpec("b", "Beta", second, alert_signal=lambda w: w.alert),
    ])


def test_windows_are_embedded_as_tabs_not_separate_windows():
    suite = _suite([])
    assert suite.tabs.count() == 2
    assert [suite.tabs.tabText(i) for i in range(2)] == ["Alpha", "Beta"]
    assert all(not w.isWindow() for w in suite.embedded)


def test_closing_the_suite_runs_every_screeners_shutdown():
    log = []
    suite = _suite(log)
    suite.show()
    assert suite.close() is True
    assert log == ["A", "B"]


def test_a_screener_can_veto_closing():
    log = []
    suite = _suite(log, accept=(True, False))
    suite.show()
    assert suite.close() is False
    assert suite.isVisible()


def test_one_screener_failing_does_not_stop_the_other():
    suite = _suite([], fail_second=True)
    assert suite.tabs.count() == 2
    assert len(suite.embedded) == 1 and suite.embedded[0].windowTitle() == "A"
    assert "parquet folder missing" in suite.failed["b"]
    assert "could not start" in suite.tabs.widget(1).text()


def test_background_alerts_badge_the_tab_until_viewed():
    suite = _suite([])
    beta = suite.embedded[1]
    suite.tabs.setCurrentIndex(0)
    beta.alert.emit({}); beta.alert.emit({})
    assert suite.tabs.tabText(1) == "Beta  🔔 2"
    suite.tabs.setCurrentIndex(1)
    assert suite.tabs.tabText(1) == "Beta"
    beta.alert.emit({})                      # visible tab: no badge
    assert suite.tabs.tabText(1) == "Beta"


def test_window_title_follows_the_tab():
    suite = _suite([])
    suite.tabs.setCurrentIndex(1)
    assert suite.windowTitle() == "Finance Suite — Beta"


@pytest.mark.parametrize("env,expected", [
    ("", ["5yearhigh", "consolidation"]),
    ("consolidation", ["consolidation"]),
    (" 5YearHigh , consolidation ", ["5yearhigh", "consolidation"]),
    ("bogus,consolidation", ["consolidation"]),
    ("bogus", ["5yearhigh", "consolidation"]),     # nothing valid -> fall back to all
])
def test_tab_kill_switch(env, expected):
    assert [s.key for s in shell.selected_tabs(env=env)] == expected


def test_consolidation_alert_hook_tolerates_missing_worker():
    spec = next(s for s in shell.DEFAULT_TABS if s.key == "consolidation")
    assert spec.alert_signal(QMainWindow()) is None


def test_embedded_5yearhigh_palette_stays_inside_its_window():
    from finance_suite.five_year_high import main as fyh_main
    app = QApplication.instance()
    before = app.palette().color(QPalette.Window).name()

    stand_in = QMainWindow()
    stand_in._embedded = True
    fyh_main.MainWindow._setup_dark_palette(stand_in)     # the real theming code
    assert app.palette().color(QPalette.Window).name() == before, "leaked to the whole app"
    assert stand_in.palette().color(QPalette.Window).name() == fyh_main.C["bg"].lower()


def test_standalone_5yearhigh_still_themes_the_whole_app():
    from finance_suite.five_year_high import main as fyh_main
    app = QApplication.instance()
    original = app.palette()
    try:
        stand_in = QMainWindow()
        stand_in._embedded = False
        fyh_main.MainWindow._setup_dark_palette(stand_in)
        assert app.palette().color(QPalette.Window).name() == fyh_main.C["bg"].lower()
    finally:
        app.setPalette(original)


# ── shared token sync: paste once, both tabs connect ─────────────────────────
import time as _time
from types import SimpleNamespace

from finance_suite.core import kite_auth
from finance_suite.shell import TokenSync


class TokenTab(QMainWindow):
    def __init__(self, name, token=None, fail=False):
        super().__init__()
        self.setWindowTitle(name)
        self.session = SimpleNamespace(access_token=token)
        self.adopted, self.fail = [], fail


def _token_spec(name):
    def adopt(w, t):
        if w.fail:
            raise RuntimeError("network down")
        w.adopted.append(t)
        w.session.access_token = t
    return TabSpec(name, name, lambda: None,
                   has_token=lambda w, t: w.session.access_token == t, adopt_token=adopt)


def _sync(tmp_path, tabs, start_token=None):
    f = tmp_path / "suite" / "access_token.json"
    if start_token:
        kite_auth.save_access_token(start_token, token_file=f)
    load = lambda: kite_auth.load_access_token(token_file=f)
    return f, TokenSync([(_token_spec(t.windowTitle()), t) for t in tabs], f, load, debounce_ms=50)


def _wait(cond, timeout=5.0):
    end = _time.monotonic() + timeout
    while _time.monotonic() < end:
        QApplication.processEvents()
        if cond():
            return True
        _time.sleep(0.02)
    return False


def test_token_pasted_in_one_tab_reaches_the_other(tmp_path):
    fyh, con = TokenTab("5YearHigh", token="NEW"), TokenTab("Consolidation")   # pasted in 5YearHigh
    f, sync = _sync(tmp_path, [fyh, con], start_token="OLD")
    kite_auth.save_access_token("NEW", token_file=f)
    sync.check()
    assert con.adopted == ["NEW"] and fyh.adopted == [], "the tab that already has it is left alone"


def test_no_ping_pong_when_the_adopting_tab_saves_the_token_again(tmp_path):
    con = TokenTab("Consolidation")
    f, sync = _sync(tmp_path, [con])
    kite_auth.save_access_token("NEW", token_file=f)
    sync.check()
    kite_auth.save_access_token("NEW", token_file=f)     # Consolidation's own save after validating
    sync.check()
    assert con.adopted == ["NEW"]


def test_startup_token_is_not_re_applied(tmp_path):
    con = TokenTab("Consolidation")
    _, sync = _sync(tmp_path, [con], start_token="TODAY")
    sync.check()                       # tabs restore the startup token on their own
    assert con.adopted == []


def test_one_tab_failing_does_not_block_the_other(tmp_path):
    bad, good = TokenTab("A", fail=True), TokenTab("B")
    f, sync = _sync(tmp_path, [bad, good])
    kite_auth.save_access_token("NEW", token_file=f)
    sync.check()
    assert good.adopted == ["NEW"]


def test_file_watcher_picks_up_saves_including_after_atomic_replace(tmp_path):
    con = TokenTab("Consolidation")
    f, sync = _sync(tmp_path, [con], start_token="OLD")
    kite_auth.save_access_token("FIRST", token_file=f)       # os.replace -> new file object
    assert _wait(lambda: con.adopted == ["FIRST"]), con.adopted
    kite_auth.save_access_token("SECOND", token_file=f)      # watcher must still see it
    assert _wait(lambda: con.adopted == ["FIRST", "SECOND"]), con.adopted


def test_consolidation_login_in_progress_counts_as_having_the_token():
    worker = SimpleNamespace(token="NEW", isRunning=lambda: True)
    win = SimpleNamespace(kite_session=None, auth_worker=worker)
    assert shell._consolidation_has_token(win, "NEW")
    assert not shell._consolidation_has_token(win, "OTHER")
    win.auth_worker = SimpleNamespace(token="NEW", isRunning=lambda: False)
    assert not shell._consolidation_has_token(win, "NEW")


def test_real_tabs_declare_how_to_adopt_a_token():
    for spec in shell.DEFAULT_TABS:
        assert spec.has_token and spec.adopt_token, spec.key
    fyh = next(s for s in shell.DEFAULT_TABS if s.key == "5yearhigh")
    assert fyh.has_token(SimpleNamespace(_kite_session=SimpleNamespace(access_token="T")), "T")
    assert not fyh.has_token(SimpleNamespace(_kite_session=None), "T")
