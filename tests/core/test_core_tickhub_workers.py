"""
Both real ticker workers (5YearHigh + Consolidation) on ONE shared TickHub.

Each test pins down a failure mode of sharing one Kite socket that would
otherwise break live alerts without any error showing.
"""

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from fake_kite import FakeKiteTicker, MODE_LTP, MODE_QUOTE
from finance_suite.core.tickhub import TickHub
from finance_suite.five_year_high import ticker as fyh_ticker
from finance_suite.consolidation import ticker as con_ticker

KITE = SimpleNamespace(access_token="tok")
# 5YearHigh: NSE scan 1..3 (+ BSE 9 after a switch). Consolidation: candidates 2 and 4.
FYH_NSE = {1: "AAA", 2: "BBB", 3: "CCC"}
FYH_BSE = {9: "ZZZ"}
CON_TOKENS = {"BBB": 2, "DDD": 4}


@pytest.fixture(scope="module", autouse=True)
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def hub(monkeypatch):
    FakeKiteTicker.instances.clear()
    monkeypatch.setattr(fyh_ticker, "init_db", lambda: None)
    monkeypatch.setattr(con_ticker, "init_db", lambda: None)
    monkeypatch.setattr(con_ticker, "get_instrument_tokens",
                        lambda syms, exch: {s: CON_TOKENS[s] for s in syms if s in CON_TOKENS})
    return TickHub("key", ticker_factory=FakeKiteTicker, start_thread=lambda fn: fn())


def _sock():
    assert len(FakeKiteTicker.instances) == 1, "both apps must share ONE KiteTicker"
    return FakeKiteTicker.instances[0]


def _fyh(hub, signals=None):
    w = fyh_ticker.KiteTickerWorker(KITE, "NSE", hub=hub)

    def fake_load(exchange):
        tm = dict(FYH_NSE) if exchange == "NSE" else dict(FYH_BSE)
        w._token_map = tm
        w._exchange_map = {s: exchange for s in tm.values()}
        w._cache_map = {s: {"high_5y": 100.0, "vol_avg_10d": 1.0} for s in tm.values()}
        return True
    w._load_maps = fake_load
    if signals is not None:
        w.status_changed.connect(lambda m, c: signals.append(("fyh", m)))
        w.ws_connected.connect(lambda: signals.append(("fyh", "CONNECTED")))
    return w


def _con(hub, signals=None):
    w = con_ticker.ConsolidationTickerWorker(KITE, hub=hub)
    if signals is not None:
        w.status_changed.connect(lambda m, c: signals.append(("con", m)))
    return w


def _candidates():
    return [{"Symbol": "BBB", "To Breakout %": 10.0}, {"Symbol": "DDD", "To Breakout %": 10.0}]


def test_standalone_5yearhigh_behaves_as_before(hub):
    sig = []
    fyh = _fyh(hub, sig)
    assert fyh.connect()
    assert ("fyh", "Connecting to Kite WebSocket…") in sig
    _sock().sim_connect()
    assert _sock().server == {1: MODE_QUOTE, 2: MODE_QUOTE, 3: MODE_QUOTE}
    assert ("fyh", "CONNECTED") in sig and ("fyh", "● Live  —  3 instruments") in sig


def test_shared_token_keeps_quote_mode_for_5yearhigh(hub):
    fyh, con = _fyh(hub), _con(hub)
    fyh.connect(); _sock().sim_connect()
    con.connect(); con.subscribe_candidates(_candidates())
    # BBB (token 2) is wanted by both: QUOTE (volume) must win over LTP
    assert _sock().server == {1: MODE_QUOTE, 2: MODE_QUOTE, 3: MODE_QUOTE, 4: MODE_LTP}


def test_consolidation_disconnect_never_cuts_5yearhigh(hub):
    fyh, con = _fyh(hub), _con(hub)
    fyh.connect(); _sock().sim_connect()
    con.connect(); con.subscribe_candidates(_candidates())
    con.disconnect()
    assert _sock().server == {1: MODE_QUOTE, 2: MODE_QUOTE, 3: MODE_QUOTE}


def test_5yearhigh_exchange_switch_never_cuts_consolidation(hub):
    fyh, con = _fyh(hub), _con(hub)
    fyh.connect(); _sock().sim_connect()
    con.connect(); con.subscribe_candidates(_candidates())
    assert fyh.change_exchange("BSE")
    assert _sock().server == {9: MODE_QUOTE, 2: MODE_LTP, 4: MODE_LTP}


