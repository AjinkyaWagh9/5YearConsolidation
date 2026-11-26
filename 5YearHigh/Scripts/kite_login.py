"""
5YearHigh Pro — Kite Connect Daily Login
==========================================
Run this once each morning before starting main.py.

    python3 kite_login.py

Opens Zerodha login in your browser, auto-captures the request token
via a local redirect server, exchanges it for an access token, and
saves it to data/access_token.json for the app to use.

Also re-caches all NSE + BSE instrument tokens — required whenever
the instrument format has changed or tokens are missing.
"""

import json
import time
import threading
import webbrowser
import logging
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
logger = logging.getLogger("kite_login")

# ── Import project config ────────────────────────────────────────────────────
import sys
sys.path.insert(0, str(Path(__file__).parent))

from config import KITE_API_KEY, KITE_API_SECRET, save_access_token, is_configured

REDIRECT_HOST = "127.0.0.1"
REDIRECT_PORT = 8080

captured_token = None


class TokenCaptureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        global captured_token
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        if "request_token" in params:
            captured_token = params["request_token"][0]
            self.send_response(200)
            self.send_header("Content-type", "text/html")
            self.end_headers()
            self.wfile.write(b"""
                <html>
                <body style="background:#0D1117;color:#3FB950;font-family:monospace;
                             display:flex;align-items:center;justify-content:center;
                             height:100vh;margin:0;font-size:1.4em;">
                  <div style="text-align:center">
                    <div style="font-size:3em">&#10003;</div>
                    <div>Login successful &mdash; you can close this tab</div>
                    <div style="font-size:0.7em;color:#8B949E;margin-top:12px;">
                        5YearHigh Pro is now authenticated
                    </div>
                  </div>
                </body>
                </html>
            """)
        else:
            self.send_response(400)
            self.end_headers()

    def log_message(self, format, *args):
        pass  # Suppress server log noise


def login():
    global captured_token

    if not is_configured():
        print("\n❌  API credentials not set.")
        print("    Open config.py and fill in KITE_API_KEY and KITE_API_SECRET.\n")
        return False

    try:
        from kiteconnect import KiteConnect
    except ImportError:
        print("\n❌  kiteconnect not installed.")
        print("    Run: pip3 install kiteconnect\n")
        return False

    kite = KiteConnect(api_key=KITE_API_KEY)

    # Start local redirect server BEFORE opening browser
    server = HTTPServer((REDIRECT_HOST, REDIRECT_PORT), TokenCaptureHandler)
    server.timeout = 120

    print()
    print("=" * 58)
    print("  5YearHigh Pro — Zerodha Kite Login")
    print("=" * 58)
    print(f"\n  Redirect URL in your Kite app must be set to:")
    print(f"  http://{REDIRECT_HOST}:{REDIRECT_PORT}/\n")
    print("  Opening Zerodha login in your browser…")

    time.sleep(0.5)
    webbrowser.open(kite.login_url())

    print("  Complete the login (credentials + TOTP) in the browser.")
    print("  Waiting for redirect…\n")

    server.handle_request()
    server.server_close()

    if not captured_token:
        print("❌  No token received. Did you complete the login?")
        return False

    print(f"  ✅ Token captured ({len(captured_token)} chars)")

    # Exchange request token for access token
    try:
        data         = kite.generate_session(captured_token, api_secret=KITE_API_SECRET)
        access_token = data["access_token"]
        save_access_token(access_token)
        kite.set_access_token(access_token)
    except Exception as e:
        print(f"\n❌  Token exchange failed: {e}\n")
        return False

    try:
        profile = kite.profile()
        print(f"  ✅ Logged in as: {profile['user_name']} ({profile['email']})")
    except Exception:
        print("  ✅ Access token saved (could not fetch profile)")

    # Cache instruments for BOTH NSE and BSE
    print("\n  Caching instrument tokens (NSE + BSE)…")
    try:
        from db import save_instruments, init_db
        init_db()

        nse_instruments = [i for i in kite.instruments("NSE") if i.get("instrument_type") == "eq"]
        save_instruments(nse_instruments)
        print(f"  ✅ NSE: {len(nse_instruments):,} instruments cached")

        bse_instruments = [i for i in kite.instruments("BSE") if i.get("instrument_type") == "eq"]
        save_instruments(bse_instruments)
        print(f"  ✅ BSE: {len(bse_instruments):,} instruments cached")

    except Exception as e:
        print(f"  ⚠️  Instrument caching failed: {e}")
        print("     The app will attempt to cache on first use.")

    print()
    print("=" * 58)
    print("  Ready! Run:  python3 main.py")
    print("=" * 58)
    print()
    return True


if __name__ == "__main__":
    login()