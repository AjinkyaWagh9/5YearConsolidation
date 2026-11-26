"""TickHub: one shared Kite socket, safe for several consumers."""

import pytest

from fake_kite import FakeKiteTicker, MODE_LTP, MODE_QUOTE, MODE_FULL
from finance_suite.core.tickhub import (
    TickHub, TickConsumer, SubscriptionGroup,
    PRIORITY_POSITIONS, PRIORITY_CANDIDATES, PRIORITY_SCAN,
)


@pytest.fixture
def hub():
    FakeKiteTicker.instances.clear()
    return TickHub("key", max_tokens=3000, ticker_factory=FakeKiteTicker,
                   start_thread=lambda fn: fn())


def _consumer(log=None, name=""):
    log = log if log is not None else []
    return TickConsumer(
        on_ticks=lambda ws, ticks: log.append((name, "ticks", list(ticks))),
        on_connect=lambda ws, r: log.append((name, "connect")),
        on_close=lambda ws, c, r: log.append((name, "close")),
    ), log


def _ticker():
    assert len(FakeKiteTicker.instances) == 1, "exactly one KiteTicker per process"
    return FakeKiteTicker.instances[0]


def _setup(hub, *consumers):
    for cid in consumers:
        hub.register(cid, _consumer()[0])
    hub.start("tok")
    return _ticker()


def test_single_consumer_applied_on_connect(hub):
    t = _setup(hub, "a")
    hub.set_subscriptions("a", {"g": SubscriptionGroup([1, 2], MODE_QUOTE)})
    assert t.sent == [], "no socket calls before the socket is connected"
    t.sim_connect()
    assert t.server == {1: MODE_QUOTE, 2: MODE_QUOTE}


def test_socket_started_once_for_many_consumers(hub):
    _setup(hub, "a", "b")
    hub.start("tok")
    hub.start("tok")
    assert _ticker().connect_calls == 1


def test_mode_clash_resolves_to_richest_mode(hub):
    t = _setup(hub, "fyh", "con")
    t.sim_connect()
    hub.set_subscriptions("fyh", {"scan": SubscriptionGroup([1, 2], MODE_QUOTE)})
    hub.set_subscriptions("con", {"cands": SubscriptionGroup([2, 3], MODE_LTP)})
    # token 2 must stay QUOTE (5YearHigh needs volume), not be downgraded to LTP
    assert t.server == {1: MODE_QUOTE, 2: MODE_QUOTE, 3: MODE_LTP}


def test_order_of_requests_does_not_matter(hub):
    t = _setup(hub, "fyh", "con")
    t.sim_connect()
    hub.set_subscriptions("con", {"cands": SubscriptionGroup([2, 3], MODE_LTP)})
    hub.set_subscriptions("fyh", {"scan": SubscriptionGroup([1, 2], MODE_QUOTE)})
    assert t.server == {1: MODE_QUOTE, 2: MODE_QUOTE, 3: MODE_LTP}


def test_one_consumer_leaving_never_cuts_the_other(hub):
    t = _setup(hub, "fyh", "con")
    t.sim_connect()
    hub.set_subscriptions("fyh", {"scan": SubscriptionGroup([1, 2], MODE_QUOTE)})
    hub.set_subscriptions("con", {"cands": SubscriptionGroup([2, 3], MODE_LTP)})
    hub.clear("fyh")
    assert t.server == {2: MODE_LTP, 3: MODE_LTP}       # 2 kept for con, mode downgraded
    hub.set_subscriptions("fyh", {"scan": SubscriptionGroup([2], MODE_FULL)})
    hub.unregister("con")
    assert t.server == {2: MODE_FULL}


def test_reconnect_restores_current_state_not_stale(hub):
    t = _setup(hub, "a")
    hub.set_subscriptions("a", {"g": SubscriptionGroup([1, 2, 3], MODE_QUOTE)})
    t.sim_connect()
    hub.set_subscriptions("a", {"g": SubscriptionGroup([4], MODE_LTP)})   # e.g. exchange switch
    t.sim_drop()
    assert not hub.is_connected
    t.sim_connect()                                   # library resubscribe runs after on_connect
    assert t.server == {4: MODE_LTP}
    assert t.subscribed_tokens == {4: MODE_LTP}