def test_reconnect_after_switch_has_no_stale_tokens(hub):
    fyh, con = _fyh(hub), _con(hub)
    fyh.connect(); _sock().sim_connect()
    con.connect(); con.subscribe_candidates(_candidates())
    fyh.change_exchange("BSE")
    _sock().sim_drop(); _sock().sim_connect()
    assert _sock().server == {9: MODE_QUOTE, 2: MODE_LTP, 4: MODE_LTP}


def test_candidates_set_while_connecting_are_not_lost(hub):
    con = _con(hub)
    con.connect()                                   # socket still connecting
    con.subscribe_candidates(_candidates())
    _sock().sim_connect()
    assert _sock().server == {2: MODE_LTP, 4: MODE_LTP}


def test_second_app_joins_the_existing_socket(hub):
    sig = []
    fyh, con = _fyh(hub), _con(hub, sig)
    fyh.connect(); _sock().sim_connect()
    con.subscribe_candidates(_candidates())
    assert con.connect()
    assert ("con", "● Live — 2 candidates streaming") in sig
    assert _sock().connect_calls == 1


def test_both_apps_receive_every_tick(hub):
    fyh, con = _fyh(hub), _con(hub)
    fyh.connect(); _sock().sim_connect()
    con.connect(); con.subscribe_candidates(_candidates())
    _sock().sim_ticks([{"instrument_token": 2, "last_price": 101.0, "volume_traded": 5000}])
    assert 2 in fyh._pending_ticks and 2 in con._pending_ticks


def test_owned_positions_are_never_dropped_at_the_cap(monkeypatch):
    FakeKiteTicker.instances.clear()
    monkeypatch.setattr(fyh_ticker, "init_db", lambda: None)
    monkeypatch.setattr(fyh_ticker, "get_all_instrument_tokens", lambda syms, exch: {"OWN": 77})
    hub = TickHub("key", max_tokens=3, ticker_factory=FakeKiteTicker, start_thread=lambda fn: fn())
    fyh = _fyh(hub)
    fyh.connect(); _sock().sim_connect()
    fyh.set_position_symbols({"OWN"})               # 4 tokens wanted, cap is 3
    assert 77 in _sock().server and len(_sock().server) == 3


def test_disconnected_worker_stays_quiet_on_network_reconnect(hub):
    sig = []
    fyh = _fyh(hub, sig)
    con = _con(hub)
    fyh.connect(); con.connect(); _sock().sim_connect()
    fyh.disconnect()
    sig.clear()
    _sock().sim_drop(); _sock().sim_connect()
    assert not [s for s in sig if s[1] == "CONNECTED" or "Live" in s[1]]


# ── new daily token mid-session reaches the shared socket ─────────────────────
def _rot(hub):
    hub._call_in_reactor = lambda fn: (fn(), True)[1]
    hub._is_current_token = lambda t: t != "STALE"
    return hub


def test_5yearhigh_paste_switches_the_socket_for_both_apps(hub):
    _rot(hub)
    fyh, con = _fyh(hub), _con(hub)
    fyh.connect(); _sock().sim_connect()
    con.connect(); con.subscribe_candidates(_candidates())
    fyh.set_kite_session(SimpleNamespace(access_token="TODAY"))      # pasted in 5YearHigh
    new = FakeKiteTicker.instances[-1]
    assert new.access_token == "TODAY" and FakeKiteTicker.instances[0].closed
    new.sim_connect()
    assert new.server == {1: MODE_QUOTE, 2: MODE_QUOTE, 3: MODE_QUOTE, 4: MODE_LTP}


def test_consolidation_new_session_switches_the_socket(hub):
    _rot(hub)
    con = _con(hub)
    con.connect(); con.subscribe_candidates(_candidates()); FakeKiteTicker.instances[0].sim_connect()
    con.set_kite_session(SimpleNamespace(access_token="TODAY"))
    assert FakeKiteTicker.instances[-1].access_token == "TODAY"


def test_joining_with_a_newer_token_switches_but_an_older_one_does_not(hub):
    _rot(hub)
    con = _con(hub)
    con.connect(); FakeKiteTicker.instances[0].sim_connect()            # opened with "tok"
    stale = fyh_ticker.KiteTickerWorker(SimpleNamespace(access_token="STALE"), "NSE", hub=hub)
    stale._load_maps = lambda e: True
    stale.connect()
    assert len(FakeKiteTicker.instances) == 1, "an older token must not replace the live one"
    newer = _fyh(hub)
    newer.kite = SimpleNamespace(access_token="TODAY")
    newer.connect()
    assert FakeKiteTicker.instances[-1].access_token == "TODAY"


def test_session_change_before_going_live_opens_nothing(hub):
    _rot(hub)
    fyh = _fyh(hub)
    fyh.set_kite_session(SimpleNamespace(access_token="TODAY"))       # not live yet
    assert FakeKiteTicker.instances == []
