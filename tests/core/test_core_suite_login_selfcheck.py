"""Combined daily login (mocked Kite) and the installation self-check."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from finance_suite import kite_login as suite_login
from finance_suite import selfcheck


class FakeKite:
    pass


def test_one_login_refreshes_both_apps_instruments(monkeypatch):
    calls = {}
    kite = FakeKite()

    def fake_login(title, mirror_files=()):
        calls["title"], calls["mirrors"] = title, list(mirror_files)
        return kite
    monkeypatch.setattr(suite_login, "run_browser_login", fake_login)
    import finance_suite.five_year_high.kite_login as fyh_login
    import finance_suite.consolidation.kite_login as con_login
    monkeypatch.setattr(fyh_login, "cache_instruments", lambda k: calls.setdefault("fyh", k))
    monkeypatch.setattr(con_login, "cache_instruments", lambda k: calls.setdefault("con", k))

    assert suite_login.login() is True
    assert calls["fyh"] is kite and calls["con"] is kite
    from finance_suite.five_year_high.config import TOKEN_FILE as F
    from finance_suite.consolidation.config import TOKEN_FILE as C
    assert calls["mirrors"] == [F, C], "both apps' legacy token files are mirrored"


def test_failed_login_touches_no_app_data(monkeypatch):
    monkeypatch.setattr(suite_login, "run_browser_login", lambda *a, **k: None)
    import finance_suite.five_year_high.kite_login as fyh_login
    monkeypatch.setattr(fyh_login, "cache_instruments", lambda k: (_ for _ in ()).throw(AssertionError("cached")))
    assert suite_login.login() is False
    assert suite_login.main([]) == 1


def test_self_check_flag_runs_the_check_not_a_login(monkeypatch):
    monkeypatch.setattr(suite_login, "run_browser_login", lambda *a, **k: (_ for _ in ()).throw(AssertionError("login")))
    monkeypatch.setattr(selfcheck, "main", lambda show_dialog=True: 0)
    assert suite_login.main(["--self-check"]) == 0


def test_self_check_passes_on_this_checkout():
    r = selfcheck.run()
    assert r.failures == [], r.text()
    assert any(w.startswith("App modules") for _, w, _ in r.rows)


def test_self_check_reports_missing_credentials(monkeypatch):
    from finance_suite.core import kite_auth
    monkeypatch.setattr(kite_auth, "is_configured", lambda: False)
    r = selfcheck.run()
    assert [w for s, w, _ in r.failures] == ["Kite API credentials"]
