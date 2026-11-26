"""
5YearHigh Pro — News & Filings Fetcher (news_fetcher.py)
==========================================================
Fetches corporate announcements and board meetings from NSE.
Uses httpx with HTTP/2 and tenacity for resilience if available.
Falls back to urllib.request if httpx is not installed.
"""

import json
import logging
from datetime import datetime, timedelta
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from PySide6.QtCore import QThread, Signal

from .db import save_filings, close_thread_conn

logger = logging.getLogger("5yearhigh.news")

# ── Dependency Guards ────────────────────────────────────────────────────────
try:
    import httpx
    HAS_HTTPX = True
except ImportError:
    HAS_HTTPX = False

try:
    from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
    HAS_TENACITY = True
except ImportError:
    HAS_TENACITY = False

    # Dummy fallback decorator if tenacity is missing
    def retry(*args, **kwargs):
        def decorator(func):
            def wrapper(*a, **kw):
                return func(*a, **kw)
            return wrapper
        return decorator
    
    def stop_after_attempt(*args): pass
    def wait_exponential(*args, **kwargs): pass
    def retry_if_exception_type(*args): pass


# ── Circuit Breaker ──────────────────────────────────────────────────────────
class CircuitBreaker:
    def __init__(self, failure_threshold=3, cooldown_minutes=10):
        self.failures = 0
        self.threshold = failure_threshold
        self.cooldown = timedelta(minutes=cooldown_minutes)
        self.last_failure = None
        self.state = "CLOSED"  # CLOSED, OPEN, HALF_OPEN
    
    def check_state(self):
        if self.state == "OPEN":
            if datetime.now() - self.last_failure < self.cooldown:
                raise RuntimeError("Circuit breaker is OPEN — NSE likely blocking")
            self.state = "HALF_OPEN"
            
    def record_success(self):
        self.failures = 0
        self.state = "CLOSED"
        
    def record_failure(self):
        self.failures += 1
        self.last_failure = datetime.now()
        if self.failures >= self.threshold:
            self.state = "OPEN"

# Singleton breaker shared across all fetches
_breaker = CircuitBreaker()


# ── Session Manager ──────────────────────────────────────────────────────────
class NSESessionManager:
    def __init__(self):
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/117.0.0.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.nseindia.com/",
        }
        self.client = None
        if HAS_HTTPX:
            self.client = httpx.Client(
                http2=True,
                headers=self.headers,
                timeout=httpx.Timeout(10.0, connect=5.0),
                follow_redirects=True
            )
        self._warm_session()
    
    def _warm_session(self):
        """Minimal warming — just hit the main page once to get cookies. No retry."""
        url = "https://www.nseindia.com"
        try:
            if self.client:
                self.client.get(url, timeout=5)
            else:
                req = Request(url, headers=self.headers)
                urlopen(req, timeout=5)
        except Exception:
            pass  # Don't fail here; API call will reveal real issues
    
    def get(self, url: str) -> dict:
        """Fetch JSON data from url, handling re-warm on 401."""
        if self.client:
            resp = self.client.get(url)
            if resp.status_code in (401, 403):
                self._warm_session()
                resp = self.client.get(url)
            resp.raise_for_status()
            return resp.json()
        else:
            # urllib fallback
            req = Request(url, headers=self.headers)
            try:
                with urlopen(req, timeout=10.0) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except HTTPError as e:
                if e.code in (401, 403):
                    self._warm_session()
                    req = Request(url, headers=self.headers)
                    with urlopen(req, timeout=10.0) as resp2:
                        return json.loads(resp2.read().decode("utf-8"))
                raise

_session = None

def _get_session() -> NSESessionManager:
    global _session
    if _session is None:
        _session = NSESessionManager()
    return _session


# ── Fetching Logic ───────────────────────────────────────────────────────────

@retry(
    stop=stop_after_attempt(4),
    wait=wait_exponential(multiplier=1, min=2, max=20),
    retry=retry_if_exception_type((Exception,))
)
def _fetch_nse_filings(symbol: str) -> list[dict]:
    url = f"https://www.nseindia.com/api/corporate-announcements?index=equities&symbol={symbol}"
    session = _get_session()
    data = session.get(url)
    
    filings = []
    # NSE returns a list inside data (or a dict with a list depending on endpoint)
    items = data if isinstance(data, list) else data.get("data", [])
    
    for item in items:
        # typical NSE keys: sm_name, sub, desc, an_dt
        if not isinstance(item, dict): continue
        
        # Parse date if available
        raw_date = item.get("an_dt", "")
        # convert format if needed, typically "2023-09-20 18:43:00" or similar
        
        filings.append({
            "category": str(item.get("attchmntText", "Announcement")),
            "title": str(item.get("sub", "")),
            "details": str(item.get("desc", "")),
            "announcement_date": raw_date,
            "link": str(item.get("attchmntFile", "")),
        })
    return filings

def get_board_meetings_robust(symbol: str, exchange: str) -> list[dict]:
    """Robust fallback chain for fetching corporate filings."""
    _breaker.check_state()
    
    if exchange != "NSE":
        # Can add BSE fallback here if needed in the future
        return []
    
    try:
        filings = _fetch_nse_filings(symbol)
        _breaker.record_success()
        return filings
    except Exception as e:
        _breaker.record_failure()
        logger.warning(f"Failed to fetch filings for {symbol}: {e}")
        raise RuntimeError(f"NSE fetch failed: {e}")


# ── Worker Thread ────────────────────────────────────────────────────────────

class NewsFetchWorker(QThread):
    news_ready = Signal(list, int)
    error = Signal(str, int)
    
    def __init__(self, symbol: str, exchange: str, req_id: int):
        super().__init__()
        self.symbol = symbol
        self.exchange = exchange
        self.req_id = req_id
        self._is_running = True
        
    def stop(self):
        self._is_running = False
        
    def run(self):
        try:
            if not self._is_running:
                return
                
            filings = get_board_meetings_robust(self.symbol, self.exchange)
            
            if not self._is_running:
                return
                
            save_filings(self.symbol, self.exchange, filings)
            self.news_ready.emit(filings, self.req_id)
            
        except Exception as e:
            if self._is_running:
                self.error.emit(str(e), self.req_id)
        finally:
            close_thread_conn()