def test_changes_while_disconnected_apply_on_reconnect(hub):
    t = _setup(hub, "a")
    hub.set_subscriptions("a", {"g": SubscriptionGroup([1], MODE_QUOTE)})
    t.sim_connect()
    t.sim_drop()
    sent_before = len(t.sent)
    hub.set_subscriptions("a", {"g": SubscriptionGroup([1, 5], MODE_QUOTE)})
    assert len(t.sent) == sent_before, "must not send on a dropped socket (it would close it)"
    t.sim_connect()
    assert t.server == {1: MODE_QUOTE, 5: MODE_QUOTE}


def test_incremental_change_sends_only_the_difference(hub):
    t = _setup(hub, "a")
    t.sim_connect()
    hub.set_subscriptions("a", {"g": SubscriptionGroup(list(range(1, 101)), MODE_QUOTE)})
    t.sent.clear()
    hub.set_subscriptions("a", {"g": SubscriptionGroup(list(range(1, 101)) + [500], MODE_QUOTE)})
    assert t.sent == [("subscribe", [500]), ("mode", (MODE_QUOTE, [500]))]
    t.sent.clear()
    hub.set_subscriptions("a", {"g": SubscriptionGroup(list(range(2, 101)) + [500], MODE_QUOTE)})
    assert t.sent == [("unsubscribe", [1])]


def test_cap_drops_lowest_priority_and_protects_positions():
    FakeKiteTicker.instances.clear()
    hub = TickHub("key", max_tokens=5, ticker_factory=FakeKiteTicker, start_thread=lambda fn: fn())
    hub.register("fyh", _consumer()[0])
    hub.register("con", _consumer()[0])
    hub.start("tok")
    t = _ticker()
    t.sim_connect()
    hub.set_subscriptions("fyh", {
        "positions": SubscriptionGroup([100], MODE_QUOTE, PRIORITY_POSITIONS),
        "scan": SubscriptionGroup([1, 2, 3, 4, 5, 6], MODE_QUOTE, PRIORITY_SCAN),
    })
    hub.set_subscriptions("con", {"cands": SubscriptionGroup([50, 51], MODE_LTP, PRIORITY_CANDIDATES)})
    assert set(t.server) == {100, 50, 51, 1, 2}
    assert hub.dropped == [3, 4, 5, 6]
    assert len(t.server) <= 5


def test_overlapping_tokens_count_once_toward_the_cap():
    FakeKiteTicker.instances.clear()
    hub = TickHub("key", max_tokens=3, ticker_factory=FakeKiteTicker, start_thread=lambda fn: fn())
    hub.register("a", _consumer()[0]); hub.register("b", _consumer()[0])
    hub.start("tok"); t = _ticker(); t.sim_connect()
    hub.set_subscriptions("a", {"g": SubscriptionGroup([1, 2, 3], MODE_QUOTE)})
    hub.set_subscriptions("b", {"g": SubscriptionGroup([1, 2, 3], MODE_LTP)})
    assert t.server == {1: MODE_QUOTE, 2: MODE_QUOTE, 3: MODE_QUOTE} and hub.dropped == []


def test_failed_send_reports_and_recovers_on_reconnect(hub):
    t = _setup(hub, "a")
    t.sim_connect()
    t.fail_next_send = True
    ok = hub.set_subscriptions("a", {"g": SubscriptionGroup([7], MODE_QUOTE)})
    assert ok is False and hub.last_error and not hub.is_connected
    t.sim_connect()
    assert t.server == {7: MODE_QUOTE}


def test_ticks_fan_out_and_one_bad_consumer_is_isolated(hub):
    log = []
    hub.register("bad", TickConsumer(on_ticks=lambda ws, ticks: 1 / 0))
    hub.register("good", _consumer(log, "good")[0])
    hub.start("tok")
    t = _ticker()
    t.sim_ticks([{"instrument_token": 1, "last_price": 10.0}])
    assert ("good", "ticks", [{"instrument_token": 1, "last_price": 10.0}]) in log


