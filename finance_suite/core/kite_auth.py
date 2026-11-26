"""
Shared Zerodha Kite authentication for every app in the suite.

* Credentials: environment variables KITE_API_KEY / KITE_API_SECRET, else
  finance_suite/core/kite_secrets.py (git-ignored; see kite_secrets.example.py).
* One shared access-token file, so a single daily login serves both apps.
  Each app passes its legacy per-app token file as a mirror/fallback, which
  keeps older standalone builds working on the same day (rollback safety).
* run_browser_login(): the browser + local-redirect login flow formerly
  duplicated in each app's kite_login.py.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Iterable, Optional

logger = logging.getLogger("finance_suite.core.kite_auth")

# ── Credentials ──────────────────────────────────────────────────────────────
try:
    from . import kite_secrets as _kite_secrets
except ImportError:
    _kite_secrets = None

_PLACEHOLDER_KEY = "your_api_key_here"
_PLACEHOLDER_SECRET = "your_api_secret_here"

KITE_API_KEY = os.environ.get("KITE_API_KEY") or getattr(_kite_secrets, "KITE_API_KEY", _PLACEHOLDER_KEY)
KITE_API_SECRET = os.environ.get("KITE_API_SECRET") or getattr(_kite_secrets, "KITE_API_SECRET", _PLACEHOLDER_SECRET)


def is_configured() -> bool:
    """True when real (non-empty, non-placeholder) API credentials are set."""
    return bool(
        KITE_API_KEY
        and KITE_API_SECRET
        and KITE_API_KEY != _PLACEHOLDER_KEY
        and KITE_API_SECRET != _PLACEHOLDER_SECRET
    )


# ── Shared data directory ────────────────────────────────────────────────────
def _default_suite_dir() -> Path:
    override = os.environ.get("FINANCE_SUITE_DATA_DIR")
    if override:
        return Path(override)
    if getattr(sys, "frozen", False):
        if sys.platform == "win32":
            return Path(os.environ.get("APPDATA", str(Path.home()))) / "FinanceSuite"
        if sys.platform == "darwin":
            return Path.home() / "Library" / "Application Support" / "FinanceSuite"
        return Path.home() / ".finance_suite"
    return Path(__file__).resolve().parents[2] / "data"   # repo/data (git-ignored)


SUITE_DATA_DIR = _default_suite_dir()
SHARED_TOKEN_FILE = SUITE_DATA_DIR / "access_token.json"


# ── Access token store ───────────────────────────────────────────────────────
def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, path)   # atomic on Windows and POSIX: readers never see a half-written file


def save_access_token(access_token: str, mirror_files: Iterable[Path] = (),
                      token_file: Optional[Path] = None) -> None:
    """Save today's token to the shared file, plus each legacy mirror file."""
    payload = {
        "access_token": access_token,
        "timestamp": time.time(),
        "date": time.strftime("%Y-%m-%d"),
    }
    primary = Path(token_file or SHARED_TOKEN_FILE)
    _write_json_atomic(primary, payload)
    for mirror in mirror_files:
        mirror = Path(mirror)
        if mirror == primary:
            continue
        try:
            _write_json_atomic(mirror, payload)
        except OSError as e:   # a mirror is best-effort; the shared file is authoritative
            logger.warning(f"Could not mirror access token to {mirror}: {e}")


def _read_token(path: Path) -> Optional[dict]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not data.get("access_token"):
        return None
    return data


def load_access_token(legacy_files: Iterable[Path] = (),
                      token_file: Optional[Path] = None) -> Optional[str]:
    """
    Return today's access token, or None if none is valid.

    Looks at the shared file and each legacy per-app file; among the tokens
    dated today, the most recently saved one wins (a newer login supersedes
    an older one regardless of which app performed it).
    """
    today = time.strftime("%Y-%m-%d")
    best: Optional[dict] = None
    for path in [Path(token_file or SHARED_TOKEN_FILE), *map(Path, legacy_files)]:
        data = _read_token(path)
        if not data or data.get("date") != today:
            continue
        if best is None or float(data.get("timestamp") or 0) > float(best.get("timestamp") or 0):
            best = data
    return best["access_token"] if best else None


# ── Browser login flow ───────────────────────────────────────────────────────
REDIRECT_HOST = "127.0.0.1"
REDIRECT_PORT = 8080


def run_browser_login(app_title: str, mirror_files: Iterable[Path] = ()):
    """
    Interactive daily login: opens Zerodha in the browser, captures the
    request token on a local redirect server, exchanges it for an access
    token and saves it. Returns an authenticated KiteConnect, or None.
    """
    import webbrowser
    from http.server import HTTPServer, BaseHTTPRequestHandler
    from urllib.parse import urlparse, parse_qs

    if not is_configured():
        print("\n❌  API credentials not set.")
        print("    Copy finance_suite/core/kite_secrets.example.py to kite_secrets.py")
        print("    and fill in KITE_API_KEY and KITE_API_SECRET.\n")
        return None

    try:
        from kiteconnect import KiteConnect
    except ImportError:
        print("\n❌  kiteconnect not installed.")
        print("    Run: pip3 install kiteconnect\n")
        return None

    captured: dict = {}
    success_html = f"""
        <html>
        <body style="background:#0D1117;color:#3FB950;font-family:monospace;
                     display:flex;align-items:center;justify-content:center;
                     height:100vh;margin:0;font-size:1.4em;">
          <div style="text-align:center">
            <div style="font-size:3em">&#10003;</div>
            <div>Login successful &mdash; you can close this tab</div>
            <div style="font-size:0.7em;color:#8B949E;margin-top:12px;">
                {app_title} is now authenticated
            </div>
          </div>
        </body>
        </html>
    """.encode("utf-8")

    class TokenCaptureHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            params = parse_qs(urlparse(self.path).query)
            if "request_token" in params:
                captured["token"] = params["request_token"][0]
                self.send_response(200)
                self.send_header("Content-type", "text/html")
                self.end_headers()
                self.wfile.write(success_html)
            else:
                self.send_response(400)
                self.end_headers()

        def log_message(self, format, *args):
            pass  # Suppress server log noise

    kite = KiteConnect(api_key=KITE_API_KEY)

    # Start local redirect server BEFORE opening browser
    server = HTTPServer((REDIRECT_HOST, REDIRECT_PORT), TokenCaptureHandler)
    server.timeout = 120

    print()
    print("=" * 58)
    print(f"  {app_title} — Zerodha Kite Login")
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

    request_token = captured.get("token")
    if not request_token:
        print("❌  No token received. Did you complete the login?")
        return None

    print(f"  ✅ Token captured ({len(request_token)} chars)")

    # Exchange request token for access token
    try:
        data = kite.generate_session(request_token, api_secret=KITE_API_SECRET)
        access_token = data["access_token"]
        save_access_token(access_token, mirror_files=mirror_files)
        kite.set_access_token(access_token)
    except Exception as e:
        print(f"\n❌  Token exchange failed: {e}\n")
        return None

    try:
        profile = kite.profile()
        print(f"  ✅ Logged in as: {profile['user_name']} ({profile['email']})")
    except Exception:
        print("  ✅ Access token saved (could not fetch profile)")

    return kite
