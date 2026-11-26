"""
FakeKiteTicker: reproduces the parts of kiteconnect.KiteTicker (v5) that the
TickHub relies on, and models what the Kite *server* sees, so tests can
assert real end-state (token -> mode) rather than which calls were made.

Mirrored library behaviour (see kiteconnect/ticker.py):
* subscribe() records every token as MODE_QUOTE; set_mode() records the mode.
* A failed send closes the socket and re-raises.
* On a reconnect, on_connect fires BEFORE the library's own resubscribe()
  of its subscribed_tokens record (autobahn onConnect precedes onOpen).
"""

MODE_LTP, MODE_QUOTE, MODE_FULL = "ltp", "quote", "full"


class _WS:
    pass


class FakeKiteTicker:
    MODE_LTP, MODE_QUOTE, MODE_FULL = MODE_LTP, MODE_QUOTE, MODE_FULL
    instances = []

    def __init__(self, api_key, access_token, **kwargs):
        self.api_key, self.access_token, self.kwargs = api_key, access_token, kwargs
        self.ws = None
        self.subscribed_tokens = {}      # the library's own record
        self.server = {}                 # what Kite's server has: token -> mode
        self.sent = []                   # (action, payload) log
        self._is_first_connect = True
        self.connect_calls = 0
        self.fail_next_send = False
        self.closed = False
        for cb in ("on_ticks", "on_open", "on_close", "on_error", "on_connect",
                   "on_reconnect", "on_noreconnect"):
            setattr(self, cb, None)
        FakeKiteTicker.instances.append(self)

    # ── library API ──
    def connect(self, threaded=False, **_):
        self.connect_calls += 1

    def _send(self, action, payload):
        if self.ws is None or self.fail_next_send:
            self.fail_next_send = False
            self._close()
            raise RuntimeError(f"send failed: {action}")
        self.sent.append((action, payload))

    def subscribe(self, tokens):
        self._send("subscribe", list(tokens))
        for t in tokens:
            self.server.setdefault(t, MODE_QUOTE)      # Kite's default mode
            self.subscribed_tokens[t] = MODE_QUOTE
        return True

    def unsubscribe(self, tokens):
        self._send("unsubscribe", list(tokens))
        for t in tokens:
            self.server.pop(t, None)
            self.subscribed_tokens.pop(t, None)
        return True

    def set_mode(self, mode, tokens):
        self._send("mode", (mode, list(tokens)))
        for t in tokens:
            if t in self.server:
                self.server[t] = mode
            self.subscribed_tokens[t] = mode
        return True

    def resubscribe(self):
        modes = {}
        for t, m in self.subscribed_tokens.items():
            modes.setdefault(m, []).append(t)
        for m, toks in modes.items():
            self.subscribe(toks)
            self.set_mode(m, toks)

    def close(self, code=None, reason=None):      # KiteTicker.close: stop retrying, close socket
        self.closed = True
        self._close()

    def _close(self):
        was_open = self.ws is not None
        self.ws = None
        if was_open and self.on_close:
            self.on_close(self, 1006, "closed")

    # ── test drivers ──
    def sim_connect(self):
        """New TCP/WebSocket session: server state starts empty."""
        self.ws = _WS()
        self.server = {}
        if self.on_connect:
            self.on_connect(self, {})
        if not self._is_first_connect:
            self.resubscribe()
        self._is_first_connect = False

    def sim_drop(self):
        self._close()

    def sim_ticks(self, ticks):
        if self.on_ticks:
            self.on_ticks(self, ticks)