def test_connection_events_reach_every_consumer(hub):
    log = []
    hub.register("a", _consumer(log, "a")[0])
    hub.register("b", _consumer(log, "b")[0])
    hub.start("tok")
    t = _ticker()
    t.sim_connect(); t.sim_drop()
    assert [e for e in log if e[1] != "ticks"] == [("a", "connect"), ("b", "connect"), ("a", "close"), ("b", "close")]


def test_unknown_mode_rejected(hub):
    hub.register("a", _consumer()[0])
    with pytest.raises(ValueError):
        hub.set_subscriptions("a", {"g": SubscriptionGroup([1], "bogus")})


def test_missing_kiteconnect_reports_instead_of_crashing():
    def factory(*a, **k):
        raise ImportError("No module named 'kiteconnect'")
    hub = TickHub("key", ticker_factory=factory, start_thread=lambda fn: fn())
    assert hub.start("tok") is False and "kiteconnect" in hub.last_error
    assert not hub.is_started


# ── new daily token mid-session ──────────────────────────────────────────────
def _rot_hub(current=lambda t: True, reactor_running=True):
    FakeKiteTicker.instances.clear()
    started = []
    def call_in_reactor(fn):
        if not reactor_running:
            return False
        fn(); return True
    hub = TickHub("key", ticker_factory=FakeKiteTicker,
                  start_thread=lambda fn: (started.append(fn), fn()),
                  call_in_reactor=call_in_reactor, is_current_token=current)
    return hub, started


def test_new_token_switches_the_shared_socket():
    hub, _ = _rot_hub()
    log = []
    hub.register("a", _consumer(log, "a")[0])
    hub.set_subscriptions("a", {"g": SubscriptionGroup([1, 2], MODE_QUOTE)})
    hub.start("TOKEN_MON")
    old = FakeKiteTicker.instances[0]
    old.sim_connect()
    log.clear()

    assert hub.set_access_token("TOKEN_TUE")
    assert len(FakeKiteTicker.instances) == 2
    old, new = FakeKiteTicker.instances
    assert new.access_token == "TOKEN_TUE" and new.connect_calls == 1
    assert old.closed and old.ws is None
    assert ("a", "close") not in log, "closing the replaced socket must not look like a drop"
    assert not hub.is_connected and hub.access_token == "TOKEN_TUE"

    new.sim_connect()
    assert new.server == {1: MODE_QUOTE, 2: MODE_QUOTE}, "subscriptions restored on the new socket"
    assert ("a", "connect") in log


def test_same_token_does_not_reopen_the_socket():
    hub, _ = _rot_hub()
    hub.register("a", _consumer()[0]); hub.start("T")
    hub.set_access_token("T"); hub.start("T")
    assert len(FakeKiteTicker.instances) == 1


def test_token_before_start_just_waits_for_start():
    hub, _ = _rot_hub()
    hub.register("a", _consumer()[0])
    hub.set_access_token("T")
    assert FakeKiteTicker.instances == []
    hub.start("T")
    assert len(FakeKiteTicker.instances) == 1


def test_an_older_token_never_replaces_the_current_one():
    hub, _ = _rot_hub(current=lambda t: t == "TODAY")
    hub.register("a", _consumer()[0]); hub.start("TODAY")
    hub.set_access_token("YESTERDAY")
    hub.start("YESTERDAY")
    assert len(FakeKiteTicker.instances) == 1 and hub.access_token == "TODAY"


def test_replaced_socket_events_are_ignored():
    hub, _ = _rot_hub()
    log = []
    hub.register("a", _consumer(log, "a")[0]); hub.start("A")
    old = FakeKiteTicker.instances[0]
    old.sim_connect()
    hub.set_access_token("B")
    log.clear()
    hub._on_connect(old, {})                      # a straggler from the old socket
    hub._on_ticks(old, [{"instrument_token": 1}]) if old.on_ticks else None
    assert not hub.is_connected and ("a", "connect") not in log


def test_switch_works_even_if_the_reactor_is_not_running():
    hub, started = _rot_hub(reactor_running=False)
    hub.register("a", _consumer()[0]); hub.start("A")
    hub.set_access_token("B")
    assert len(started) == 2 and FakeKiteTicker.instances[1].connect_calls == 1
