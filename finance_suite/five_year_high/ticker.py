"""
5YearHigh Pro — Kite WebSocket Ticker (ticker.py)
===================================================
Real-time price feed via Kite WebSocket.

Key design decisions
--------------------
* The Kite WebSocket is owned by the process-wide TickHub
  (finance_suite/core/tickhub.py), shared with the other screener. This
  worker only *declares* its tokens (owned positions first, then the scan
  list); the hub unions every consumer's tokens, resolves modes, enforces the
  3,000 cap and re-applies the current state on every reconnect. The hub
  never stops the Twisted reactor (it cannot be restarted in-process).

* To switch exchanges or add BOTH mode: reload the maps and re-declare the
  tokens — the hub subscribes/unsubscribes only the difference.

* Tick batching: raw ticks arrive many times per second. We accumulate them
  in a dict and process every TICK_BATCH_MS ms on the Qt main thread.
"""

from __future__ import annotations

import logging
import time
import threading
from typing import Optional

from PySide6.QtCore import QObject, Signal, QTimer

from .config import KITE_API_KEY, is_liquidcase
from .db import (
    get_all_cached_for_exchange,
    get_all_instrument_tokens,
    init_db,
    get_all_stocks_from_db,
)
from .engine import check_proximity, check_volume
from ..core.tickhub import (
    get_hub, TickConsumer, SubscriptionGroup,
    MODE_QUOTE, PRIORITY_POSITIONS, PRIORITY_SCAN,
)

logger = logging.getLogger("5yearhigh.ticker")

TICK_BATCH_MS = 100   # screening 3000 symbols takes <2 ms — plenty of headroom

# Kite WebSocket hard limit on simultaneous subscriptions
# For BOTH mode we cap at this value: NSE first, then BSE fills the remainder
KITE_MAX_SUBSCRIPTIONS = 3000



