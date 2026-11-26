"""Suite logging: capped files, routed per app, noise trimmed, repeats collapsed."""

import logging

import pytest

from finance_suite.core import logsetup
from finance_suite.core.logsetup import RepeatFilter


@pytest.fixture
def clean_root():
    """Run with an unconfigured root logger; restore everything afterwards."""
    root = logging.getLogger()
    saved = (root.handlers[:], root.level, getattr(root, logsetup._MARK, None),
             {n: logging.getLogger(n).level for n in logsetup.QUIET_LOGGERS})
    for h in root.handlers[:]:
        root.removeHandler(h)
    if hasattr(root, logsetup._MARK):
        delattr(root, logsetup._MARK)
    yield root
    for h in root.handlers[:]:
        root.removeHandler(h)
        h.close()
    handlers, level, mark, quiet = saved
    for h in handlers:
        root.addHandler(h)
    root.setLevel(level)
    if mark is not None:
        setattr(root, logsetup._MARK, mark)
    elif hasattr(root, logsetup._MARK):
        delattr(root, logsetup._MARK)
    for n, lvl in quiet.items():
        logging.getLogger(n).setLevel(lvl)


def _flush():
    for h in logging.getLogger().handlers:
        h.flush()


def test_app_log_rotates_and_stays_capped(clean_root, tmp_path):
    log = tmp_path / "app.log"
    logsetup.configure_app(log, console=False, max_bytes=2_000, backups=2)
    for i in range(500):
        logging.getLogger("5yearhigh").info(f"line {i:04d} " + "x" * 40)
    _flush()
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["app.log", "app.log.1", "app.log.2"], files     # oldest beyond 2 deleted
    assert all(p.stat().st_size <= 2_100 for p in tmp_path.iterdir())
    assert "line 0499" in log.read_text()                             # newest kept


def test_suite_routes_each_app_to_its_own_log(clean_root, tmp_path):
    fyh, con = tmp_path / "5yearhigh.log", tmp_path / "screener.log"
    logsetup.configure_suite(fyh, con, console=False)
    logging.getLogger("5yearhigh.ticker").info("FYH-ONLY")
    logging.getLogger("consolidation.ui").info("CON-ONLY")
    logging.getLogger("finance_suite.core.tickhub").info("SHARED-CORE")
    logging.getLogger("kiteconnect.ticker").error("THIRD-PARTY")
    _flush()
    f, c = fyh.read_text(), con.read_text()
    assert "FYH-ONLY" in f and "FYH-ONLY" not in c
    assert "CON-ONLY" in c and "CON-ONLY" not in f, "Consolidation lines must not be duplicated"
    assert "SHARED-CORE" in f and "SHARED-CORE" in c
    assert "THIRD-PARTY" in f and "THIRD-PARTY" not in c


def test_chatty_http_logging_is_quietened(clean_root, tmp_path):
    log = tmp_path / "app.log"
    logsetup.configure_app(log, console=False)
    logging.getLogger("httpx").info('HTTP Request: GET https://example "200 OK"')
    logging.getLogger("httpx").warning("HTTP retry exhausted")
    _flush()
    text = log.read_text()
    assert "HTTP Request" not in text and "retry exhausted" in text


def test_repeated_errors_collapse_with_a_count():
    t = [0.0]
    f = RepeatFilter(window=300, clock=lambda: t[0])
    def rec(msg, level=logging.ERROR, name="5yearhigh.bonus"):
        return logging.LogRecord(name, level, __file__, 1, msg, None, None)
    assert f.filter(rec("BSE returned non-JSON"))
    assert not any(f.filter(rec("BSE returned non-JSON")) for _ in range(170))
    assert f.filter(rec("some other error"))                       # different text passes
    assert f.filter(rec("BSE returned non-JSON", level=logging.INFO, name="x"))  # INFO never collapsed
    t[0] = 301
    r = rec("BSE returned non-JSON")
    assert f.filter(r)
    assert "(+170 identical messages suppressed in the previous 5 min)" in r.getMessage()


def test_repeat_note_added_once_even_with_several_handlers(clean_root, tmp_path):
    fyh, con = tmp_path / "a.log", tmp_path / "b.log"
    logsetup.configure_suite(fyh, con, console=False)
    lg = logging.getLogger("finance_suite.core.tickhub")       # goes to both files
    for _ in range(5):
        lg.error("subscription update failed")
    _flush()
    for p in (fyh, con):
        assert p.read_text().count("subscription update failed") == 1


def test_args_style_messages_survive_the_repeat_note():
    t = [0.0]
    f = RepeatFilter(window=10, clock=lambda: t[0])
    mk = lambda: logging.LogRecord("x", logging.WARNING, __file__, 1, "token %s at 50%% load", ("A",), None)
    f.filter(mk()); f.filter(mk())
    t[0] = 11
    r = mk()
    f.filter(r)
    assert r.getMessage().startswith("token A at 50% load  (+1 identical message suppressed")


def test_cap_file_rotates_only_oversized_files(tmp_path):
    big, small = tmp_path / "crash.txt", tmp_path / "faulthandler.log"
    big.write_text("x" * 2_000)
    small.write_text("ok")
    (tmp_path / "crash.txt.1").write_text("older copy")
    assert logsetup.cap_file(big, max_bytes=1_000) is True
    assert logsetup.cap_file(small, max_bytes=1_000) is False
    assert not big.exists() and (tmp_path / "crash.txt.1").read_text() == "x" * 2_000
    assert small.read_text() == "ok"
    assert logsetup.cap_file(tmp_path / "missing.txt") is False


def test_configuration_is_marked_so_apps_do_not_double_configure(clean_root, tmp_path):
    assert not logsetup.is_configured()
    logsetup.configure_suite(tmp_path / "a.log", tmp_path / "b.log", console=False)
    assert logsetup.is_configured()
