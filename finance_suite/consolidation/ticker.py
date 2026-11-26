"""
Consolidation — Kite WebSocket Ticker (ticker.py)
================================================
Manages live price streaming via Zerodha Kite Connect WebSocket for
qualifying consolidation candidates.

Features:
- Subscribes only candidates currently residing within their consolidation corridors (Option A).
- Updates CMP, Drop %, and Distance to Breakout % in real-time.
- Dispatches visual alert signals when a candidate approaches or breaches the upper base corridor boundary.
- The Kite WebSocket is owned by the process-wide TickHub
  (finance_suite/core/tickhub.py), shared with the other screener. This worker
  declares its candidate tokens (LTP); the hub resolves modes, never cuts
  another consumer's tokens, and re-applies current tokens on reconnect.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Dict, List, Optional, Any, Set
from PySide6.QtCore import QObject, Signal, QTimer

from .config import KITE_API_KEY, TICK_BATCH_MS, PROXIMITY_ALERT_PCT
from .db import get_instrument_tokens, init_db
from .engine import update_candidate_live
from ..core.tickhub import (
    get_hub, TickConsumer, SubscriptionGroup, MODE_LTP, PRIORITY_CANDIDATES,
)

logger = logging.getLogger("consolidation.ticker")



class ConsolidationTickerWorker(QObject):
    """
    Kite Ticker Worker for live monitoring of consolidating base candidates.

    Signals:
    --------
    candidate_updated(symbol, cmp, drop_pct, to_breakout_pct, stage)
    visual_alert(alert_dict)
    ws_connected()
    ws_disconnected()
    ws_error(message)
    status_changed(message, color_key)
    """

    candidate_updated = Signal(str, float, float, float, str)
    candidates_batch_updated = Signal(list)
    visual_alert = Signal(dict)
    ws_connected = Signal()
    ws_disconnected = Signal()
    ws_error = Signal(str)
    status_changed = Signal(str, str)

    def __init__(self, kite_session=None, parent=None, hub=None):
        super().__init__(parent)
        self.kite = kite_session
        self._hub = hub             # None -> the process-wide TickHub on first use
        self._consumer_id = f"consolidation.ticker:{id(self):x}"
        self._registered = False
        self._started = False       # this worker has opened/joined the shared socket
        self._running = False

        # Maps
        self._candidate_map: Dict[str, Dict[str, Any]] = {}
        self._token_to_symbol: Dict[int, str] = {}
        self._symbol_to_token: Dict[str, int] = {}
        self._alerted_symbols: Set[str] = set()

        self._pending_ticks: Dict[int, dict] = {}
        self._tick_lock = threading.Lock()
        self._maps_lock = threading.Lock()

        # Batch tick processor timer
        self._batch_timer = QTimer(self)
        self._batch_timer.setInterval(TICK_BATCH_MS)
        self._batch_timer.timeout.connect(self._process_batch)

    def set_kite_session(self, kite_session):
        """Update KiteConnect session object. If the shared socket is already
        open with an older token, it switches to this session's token."""
        self.kite = kite_session
        token = getattr(kite_session, "access_token", None)
        if self._started and token:
            self.hub.set_access_token(token)

    def subscribe_candidates(self, candidates: List[Dict[str, Any]]):
        """
        Subscribes qualifying candidates to the live WebSocket.
        Unsubscribes previous tokens if any.
        """
        init_db()
        symbols = [c["Symbol"] for c in candidates if "Symbol" in c]
        token_map = get_instrument_tokens(symbols, "NSE")

        with self._maps_lock:
            old_tokens = list(self._token_to_symbol.keys())
            new_token_to_sym = {token: sym for sym, token in token_map.items()}
            new_sym_to_token = {sym: token for sym, token in token_map.items()}
            new_cand_map = {c["Symbol"]: dict(c) for c in candidates}

            self._token_to_symbol = new_token_to_sym
            self._symbol_to_token = new_sym_to_token
            self._candidate_map = new_cand_map

            # Seed existing states so candidates already at or near breakout
            # don't fire an alert flood immediately on application startup
            for c in candidates:
                sym = c.get("Symbol")
                if not sym:
                    continue
                to_break = float(c.get("To Breakout %", 99.0))
                stage = str(c.get("Stage", ""))
                if to_break <= PROXIMITY_ALERT_PCT:
                    self._alerted_symbols.add(f"{sym}_APPROACHING_BREAKOUT")
                if to_break <= 0.0 or "Breakout" in stage:
                    self._alerted_symbols.add(f"{sym}_BREAKOUT")

        new_tokens = list(new_token_to_sym.keys())
        logger.info(f"Subscribing {len(new_tokens)} candidate tokens to Kite Ticker")

        if self._started and self._running:
            # Recorded even while the socket is still connecting; the hub
            # applies it on connect (previously such updates were lost).
            if self._push_subscriptions():
                if self.hub.is_connected:
                    self.status_changed.emit(f"● Live — {len(new_tokens)} candidates streaming", "green")
            else:
                logger.error(f"Error updating subscriptions: {self.hub.last_error}")
                self.ws_error.emit(f"Failed updating subscriptions: {self.hub.last_error}")

    def connect(self) -> bool:
        """Starts or joins the shared WebSocket."""
        if not self.kite or not getattr(self.kite, "access_token", None):
            self.ws_error.emit("Zerodha Kite not authenticated. Please log in.")
            self.status_changed.emit("● Kite Disconnected", "red")
            return False

        self._running = True
        n = len(self._token_to_symbol)
        self._ensure_registered()

        if self._started or self.hub.is_started:
            # Joining an open socket: if our session has today's newer token,
            # switch the shared socket to it (no-op if same or older).
            self.hub.set_access_token(getattr(self.kite, "access_token", None))
            self._started = True
            if not self._push_subscriptions():
                logger.error(f"Re-subscribe on existing ticker failed: {self.hub.last_error}")
                self.ws_error.emit(f"Re-subscribe failed: {self.hub.last_error}")
                return False
            if not self._batch_timer.isActive():
                self._batch_timer.start()
            if self.hub.is_connected:
                self.ws_connected.emit()
                self.status_changed.emit(f"● Live — {n} candidates streaming", "green")
            else:
                self.status_changed.emit("Connecting to Kite WebSocket…", "yellow")
            return True
        else:
            self._push_subscriptions()   # recorded now, applied when the socket connects
            if not self.hub.start(self.kite.access_token):
                self.ws_error.emit("kiteconnect library not installed.")
            else:
                self._started = True
                self.status_changed.emit("Connecting to Kite WebSocket…", "yellow")

        self._batch_timer.start()
        return True

    def disconnect(self):
        """Stops processing ticks and withdraws this worker's tokens; the shared
        socket and Twisted reactor stay alive for the other screener."""
        self._running = False
        self._batch_timer.stop()

        if self._started:
            if not self.hub.clear(self._consumer_id):
                logger.debug(f"Unsubscribe on disconnect: {self.hub.last_error}")

        self.ws_disconnected.emit()
        self.status_changed.emit("● Disconnected", "muted")

    def stop(self):
        """Alias for disconnect to support uniform worker cleanup."""
        self.disconnect()

    # ── TickHub plumbing ────────────────────────────────────────────────────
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
        with self._maps_lock:
            tokens = list(self._token_to_symbol.keys())
        return self.hub.set_subscriptions(self._consumer_id, {
            "candidates": SubscriptionGroup(tokens, MODE_LTP, PRIORITY_CANDIDATES),
        })

    # ── WebSocket callbacks (fanned out by the TickHub, reactor thread) ─────
    def _on_connect(self, ws, response):
        # The hub has already (re)applied every consumer's current tokens.
        if not self._running:
            return
        n = len(self._token_to_symbol)
        logger.info(f"Kite WebSocket connected — {n} tokens subscribed")
        self.ws_connected.emit()
        self.status_changed.emit(f"● Live — {n} candidates streaming", "green")

    def _on_close(self, ws, code, reason):
        if not self._running:
            return
        logger.warning(f"WebSocket closed ({code}): {reason}")
        self.ws_disconnected.emit()
        self.status_changed.emit("● Dropped — reconnecting…", "yellow")

    def _on_error(self, ws, code, reason):
        if code == 1006:
            logger.warning("WebSocket 1006 — auto-reconnecting")
        else:
            logger.error(f"WebSocket error: {code} {reason}")
            self.ws_error.emit(f"WebSocket error: {reason}")
            self.status_changed.emit("● Ticker Error", "red")

    def _on_reconnect(self, ws, attempt: int):
        logger.info(f"Reconnecting attempt {attempt}")
        self.status_changed.emit(f"● Reconnecting ({attempt})…", "yellow")

    def _on_noreconnect(self, ws):
        logger.error("WebSocket reconnect attempts exhausted")
        self.ws_error.emit("Kite WebSocket reconnect failed.")
        self.status_changed.emit("● Disconnected", "red")

    def _on_ticks(self, ws, ticks: List[dict]):
        with self._tick_lock:
            for tick in ticks:
                token = tick.get("instrument_token")
                if token and token in self._token_to_symbol:
                    self._pending_ticks[token] = tick

    def _process_batch(self):
        if not self._running:
            return

        with self._tick_lock:
            batch = dict(self._pending_ticks)
            self._pending_ticks.clear()

        if not batch:
            return

        with self._maps_lock:
            token_map = dict(self._token_to_symbol)
            candidate_map = dict(self._candidate_map)

        batch_updates = []
        for token, tick in batch.items():
            symbol = token_map.get(token)
            if not symbol or symbol not in candidate_map:
                continue

            price = tick.get("last_price", 0.0)
            if price <= 0:
                continue

            candidate = candidate_map[symbol]
            updated, alert_info = update_candidate_live(
                candidate, price, proximity_alert_pct=PROXIMITY_ALERT_PCT
            )
            candidate_map[symbol] = updated

            batch_updates.append((
                symbol,
                updated["CMP"],
                updated["Drop %"],
                updated["To Breakout %"],
                updated.get("To Peak %", 0.0),
                updated["Stage"],
            ))

            # Check for visual alert
            if alert_info:
                alert_key = f"{symbol}_{alert_info['type']}"
                if alert_key not in self._alerted_symbols:
                    self._alerted_symbols.add(alert_key)
                    self.visual_alert.emit(alert_info)

        with self._maps_lock:
            self._candidate_map.update(candidate_map)

        if batch_updates:
            self.candidates_batch_updated.emit(batch_updates)


# Backwards compatibility alias
FallenGiantsTickerWorker = ConsolidationTickerWorker