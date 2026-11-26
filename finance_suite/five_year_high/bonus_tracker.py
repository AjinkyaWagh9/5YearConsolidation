"""
5YearHigh Pro — Bonus Announcement Tracker (bonus_tracker.py)
===============================================================
Continuously polls NSE, BSE, and india-corp-actions for "Bonus" announcements.
Runs in a background QThread and emits signals when new deduplicated bonuses are found.
"""

import re
import time
import logging
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from .db import (
    get_seen_bonus_keys,
    save_bonus_announcement,
    has_any_splits
)

logger = logging.getLogger("5yearhigh.bonus")

# Configuration
POLL_INTERVAL_SEC = 180  # 3 minutes

try:
    import httpx
    HAS_HTTPX = True
except ImportError:
    HAS_HTTPX = False

def _get_nse_client():
    if not HAS_HTTPX: return None
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/117.0.0.0 Safari/537.36',
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'en-US,en;q=0.9',
        'Referer': 'https://www.nseindia.com/',
    }
    client = httpx.Client(http2=True, headers=headers, timeout=15.0, follow_redirects=True)
    
    # Aggressive cookie warming
    for attempt in range(2):
        try:
            client.get('https://www.nseindia.com/', timeout=5.0)
            time.sleep(0.5)
        except Exception:
            pass
            
    return client


# ── Extraction & Utility Logic ───────────────────────────────────────────────

def _contains_relevant(text: str) -> bool:
    """Used by the NSE side."""
    if not text:
        return False
    t = text.lower()
    return any(k in t for k in (
        "bonus",
        "split",
        "sub-division",
        "sub division",
        "subdivision",
        "face value",
    ))


def _extract_ratio(text: str) -> str:
    """
    Extract ratio from Bonus or Stock-Split / Sub-division announcements.
    Returns normalized string like "1:1", "2:1", "1:10", "10:1" or "" if not found.
    """
    if not text:
        return ""

    text_lower = text.lower()

    # ── 1. Classic numeric form  (most reliable) ──────────────────────────
    # Matches: 1:1, 2 : 1, 1:10, 24:1 etc.
    m = re.search(r'(\d+)\s*:\s*(\d+)', text_lower)
    if m:
        return f"{m.group(1)}:{m.group(2)}"

    # ── 2. Long-form BSE Bonus legalese ───────────────────────────────────
    # "Issue of 24 (TWENTY-FOUR) Bonus Equity Shares ... for every 01 (ONE)"
    m = re.search(
        r'(?:issue of|bonus of)\s+(\d+)\s*\([^)]+\)\s*bonus.*?for every\s+(\d+)\s*\([^)]+\)',
        text_lower
    )
    if m:
        return f"{m.group(1)}:{m.group(2)}"

    # ── 3. Generic "X shares for every Y" ────────────────────────────────
    m = re.search(
        r'(\d+)\s*(?:bonus\s+)?share[s]?\s+(?:for|to)\s+every\s+(\d+)',
        text_lower
    )
    if m:
        return f"{m.group(1)}:{m.group(2)}"

    # ── 4. Numbers in parentheses (common in BSE) ────────────────────────
    m = re.search(r'\((\d+)\)\s*bonus.*?for every.*?\((\d+)\)', text_lower)
    if m:
        return f"{m.group(1)}:{m.group(2)}"

    # ── 5. Stock Split / Sub-division specific patterns ──────────────────
    # "sub-division in the ratio of 1:10"
    # "split in the ratio of 1 : 5"
    m = re.search(
        r'(?:split|sub[- ]?division).*?(?:ratio\s*(?:of)?\s*)?(\d+)\s*:\s*(\d+)',
        text_lower
    )
    if m:
        return f"{m.group(1)}:{m.group(2)}"

    # "1 equity share of Rs.10 into 10 equity shares of Rs.1"
    # "sub-divided from 1 share of face value ₹10 into 10 shares of face value ₹1"
    m = re.search(
        r'(?:into|to)\s+(\d+)\s*(?:equity\s+)?share',
        text_lower
    )
    if m:
        # Try to also capture the "from" side
        m2 = re.search(r'(?:from|of)\s+(\d+)\s*(?:equity\s+)?share', text_lower)
        if m2:
            return f"{m2.group(1)}:{m.group(1)}"
        # Fallback – many announcements only mention the new side
        return f"1:{m.group(1)}"

    # "face value of Rs.10 split into face value of Rs.1" → 1:10
    m = re.search(
        r'face value.*?(\d+).*?(?:split|sub[- ]?division).*?face value.*?(\d+)',
        text_lower
    )
    if m:
        old_fv, new_fv = int(m.group(1)), int(m.group(2))
        if new_fv > 0 and old_fv % new_fv == 0:
            return f"1:{old_fv // new_fv}"

    return ""


def _make_key(company: str, date: str, title: str) -> str:
    """Generate a unique key for deduplication across exchanges."""
    c = (company or "").strip().upper()
    d = (date or "")[:10]  # YYYY-MM-DD
    t = (title or "")[:80]
    t = re.sub(r'\W+', ' ', t).strip().upper()
    return f"{c}|{d}|{t}"


