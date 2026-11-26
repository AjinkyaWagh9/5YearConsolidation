"""
TickHub — one Kite WebSocket shared by every screener in the process.

Why
---
KiteTicker runs on Twisted's process-global reactor, and Kite caps a
connection at 3,000 instruments. Two apps each driving their own KiteTicker
in one process would race to start the reactor and, worse, stomp on each
other's subscriptions on a shared socket:

* mode clash   — Consolidation asks for LTP, 5YearHigh for QUOTE. Mode is
                 per token, so the last set_mode() wins; LTP ticks carry no
                 volume and 5YearHigh silently drops zero-volume ticks.
* unsubscribe  — one app unsubscribing a token it no longer needs would cut
                 the other app's feed for that token.
* reconnect    — each app re-subscribed the token list captured when it
                 first connected, resurrecting stale tokens on reconnect.

How
---
Consumers *declare* what they want; the hub owns the socket and reconciles:

    hub.register("consolidation:1", TickConsumer(on_ticks=..., on_connect=...))
    hub.set_subscriptions("consolidation:1", {
        "candidates": SubscriptionGroup(tokens, MODE_LTP, PRIORITY_CANDIDATES),
    })

* The socket subscribes the union of all consumers' tokens.
* A token's mode is the richest any consumer asked for (FULL > QUOTE > LTP).
* A token is unsubscribed only when no consumer still wants it.
* Over the 3,000 cap, the lowest-priority tokens are dropped (logged).
* On every (re)connect the hub re-applies the *current* desired state and
  unsubscribes anything else, so stale tokens never come back.
* Socket calls are made only while connected (a failed KiteTicker
  subscribe() closes the socket); otherwise the state is applied on connect.
* Raw ticks fan out to every consumer; consumers filter to their own tokens
  exactly as before. One consumer raising never affects another.
* New daily token mid-session: set_access_token() swaps in a fresh
  KiteTicker (the token is baked into its URL), detaches and closes the old
  one, and the normal on-connect reconcile restores every subscription.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger("finance_suite.core.tickhub")

MODE_LTP = "ltp"
MODE_QUOTE = "quote"
MODE_FULL = "full"
_MODE_RANK = {MODE_LTP: 0, MODE_QUOTE: 1, MODE_FULL: 2}

KITE_MAX_SUBSCRIPTIONS = 3000

# Lower number = more important when the 3,000 cap forces drops.
PRIORITY_POSITIONS = 0     # instruments the user owns: always streamed first
PRIORITY_CANDIDATES = 10   # Consolidation candidates
PRIORITY_SCAN = 20         # 5YearHigh market scan (already NSE-first ordered)


@dataclass(frozen=True)
class SubscriptionGroup:
    tokens: Sequence[int]          # most important first
    mode: str = MODE_QUOTE
    priority: int = PRIORITY_SCAN


@dataclass
class TickConsumer:
    """Callbacks mirror KiteTicker's: the first argument is the ticker (ws)."""
    on_ticks: Callable
    on_connect: Optional[Callable] = None
    on_close: Optional[Callable] = None
    on_error: Optional[Callable] = None
    on_reconnect: Optional[Callable] = None
    on_noreconnect: Optional[Callable] = None


def _default_ticker_factory(api_key, access_token, **kwargs):
    from kiteconnect import KiteTicker
    return KiteTicker(api_key, access_token, **kwargs)


def _default_call_in_reactor(fn) -> bool:
    """Run fn on the Twisted reactor thread (socket calls are not thread-safe).
    Returns False if the reactor isn't running, so the caller can start it."""
    from twisted.internet import reactor
    if not reactor.running:
        return False
    reactor.callFromThread(fn)
    return True


def _default_is_current_token(token: str) -> bool:
    """Only switch to the newest token saved today, never back to an older
    one an app may still hold (that would break the feed for every app)."""
    from .kite_auth import load_access_token
    current = load_access_token()
    return current is None or current == token


_CALLBACKS = ("on_ticks", "on_connect", "on_close", "on_error", "on_reconnect", "on_noreconnect")