class KiteTickerWorker(QObject):
    """
    Manages a persistent Kite WebSocket connection.

    The reactor runs once for the entire app lifetime. Exchange switches
    and BOTH-mode are handled by unsubscribing/resubscribing tokens, not
    by restarting the connection.

    Signals
    -------
    tick_update(symbol, price, volume, diff_pct, tag)
    alert_triggered(symbol, company, price, high_5y, diff_pct)
    row_added(result_dict)
    row_removed(symbol)
    ws_connected()
    ws_disconnected()
    ws_error(message)
    status_changed(message, color_key)
    """

    tick_update     = Signal(str, float, float, float, str)
    position_tick   = Signal(str, float)   # owned stocks — fires on EVERY tick
    alert_triggered = Signal(str, str, float, float, float)
    row_added       = Signal(dict)
    row_removed     = Signal(str)
    ws_connected    = Signal()
    ws_disconnected = Signal()
    ws_error        = Signal(str)
    status_changed  = Signal(str, str)

    def __init__(self, kite_session, exchange: str, parent=None, hub=None):
        super().__init__(parent)
        self.kite      = kite_session
        self.exchange  = exchange   # "NSE", "BSE", or "BOTH"
        self._hub      = hub        # None -> the process-wide TickHub on first use
        self._consumer_id = f"5yearhigh.ticker:{id(self):x}"
        self._registered = False
        self._started  = False      # this worker has opened/joined the shared socket
        self._running  = False

        self._cache_map:   dict[str, dict] = {}
        self._token_map:   dict[int, str]  = {}
        self._company_map: dict[str, str]  = {}
        self._exchange_map: dict[str, str] = {}  # symbol → exchange

        self._pending_ticks: dict[int, dict] = {}
        self._tick_lock = threading.Lock()
        self._active_symbols: dict[str, str] = {}
        self._active_lock = threading.Lock()       # guards _active_symbols
        self._maps_lock  = threading.Lock()        # guards map dicts during rebuild
        self._position_symbols: set[str] = set()   # owned — always get ticks

        self._batch_timer = QTimer()
        self._batch_timer.setInterval(TICK_BATCH_MS)
        self._batch_timer.timeout.connect(self._process_batch)

    # =========================================================================
    # PUBLIC API
    # =========================================================================

    def set_kite_session(self, kite_session):
        """A new Kite session (e.g. today's token pasted mid-session). If the
        shared socket is already open with an older token, it switches over."""
        self.kite = kite_session
        token = getattr(kite_session, "access_token", None)
        if self._started and token:
            self.hub.set_access_token(token)

    def set_position_symbols(self, symbols: set[str]):
        """Symbols with open positions — they receive position_tick on every
        price change, even when they fail the proximity screen."""
        with self._maps_lock:
            new_symbols = set(symbols) - self._position_symbols
            changed = set(symbols) != self._position_symbols
            self._position_symbols = set(symbols)

            if self._started and self._running and changed:
                exchanges = ["NSE", "BSE"] if self.exchange == "BOTH" else [self.exchange]
                added = 0
                for exch in exchanges:
                    tok_map = get_all_instrument_tokens(list(new_symbols), exch) if new_symbols else {}
                    for sym, token in tok_map.items():
                        if token not in self._token_map:
                            self._token_map[token] = sym
                            self._exchange_map[sym] = exch
                            added += 1

                # Re-declare even with no new tokens: a symbol that became an
                # owned position moves to the top-priority group.
                if self._push_subscriptions():
                    if added:
                        logger.info(f"Dynamically subscribed to {added} new position tokens")
                else:
                    logger.error(f"Failed to dynamically subscribe: {self.hub.last_error}")

    def update_lookback_days(self, lookback_days: int, precomputed_map: dict[str, dict] | None = None):
        """Update cache map with newly calculated lookback highs without disconnecting the WebSocket."""
        if precomputed_map:
            new_cache_map = dict(precomputed_map)
        else:
            from .db import recompute_cached_highs, get_all_cached_for_exchange
            recompute_cached_highs(lookback_days)
            exchanges = ["NSE", "BSE"] if self.exchange == "BOTH" else [self.exchange]
            new_cache_map = {}
            for exch in exchanges:
                cache = get_all_cached_for_exchange(exch)
                if cache:
                    new_cache_map.update(cache)
        if new_cache_map:
            new_cache_map = {s: v for s, v in new_cache_map.items() if not is_liquidcase(s)}
            with self._maps_lock:
                self._cache_map.update(new_cache_map)
            logger.info(f"Ticker cache reloaded with {len(new_cache_map)} stocks for lookback {lookback_days} days")

    def connect(self) -> bool:
        """Load cache + tokens, open (or join) the shared WebSocket."""
        init_db()

        ok = self._load_maps(self.exchange)
        if not ok:
            return False

        self._running = True
        n = len(self._token_map)
        self._ensure_registered()

        if self._started or self.hub.is_started:
            # Joining an open socket: if our session has today's newer token,
            # switch the shared socket to it (no-op if same or older).
            self.hub.set_access_token(getattr(self.kite, "access_token", None))
            # Shared socket already exists — declare tokens without restarting
            self._started = True
            if not self._push_subscriptions():
                logger.error(f"Resubscribe failed: {self.hub.last_error}")
                self.ws_error.emit(f"Resubscribe failed: {self.hub.last_error}")
                return False
            # Restart batch timer if stopped by a previous disconnect()
            if not self._batch_timer.isActive():
                self._batch_timer.start()
            if self.hub.is_connected:
                self.ws_connected.emit()
                self.status_changed.emit(f"● Live  —  {n:,} instruments", "green")
                logger.info(f"Resubscribed {n} tokens on existing connection")
            else:
                # Socket is (re)connecting; the hub applies the tokens on connect
                self.status_changed.emit("Connecting to Kite WebSocket…", "yellow")
        else:
            self._push_subscriptions()   # recorded now, applied when the socket connects
            if not self.hub.start(self.kite.access_token):
                self.ws_error.emit("kiteconnect not installed — run: pip install kiteconnect")
            else:
                self._started = True
                self.status_changed.emit("Connecting to Kite WebSocket…", "yellow")

        self._batch_timer.start()
        return True

    def change_exchange(self, new_exchange: str) -> bool:
        """
        Switch subscriptions to new_exchange without restarting the reactor.
        new_exchange: "NSE", "BSE", or "BOTH"
        """
        if not self._started:
            self.exchange = new_exchange
            return self.connect()

        with self._active_lock:
            self._active_symbols.clear()
        self.exchange = new_exchange
        self._running = True   # reset after disconnect

        with self._maps_lock:
            ok = self._load_maps(new_exchange)
        if not ok:
            # As before: the old exchange's tokens stop streaming on failure
            self.hub.clear(self._consumer_id)
            return False

        # The hub subscribes/unsubscribes only the difference
        if not self._push_subscriptions():
            logger.error(f"Resubscribe failed: {self.hub.last_error}")
            return False

        # Restart batch timer (was stopped by disconnect())
        if not self._batch_timer.isActive():
            self._batch_timer.start()

        n = len(self._token_map)
        self.ws_connected.emit()
        self.status_changed.emit(f"● Live  —  {n:,} instruments ({new_exchange})", "green")
        logger.info(f"Switched to {new_exchange}: {n} tokens")
        return True

    def disconnect(self):
        """
        Logical disconnect: withdraw this worker's tokens so no ticks are
        processed. The shared WebSocket and Twisted reactor stay alive (the
        other screener may still be streaming; the reactor cannot restart).
        """
        self._running = False
        self._batch_timer.stop()
        with self._active_lock:
            self._active_symbols.clear()

        if self._started:
            if not self.hub.clear(self._consumer_id):
                logger.debug(f"Unsubscribe on disconnect: {self.hub.last_error}")

        self.ws_disconnected.emit()
        self.status_changed.emit("● Disconnected", "muted")
        logger.info("Ticker disconnected (unsubscribed, reactor kept alive)")

    # =========================================================================
    # INTERNAL — TickHub plumbing
    # =========================================================================

    @property
    def hub(self):
        if self._hub is None:
            self._hub = get_hub()
        return self._hub

    def _ensure_registered(self):
        if not self._registered:
            self.hub.register(self._consumer_id, TickConsumer(
                on_ticks=self._on_ticks,
                on_connect=self._on_connect,
                on_close=self._on_close,
                on_error=self._on_error,
                on_reconnect=self._on_reconnect,
                on_noreconnect=self._on_noreconnect,
            ))
            self._registered = True

    def _push_subscriptions(self) -> bool:
        """Declare this worker's tokens: owned positions first (never dropped
        before anything else), then the scan list in load order (NSE first)."""
        token_map = dict(self._token_map)
        positions = set(self._position_symbols)
        pos_tokens  = [t for t, s in token_map.items() if s in positions]
        scan_tokens = [t for t, s in token_map.items() if s not in positions]
        return self.hub.set_subscriptions(self._consumer_id, {
            "positions": SubscriptionGroup(pos_tokens, MODE_QUOTE, PRIORITY_POSITIONS),
            "scan":      SubscriptionGroup(scan_tokens, MODE_QUOTE, PRIORITY_SCAN),
        })

    # =========================================================================
    # INTERNAL — map loading
    # =========================================================================

    def _load_maps(self, exchange: str) -> bool:
        """Load cache and token maps for the given exchange(s)."""
        exchanges = ["NSE", "BSE"] if exchange == "BOTH" else [exchange]

        new_cache_map    = {}
        new_token_map    = {}
        new_company_map  = {}
        new_exchange_map = {}

        for exch in exchanges:
            stocks = get_all_stocks_from_db(exch)
            if not stocks:
                from .stocks import NSE_STOCKS, BSE_STOCKS
                stocks = NSE_STOCKS if exch == "NSE" else BSE_STOCKS
            cache     = get_all_cached_for_exchange(exch)
            if not cache:
                if len(exchanges) == 1:
                    self.ws_error.emit(
                        f"No {exch} cache — build the historical cache first."
                    )
                    return False
                continue   # BOTH mode: skip empty exchange
            company_lookup = {s: co for s, co in stocks}
            cache = {s: v for s, v in cache.items() if not is_liquidcase(s, company_lookup.get(s, ""))}
            sym_list  = [s for s in set(cache.keys()).union(self._position_symbols)
                         if s in self._position_symbols or not is_liquidcase(s, company_lookup.get(s, ""))]
            tok_map   = get_all_instrument_tokens(sym_list, exch)

            if not tok_map:
                if len(exchanges) == 1:
                    self.ws_error.emit(
                        f"No instrument tokens for {exch}.\n"
                        "Please re-login to Kite (🔐 Login to Kite button)."
                    )
                    return False
                else:
                    # BOTH mode — BSE tokens missing, warn but continue with NSE
                    logger.warning(
                        f"{exch} instrument tokens missing (old format). "
                        "Re-login to Kite to fix BSE. Continuing with NSE only."
                    )
                    self.ws_error.emit(
                        f"⚠️ {exch} tokens not found — please re-login to Kite "
                        f"to enable {exch} live feed. Continuing with other exchange."
                    )
                    continue

            n_tokens = len(tok_map)
            logger.info(f"{exch}: {n_tokens} instrument tokens loaded")
            new_cache_map.update(cache)
            new_token_map.update({v: k for k, v in tok_map.items()})
            new_company_map.update({s: co for s, co in stocks})
            new_exchange_map.update({s: exch for s in sym_list})

        if not new_token_map:
            self.ws_error.emit("No instrument tokens found for any exchange.")
            return False

        # Enforce Kite's subscription limit
        total = len(new_token_map)
        if total > KITE_MAX_SUBSCRIPTIONS:
            logger.warning(
                f"Total tokens ({total}) exceeds Kite limit ({KITE_MAX_SUBSCRIPTIONS}). "
                f"Trimming to {KITE_MAX_SUBSCRIPTIONS} — NSE prioritised."
            )
            # Keep all NSE tokens first, fill remainder with BSE
            nse_tokens = {t: s for t, s in new_token_map.items()
                          if new_exchange_map.get(s) == "NSE"}
            bse_tokens = {t: s for t, s in new_token_map.items()
                          if new_exchange_map.get(s) == "BSE"}

            remaining  = KITE_MAX_SUBSCRIPTIONS - len(nse_tokens)
            bse_subset = dict(list(bse_tokens.items())[:max(0, remaining)])

            new_token_map = {**nse_tokens, **bse_subset}

            # Trim other maps to match
            kept_symbols = set(new_token_map.values())
            new_cache_map    = {s: v for s, v in new_cache_map.items()
                                  if s in kept_symbols}
            new_exchange_map = {s: v for s, v in new_exchange_map.items()
                                  if s in kept_symbols}

            logger.info(
                f"Trimmed to {len(nse_tokens)} NSE + {len(bse_subset)} BSE = "
                f"{len(new_token_map)} total tokens"
            )
            self.status_changed.emit(
                f"BOTH mode: {len(nse_tokens)} NSE + {len(bse_subset)} BSE "
                f"(limit {KITE_MAX_SUBSCRIPTIONS})", "cyan"
            )

        # Atomic assignment protects _on_ticks running on the reactor thread
        self._cache_map    = new_cache_map
        self._token_map    = new_token_map
        self._company_map  = new_company_map
        self._exchange_map = new_exchange_map

        logger.info(
            f"Maps loaded for {exchange}: "
            f"{len(self._token_map)} tokens, {len(self._cache_map)} cached stocks"
        )
        return True

    # =========================================================================
    # WEBSOCKET CALLBACKS (fanned out by the TickHub, reactor thread)
    # =========================================================================

    def _on_connect(self, ws, response):
        # The hub has already (re)applied every consumer's current tokens.
        if not self._running:
            return
        n = len(self._token_map)
        logger.info(f"WebSocket connected — {n} instruments ({self.exchange})")
        self.ws_connected.emit()
        self.status_changed.emit(f"● Live  —  {n:,} instruments", "green")

    def _on_close(self, ws, code, reason):
        if not self._running:
            return
        logger.warning(f"WebSocket closed ({code}): {reason}")
        self.ws_disconnected.emit()
        self.status_changed.emit("● Connection dropped — reconnecting…", "yellow")

    def _on_error(self, ws, code, reason):
        if code == 1006:
            logger.warning("WebSocket 1006 (network drop) — auto-reconnect active")
        else:
            logger.error(f"WebSocket error: {code} {reason}")
            self.ws_error.emit(f"WebSocket error {code}: {reason}")
            self.status_changed.emit(f"● Error: {str(reason)[:40]}", "red")

    def _on_reconnect(self, ws, attempt: int):
        logger.info(f"Reconnecting — attempt {attempt}")
        self.status_changed.emit(f"● Reconnecting… (attempt {attempt})", "yellow")

    def _on_noreconnect(self, ws):
        logger.error("WebSocket exhausted reconnect attempts")
        self.ws_error.emit("WebSocket reconnect failed. Check your connection.")
        self.status_changed.emit("● Reconnect failed", "red")

    # =========================================================================
    # TICK HANDLING
    # =========================================================================

    def _on_ticks(self, ws, ticks: list[dict]):
        with self._tick_lock:
            for tick in ticks:
                token = tick.get("instrument_token")
                if token and token in self._token_map:
                    self._pending_ticks[token] = tick

    def _process_batch(self):
        if not self._running:
            return

        with self._tick_lock:
            batch = dict(self._pending_ticks)
            self._pending_ticks.clear()

        if not batch:
            return

        # Try to acquire maps lock non-blocking — skip this cycle if maps
        # are being rebuilt by change_exchange / _load_maps.
        if not self._maps_lock.acquire(blocking=False):
            # Put ticks back so they're processed next cycle
            with self._tick_lock:
                self._pending_ticks.update(batch)
            return
        try:
            token_map   = dict(self._token_map)
            cache_map   = dict(self._cache_map)
            company_map = dict(self._company_map)
            exchange_map = dict(self._exchange_map)
        finally:
            self._maps_lock.release()

        for token, tick in batch.items():
            symbol = token_map.get(token)
            if not symbol:
                continue

            price  = tick.get("last_price", 0.0)
            if price <= 0:
                continue

            # Owned stocks get their tick regardless of proximity screening
            if symbol in self._position_symbols:
                self.position_tick.emit(symbol, price)

            # Filter out LIQUIDCASE from live market scanner & alerts
            if is_liquidcase(symbol, company_map.get(symbol, "")):
                continue

            cached = cache_map.get(symbol)
            if not cached:
                continue

            volume = tick.get("volume_traded", tick.get("volume", 0))
            if volume <= 0:
                continue

            high_5y     = cached["high_5y"]
            vol_avg_10d = cached["vol_avg_10d"]

            proximity = check_proximity(price, high_5y)
            vol_check = check_volume(volume, price)

            if proximity["passed"]:
                tag      = "alert" if proximity["tag"] == "new_high" else "near"
                diff_pct = ((price - high_5y) / high_5y) * 100 if high_5y > 0 else 0.0

                with self._active_lock:
                    prev_tag = self._active_symbols.get(symbol)

                if prev_tag is None:
                    company  = company_map.get(symbol, symbol)
                    exchange = exchange_map.get(symbol, self.exchange)
                    result   = {
                        "exchange":            exchange,
                        "symbol":              symbol,
                        "company":             company,
                        "cmp":                 price,
                        "high_5y":             high_5y,
                        "high_date":           cached.get("high_date", ""),
                        "diff_pct":            diff_pct,
                        "turnover":            price * volume,
                        "tag":                 tag,
                        "proximity_tag":       proximity["tag"],
                        "proximity_label":     proximity["label"],
                        "proximity_threshold": proximity["threshold_passed"],
                        "distance_pct":        proximity["distance_pct"],
                        "volume_passed":       vol_check["passed"],
                        "volume_ratio":        vol_check.get("traded_value", 0),
                        "volume_label":        vol_check["label"],
                        "latest_volume":       volume,
                        "vol_avg_10d":         vol_avg_10d,
                        "std_20d_pct":         cached.get("std_20d_pct", 0.0) or 0.0,
                        "std_20d_pts":         cached.get("std_20d_pts", 0.0) or 0.0,
                    }
                    with self._active_lock:
                        self._active_symbols[symbol] = tag
                    self.row_added.emit(result)
                else:
                    with self._active_lock:
                        self._active_symbols[symbol] = tag
                    self.tick_update.emit(symbol, price, volume, diff_pct, tag)

                if tag == "alert" and prev_tag != "alert" and vol_check["passed"]:
                    company = company_map.get(symbol, symbol)
                    self.alert_triggered.emit(symbol, company, price, high_5y, diff_pct)

            else:
                with self._active_lock:
                    was_active = symbol in self._active_symbols
                    if was_active:
                        del self._active_symbols[symbol]
                if was_active:
                    self.row_removed.emit(symbol)