# ── Source Fetchers ──────────────────────────────────────────────────────────

BSE_SUBCATEGORIES = [
    "Bonus",
    "Sub-division / Stock Split",
]

def fetch_bse_announcements(days: int = 3) -> list[dict]:
    """
    Fetch Bonus + Stock-Split / Sub-division announcements from BSE.
    Supports pagination and automatic 7-day chunking on large date ranges.
    """
    candidates = []
    from datetime import datetime, timedelta
    
    to_date = datetime.now()
    from_date = to_date - timedelta(days=days)

    # If the range is large, split into 7-day chunks to avoid BSE limits
    chunks = []
    current = from_date
    while current < to_date:
        chunk_end = min(current + timedelta(days=7), to_date)
        chunks.append((current, chunk_end))
        current = chunk_end + timedelta(days=1)

    if not chunks:          # safety
        chunks = [(from_date, to_date)]

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/117.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.bseindia.com/",
    }

    try:
        with httpx.Client(http2=True, headers=headers, timeout=30.0, follow_redirects=True) as client:
            # Warm session
            try:
                client.get("https://www.bseindia.com/")
            except Exception:
                pass

            for subcat in BSE_SUBCATEGORIES:
                event_type = "Bonus" if "bonus" in subcat.lower() else "Split"

                for chunk_start, chunk_end in chunks:
                    page = 1
                    while True:
                        params = {
                            "pageno": page,
                            "strCat": "Corp. Action",
                            "subcategory": subcat,
                            "strPrevDate": chunk_start.strftime("%Y%m%d"),
                            "strToDate": chunk_end.strftime("%Y%m%d"),
                            "strSearch": "P",
                            "strType": "C",
                        }

                        res = None
                        for attempt in range(3):
                            try:
                                res = client.get(
                                    "https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w",
                                    params=params,
                                )
                                if res.status_code == 200:
                                    break
                                if res.status_code == 403:
                                    # Re-warm and retry
                                    client.get("https://www.bseindia.com/")
                                    time.sleep(1.5)
                            except Exception as e:
                                logger.warning(f"BSE attempt {attempt+1} failed: {e}")
                                time.sleep(1.5)

                        if not res or res.status_code != 200:
                            logger.error(f"BSE failed for subcategory={subcat} page={page}")
                            break

                        try:
                            data = res.json()
                        except Exception:
                            logger.error("BSE returned non-JSON")
                            break

                        table = data.get("Table") or []
                        if not table:
                            break

                        total = 0
                        if data.get("Table1"):
                            total = data["Table1"][0].get("ROWCNT", 0)

                        for ann in table:
                            text_blob = " ".join([
                                str(ann.get("NEWSSUB") or ""),
                                str(ann.get("HEADLINE") or ""),
                                str(ann.get("MORE") or ""),
                            ])

                            # Extra safety filter (subcategory already filters, but keep it)
                            if event_type == "Bonus" and "bonus" not in text_blob.lower():
                                continue
                            if event_type == "Split" and not any(
                                k in text_blob.lower()
                                for k in ("split", "sub-division", "sub division", "subdivision", "face value")
                            ):
                                continue

                            company = (ann.get("SLONGNAME") or "").strip()
                            dt = str(ann.get("NEWS_DT") or ann.get("DissemDT") or "")[:19]

                            title_parts = filter(None, [
                                ann.get("NEWSSUB"),
                                ann.get("HEADLINE"),
                                ann.get("MORE"),
                            ])
                            title = " - ".join(title_parts).strip()
                            if len(title) > 400:
                                title = title[:397] + "..."

                            pdf_name = ann.get("ATTACHMENTNAME")
                            pdf_url = ""
                            if pdf_name:
                                pdf_url = f"https://www.bseindia.com/xml-data/corpfiling/AttachLive/{pdf_name}"

                            ratio = _extract_ratio(text_blob)
                            if not ratio:
                                logger.debug(f"BSE Ratio extract failed | {company} | {title[:80]}")

                            candidates.append({
                                "company": company,
                                "symbol_bse": str(ann.get("SCRIP_CD") or ""),
                                "symbol_nse": "",
                                "ratio": ratio,
                                "pdf_url": pdf_url,
                                "source": "BSE",
                                "event_type": event_type,
                                "raw_title": title,
                                "announcement_time": dt,
                                "key": _make_key(company, dt, title),
                            })

                        # Pagination
                        fetched_so_far = page * len(table)
                        if total and fetched_so_far >= total:
                            break
                        if len(table) < 20:          # BSE usually returns ~50, stop early if sparse
                            break

                        page += 1
                        time.sleep(0.7)              # be nice to the API
    except Exception as e:
        logger.error(f"BSE fetch failed: {e}")
        
    return candidates