class TickHub:
    def __init__(self, api_key: str, max_tokens: int = KITE_MAX_SUBSCRIPTIONS,
                 ticker_factory: Callable = _default_ticker_factory,
                 start_thread: Callable[[Callable], None] = None,
                 call_in_reactor: Callable[[Callable], bool] = _default_call_in_reactor,
                 is_current_token: Callable[[str], bool] = _default_is_current_token):
        self._api_key = api_key
        self._is_current_token = is_current_token
        self._call_in_reactor = call_in_reactor
        self._token: Optional[str] = None
        self._max_tokens = max_tokens
        self._factory = ticker_factory
        self._start_thread = start_thread or (lambda fn: threading.Thread(target=fn, daemon=True).start())

        self._lock = threading.RLock()
        self._consumers: Dict[str, TickConsumer] = {}
        self._consumer_snapshot: Tuple[TickConsumer, ...] = ()   # lock-free read on the tick path
        self._groups: Dict[str, Dict[str, SubscriptionGroup]] = {}
        self._ticker = None
        self._connected = False
        self._dropped: List[int] = []
        self.last_error: Optional[str] = None

    # ── consumers ────────────────────────────────────────────────────────────
    def register(self, consumer_id: str, consumer: TickConsumer) -> None:
        with self._lock:
            self._consumers[consumer_id] = consumer
            self._groups.setdefault(consumer_id, {})
            self._consumer_snapshot = tuple(self._consumers.values())

    def unregister(self, consumer_id: str) -> bool:
        with self._lock:
            self._consumers.pop(consumer_id, None)
            self._groups.pop(consumer_id, None)
            self._consumer_snapshot = tuple(self._consumers.values())
            return self._reconcile()

    def set_subscriptions(self, consumer_id: str, groups: Mapping[str, SubscriptionGroup]) -> bool:
        """Replace everything this consumer wants. Returns False if a socket call failed."""
        for g in groups.values():
            if g.mode not in _MODE_RANK:
                raise ValueError(f"unknown Kite mode {g.mode!r}")
        with self._lock:
            if consumer_id not in self._consumers:
                raise KeyError(f"consumer {consumer_id!r} is not registered")
            self._groups[consumer_id] = {name: SubscriptionGroup(tuple(g.tokens), g.mode, g.priority)
                                         for name, g in groups.items()}
            return self._reconcile()

    def clear(self, consumer_id: str) -> bool:
        with self._lock:
            if consumer_id in self._groups:
                self._groups[consumer_id] = {}
            return self._reconcile()

    # ── connection ───────────────────────────────────────────────────────────
    def start(self, access_token: str) -> bool:
        """Open the shared socket once per process. Calling it again with the
        same token is a no-op; with a new token it switches (see set_access_token)."""
        with self._lock:
            if self._ticker is not None:
                if access_token and access_token != self._token and self._is_current_token(access_token):
                    return self._rotate(access_token)
                return True
            ticker = self._make_ticker(access_token)
            if ticker is None:
                return False
            self._ticker, self._token = ticker, access_token
        # Same as both apps did before: KiteTicker.connect(threaded=True) on a
        # daemon thread; KiteTicker starts the reactor only if it isn't running.
        self._start_thread(lambda: ticker.connect(threaded=True))
        logger.info("TickHub: shared Kite WebSocket starting")
        return True

    def set_access_token(self, access_token: str) -> bool:
        """A new daily token arrived (pasted, or KiteLogin run mid-session).
        If the socket is open with a different token, switch it over so the
        live feed survives the old token's expiry. No-op if not started yet
        (the next start() uses the token) or if the token is unchanged."""
        if not access_token:
            return False
        with self._lock:
            if self._ticker is None or access_token == self._token:
                return True
            if not self._is_current_token(access_token):
                logger.info("TickHub: ignoring an older Kite token; keeping the current one")
                return True
            return self._rotate(access_token)

    @property
    def access_token(self) -> Optional[str]:
        return self._token

    def _make_ticker(self, access_token):
        try:
            ticker = self._factory(
                self._api_key, access_token,
                reconnect=True, reconnect_max_tries=50,
                reconnect_max_delay=60, connect_timeout=30,
            )
        except ImportError as e:
            self.last_error = f"kiteconnect not installed: {e}"
            logger.error(self.last_error)
            return None
        for cb in _CALLBACKS:
            setattr(ticker, cb, getattr(self, f"_{cb}"))
        return ticker

    def _rotate(self, access_token) -> bool:
        """Swap in a new KiteTicker for the new token. Caller holds the lock."""
        new = self._make_ticker(access_token)
        if new is None:
            return False
        old = self._ticker
        # Detach first: the old socket's close must not reach consumers as a
        # "connection dropped", and its late ticks/callbacks must be ignored.
        for cb in _CALLBACKS:
            setattr(old, cb, None)
        self._ticker, self._token, self._connected = new, access_token, False

        def _swap():
            try:
                old.close()
            except Exception:
                logger.exception("TickHub: error closing the previous Kite socket")
            new.connect(threaded=True)      # reactor already running: just opens the socket

        if not self._call_in_reactor(_swap):
            # Reactor not running (e.g. the first socket never came up): start as on first use.
            self._start_thread(_swap)
        logger.info("TickHub: new Kite token; switching the shared WebSocket over")
        return True

    @property
    def is_started(self) -> bool:
        return self._ticker is not None

    @property
    def is_connected(self) -> bool:
        return self._connected

    # ── introspection (tests, status UI) ─────────────────────────────────────
    def desired(self) -> Dict[int, str]:
        with self._lock:
            return dict(self._compute_desired()[0])

    def subscribed(self) -> Dict[int, str]:
        """What the socket is subscribed to right now (KiteTicker's own record)."""
        with self._lock:
            return dict(getattr(self._ticker, "subscribed_tokens", {}) or {})

    @property
    def dropped(self) -> List[int]:
        return list(self._dropped)

    # ── reconciliation ───────────────────────────────────────────────────────
    def _compute_desired(self) -> Tuple[Dict[int, str], List[int]]:
        best_rank: Dict[int, Tuple[int, int]] = {}
        mode: Dict[int, str] = {}
        for groups in self._groups.values():
            for g in groups.values():
                for idx, tok in enumerate(g.tokens):
                    rank = (g.priority, idx)
                    if tok not in best_rank or rank < best_rank[tok]:
                        best_rank[tok] = rank
                    if tok not in mode or _MODE_RANK[g.mode] > _MODE_RANK[mode[tok]]:
                        mode[tok] = g.mode
        ordered = sorted(best_rank, key=lambda t: (best_rank[t], t))
        kept, dropped = ordered[:self._max_tokens], ordered[self._max_tokens:]
        return {t: mode[t] for t in kept}, dropped

    def _reconcile(self, full: bool = False) -> bool:
        """Bring the socket in line with the desired state. Caller holds the lock."""
        desired, dropped = self._compute_desired()
        if dropped != self._dropped:
            if dropped:
                logger.warning(f"TickHub: {len(dropped)} tokens over the {self._max_tokens}-instrument "
                               f"cap not streamed (lowest priority dropped)")
            self._dropped = dropped
        if not (self._connected and self._ticker is not None):
            return True   # applied on (re)connect

        current = dict(getattr(self._ticker, "subscribed_tokens", {}) or {})
        to_unsub = sorted(t for t in current if t not in desired)
        if full:
            # Fresh connection: the server has nothing yet. Send the full state.
            changes = dict(desired)
        else:
            changes = {t: m for t, m in desired.items() if current.get(t) != m}
        new_tokens = {t for t in changes if t not in current}

        try:
            if to_unsub:
                self._ticker.unsubscribe(to_unsub)
            by_mode: Dict[str, List[int]] = {}
            for t, m in changes.items():
                by_mode.setdefault(m, []).append(t)
            for m in sorted(by_mode, key=_MODE_RANK.get):
                toks = by_mode[m]
                subs = toks if full else [t for t in toks if t in new_tokens]
                if subs:
                    self._ticker.subscribe(subs)
                self._ticker.set_mode(m, toks)   # subscribe() records QUOTE; always fix the mode
            return True
        except Exception as e:
            # KiteTicker closes the socket on a failed send; reconnect re-applies state.
            self.last_error = f"subscription update failed: {e}"
            logger.error(f"TickHub: {self.last_error}")
            return False

    # ── KiteTicker callbacks (reactor thread) ────────────────────────────────
    def _on_connect(self, ws, response):
        with self._lock:
            if ws is not self._ticker:
                return       # a replaced socket; ignore
            self._connected = True
            self._reconcile(full=True)
            n = len(self._compute_desired()[0])
        logger.info(f"TickHub: connected — {n} instruments subscribed")
        self._fanout("on_connect", ws, response)

    def _on_close(self, ws, code, reason):
        self._connected = False
        self._fanout("on_close", ws, code, reason)

    def _on_error(self, ws, code, reason):
        self._fanout("on_error", ws, code, reason)

    def _on_reconnect(self, ws, attempt):
        self._fanout("on_reconnect", ws, attempt)

    def _on_noreconnect(self, ws):
        self._connected = False
        self._fanout("on_noreconnect", ws)

    def _on_ticks(self, ws, ticks):
        for c in self._consumer_snapshot:
            try:
                c.on_ticks(ws, ticks)
            except Exception:
                logger.exception("TickHub: consumer on_ticks raised (other consumers unaffected)")

    def _fanout(self, name, *args):
        for c in self._consumer_snapshot:
            cb = getattr(c, name, None)
            if cb is None:
                continue
            try:
                cb(*args)
            except Exception:
                logger.exception(f"TickHub: consumer {name} raised (other consumers unaffected)")


# ── process-wide instance ────────────────────────────────────────────────────
_hub: Optional[TickHub] = None
_hub_lock = threading.Lock()


def get_hub() -> TickHub:
    """The one TickHub for this process (created on first use)."""
    global _hub
    with _hub_lock:
        if _hub is None:
            from .kite_auth import KITE_API_KEY
            _hub = TickHub(KITE_API_KEY)
        return _hub