def fetch_nse_announcements() -> list[dict]:
    candidates = []
    client = _get_nse_client()
    if not client: return candidates
    
    try:
        url = 'https://www.nseindia.com/api/corporate-announcements?index=equities'
        res = client.get(url)
        
        # 403 Retry Logic
        if res.status_code == 403:
            logger.info("NSE 403 Forbidden. Attempting to re-warm session.")
            client.get('https://www.nseindia.com/', timeout=5.0)
            time.sleep(1)
            client.get('https://www.nseindia.com/', timeout=5.0)
            res = client.get(url)

        if res.status_code == 200:
            anns = res.json()
            if isinstance(anns, dict) and "data" in anns:
                anns = anns["data"]
            elif isinstance(anns, dict): 
                anns = [anns]
                
            for ann in anns:
                text_blob = " ".join([
                    str(ann.get("sm_name") or ""),
                    str(ann.get("desc") or ""),
                    str(ann.get("subject") or ""),
                ])
                if not _contains_relevant(text_blob):
                    continue
                company = ann.get("sm_name", "")
                dt = str(ann.get("an_dt") or "")[:19]
                
                title_parts = filter(None, [ann.get("subject"), ann.get("desc")])
                title = " - ".join(title_parts).strip()
                if len(title) > 400: title = title[:397] + "..."
                pdf_url = str(ann.get("attchmntFile") or ann.get("attachmentURL") or "")
                if pdf_url and not pdf_url.startswith("http"):
                    pdf_url = f"https://www.nseindia.com{pdf_url}"
                    
                # Normalize date format from dd-MMM-yyyy HH:MM:SS to YYYY-MM-DD HH:MM:SS
                try:
                    dt = datetime.strptime(dt, "%d-%b-%Y %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
                except Exception:
                    pass

                ratio = _extract_ratio(text_blob)
                if not ratio:
                    logger.debug(f"NSE Ratio extract failed for: {title}")
                    
                event_type = "Bonus" if "bonus" in text_blob.lower() else "Split"

                candidates.append({
                    "company": company,
                    "symbol_bse": "",
                    "symbol_nse": str(ann.get("symbol", "")),
                    "ratio": ratio,
                    "pdf_url": pdf_url,
                    "source": "NSE",
                    "event_type": event_type,
                    "raw_title": title,
                    "announcement_time": dt,
                    "key": _make_key(company, dt, title)
                })
    except Exception as e:
        logger.error(f"NSE fetch failed: {e}")
        
    return candidates


# ── QThread Worker ───────────────────────────────────────────────────────────

class BonusTrackerWorker(QThread):
    new_bonus_found = Signal(dict)
    status_update = Signal(str)
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self._stop_event = threading.Event()
        
    def stop(self):
        self._stop_event.set()
        
    def run(self):
        # Allow time for libraries to load / DB to settle
        time.sleep(2)
        
        self.status_update.emit("Started Bonus Tracker loop.")
        seen_keys = get_seen_bonus_keys()
        
        # Determine if this is the very first run (no keys seen)
        first_run = len(seen_keys) == 0
        
        # If we have keys but no splits, it means the user just upgraded to the splits feature
        needs_split_backfill = not first_run and not has_any_splits()

        if first_run:
            self.status_update.emit("First run detected. Fetching historical and seeding DB silently.")
        elif needs_split_backfill:
            self.status_update.emit("Upgrade detected. Fetching historical splits and seeding DB silently.")
            
        while not self._stop_event.is_set():
            try:
                import socket
                socket.setdefaulttimeout(20) # Prevent hangs
                
                all_candidates = []
                
                # Fetch (30 days if first run OR we need to backfill splits)
                fetch_days = 30 if (first_run or needs_split_backfill) else 3
                all_candidates.extend(fetch_bse_announcements(days=fetch_days))
                if self._stop_event.is_set(): break
                time.sleep(1) # Be nice to servers between sources
                all_candidates.extend(fetch_nse_announcements())
                if self._stop_event.is_set(): break
                
                new_count = 0
                for ann in all_candidates:
                    key = ann["key"]
                    if key not in seen_keys:
                        seen_keys.add(key)
                        
                        # Atomic persistence before emitting signal
                        save_bonus_announcement(ann)
                        
                        if first_run or needs_split_backfill:
                            # Just seed DB silently without firing UI alerts
                            ann["_silent"] = True
                            self.new_bonus_found.emit(ann)
                        else:
                            new_count += 1
                            self.new_bonus_found.emit(ann)
                            
                if first_run or needs_split_backfill:
                    first_run = False
                    needs_split_backfill = False
                    self.status_update.emit(f"Seeded DB with {len(all_candidates)} historical items.")
                else:
                    if new_count > 0:
                        self.status_update.emit(f"Found {new_count} new bonus announcements.")
                
            except Exception as e:
                logger.exception(f"Error in BonusTrackerWorker: {e}")
                
            # Smart polling interval: 3 mins during market, 10 mins outside
            now = datetime.now()
            # Market hours: 09:00 to 15:45 IST
            if 9 <= now.hour <= 15 and (now.hour < 15 or now.minute <= 45):
                sleep_time = POLL_INTERVAL_SEC
            else:
                sleep_time = 600  # 10 minutes outside market hours
                
            # Wait for poll interval, responsive to stop event
            self._stop_event.wait(sleep_time)
            
        self.status_update.emit("Stopped Bonus Tracker loop.")
