"""
Consolidation — Database Manager (db.py)
========================================
Thread-safe SQLite database manager with connection pooling and WAL mode.
Stores:
- stock_history: Full historical daily OHLCV series for every symbol.
- instrument_map: Zerodha Kite instrument tokens for live WebSocket feeds.
- cache_meta: Metadata (last update time, stock counts, versions).
"""

from __future__ import annotations

import json
import logging
import queue
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any
import pandas as pd

from .config import CACHE_DB, DAILY_DIR, DATA_DIR, is_valid_nse_equity
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger("consolidation.db")

SCHEMA_VERSION = 1


class ConnectionPool:
    """Thread-safe SQLite connection pool with WAL mode enabled."""

    def __init__(self, db_path: Path | str, max_connections: int = 15):
        self.db_path = str(db_path)
        self.max_connections = max_connections
        self._pool: queue.Queue[sqlite3.Connection] = queue.Queue(maxsize=max_connections)
        self._local = threading.local()

        # Pre-fill connection pool
        for _ in range(max_connections):
            self._pool.put(self._create_conn())

    def _create_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA cache_size=-64000")  # 64 MB page cache
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA busy_timeout=30000")  # 30s busy timeout
        return conn

    @contextmanager
    def get(self):
        """Borrow a connection from the pool and return it when finished."""
        if hasattr(self._local, "conn") and self._local.conn is not None:
            # Reentrant in the same thread
            yield self._local.conn
            return

        try:
            conn = self._pool.get(timeout=30.0)
        except queue.Empty:
            logger.warning("Connection pool exhausted, allocating temporary connection")
            conn = self._create_conn()
            self._local.conn = conn
            try:
                yield conn
            finally:
                self._local.conn = None
                conn.close()
            return

        self._local.conn = conn
        try:
            yield conn
        finally:
            self._local.conn = None
            self._pool.put(conn)

    def close_all(self):
        while not self._pool.empty():
            try:
                conn = self._pool.get_nowait()
                conn.close()
            except queue.Empty:
                break


_db_pool = ConnectionPool(CACHE_DB, max_connections=15)


@contextmanager
def _tx(max_retries: int = 5):
    """Context manager executing inside a transaction with exponential backoff on lock."""
    with _db_pool.get() as conn:
        retries = 0
        while True:
            try:
                yield conn
                conn.commit()
                break
            except sqlite3.OperationalError as e:
                conn.rollback()
                if "database is locked" in str(e) and retries < max_retries:
                    retries += 1
                    sleep_time = (2 ** retries) * 0.05
                    logger.warning(f"DB locked, retrying in {sleep_time:.2f}s ({retries}/{max_retries})")
                    time.sleep(sleep_time)
                else:
                    raise
            except Exception:
                conn.rollback()
                raise


def init_db():
    """Initializes tables, indexes, and schemas."""
    with _tx() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS schema_version (
                version    INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS stock_history (
                symbol       TEXT NOT NULL,
                exchange     TEXT NOT NULL DEFAULT 'NSE',
                history_json TEXT NOT NULL,
                updated_at   TEXT NOT NULL,
                PRIMARY KEY (symbol, exchange)
            );

            CREATE INDEX IF NOT EXISTS idx_stock_history_exch
                ON stock_history(exchange);

            CREATE TABLE IF NOT EXISTS instrument_map (
                symbol         TEXT NOT NULL,
                exchange       TEXT NOT NULL DEFAULT 'NSE',
                inst_token     INTEGER NOT NULL,
                company        TEXT NOT NULL DEFAULT '',
                lot_size       INTEGER NOT NULL DEFAULT 1,
                tradingsymbol  TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (symbol, exchange)
            );

            CREATE INDEX IF NOT EXISTS idx_inst_token
                ON instrument_map(inst_token);
            CREATE INDEX IF NOT EXISTS idx_inst_symbol
                ON instrument_map(symbol);

            CREATE TABLE IF NOT EXISTS cache_meta (
                key        TEXT PRIMARY KEY,
                value      TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
        """)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ── Stock History Operations ────────────────────────────────────────────────

# In-memory cached DataFrames: symbol -> pd.DataFrame
_in_memory_dfs: Dict[str, pd.DataFrame] = {}
_dfs_lock = threading.Lock()


def save_stock_history_batch(rows: List[Dict[str, Any]]):
    """
    Bulk saves historical candles for a list of stocks.
    Each item:
    {
        "symbol": "RELIANCE",
        "exchange": "NSE",
        "candles": [ [date, open, high, low, close, volume], ... ],
        "df": Optional[pd.DataFrame]
    }
    """
    now = _now()
    records = []
    with _dfs_lock:
        for r in rows:
            sym = r["symbol"]
            exch = r.get("exchange", "NSE")
            candles = r.get("candles")
            df = r.get("df")
            if candles is not None:
                history_json = json.dumps(candles)
            else:
                history_json = r.get("history_json", "[]")

            records.append((sym, exch, history_json, now))

            if df is not None:
                _in_memory_dfs[sym] = df

    if not records:
        return

    with _tx() as conn:
        conn.executemany(
            """
            INSERT INTO stock_history (symbol, exchange, history_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(symbol, exchange) DO UPDATE SET
                history_json = excluded.history_json,
                updated_at   = excluded.updated_at
            """,
            records,
        )


def extract_symbol_from_path(p: Path) -> str:
    """Extract clean uppercase ticker symbol from parquet file name."""
    name = p.name
    if name.endswith("_daily.parquet"):
        return name[:-14].upper().strip()
    elif name.endswith(".parquet"):
        return name[:-8].upper().strip()
    return p.stem.upper().strip()


def get_daily_parquet_files() -> List[Path]:
    """Finds all daily parquet files across DAILY_DIR and DATA_DIR for genuine NSE equities."""
    seen_syms = set()
    files = []
    dirs_to_check = [DAILY_DIR]
    if DATA_DIR.exists() and DATA_DIR != DAILY_DIR:
        dirs_to_check.append(DATA_DIR)

    for d in dirs_to_check:
        if not d.exists():
            continue
        for p in list(d.glob("*_daily.parquet")) + list(d.glob("*.parquet")):
            sym = extract_symbol_from_path(p)
            if sym and sym not in seen_syms and is_valid_nse_equity(sym):
                seen_syms.add(sym)
                files.append(p)
    return files


def save_stock_parquet(symbol: str, df: pd.DataFrame) -> Path:
    """
    Saves or updates a stock's historical daily DataFrame to parquet in DAILY_DIR.
    Also updates in-memory cached DataFrames.
    """
    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    clean_sym = symbol.replace(".NS", "").replace(".BO", "").strip().upper()
    target_path = DAILY_DIR / f"{clean_sym}_daily.parquet"

    df_to_save = df.copy()
    if not isinstance(df_to_save.index, pd.DatetimeIndex):
        if "Date" in df_to_save.columns or "date" in df_to_save.columns:
            dcol = "Date" if "Date" in df_to_save.columns else "date"
            df_to_save[dcol] = pd.to_datetime(df_to_save[dcol])
            df_to_save.set_index(dcol, inplace=True)
        else:
            df_to_save.index = pd.to_datetime(df_to_save.index)
    df_to_save.index.name = "Date"

    # Save standard lowercase columns to match existing parquet format
    df_to_save.columns = [c.lower() for c in df_to_save.columns]

    # Deduplicate by date and sort
    df_to_save = df_to_save[~df_to_save.index.duplicated(keep="last")].sort_index()
    df_to_save.to_parquet(target_path)

    # Update in-memory cache with capitalized column names for the screener engine
    df_mem = df_to_save.copy()
    df_mem.columns = [c.capitalize() for c in df_mem.columns]
    with _dfs_lock:
        _in_memory_dfs[clean_sym] = df_mem

    return target_path


def load_all_historical_dfs(exchange: str = "NSE", force_reload: bool = False) -> Dict[str, pd.DataFrame]:
    """
    Loads all cached stock historical DataFrames into memory for ultra-fast screening.
    Directly leverages local data/Daily/*.parquet files when available for instant startup.
    Returns dict mapping symbol -> pd.DataFrame with columns: High, Low, Close, Volume, Open.
    """
    global _in_memory_dfs
    with _dfs_lock:
        if _in_memory_dfs and not force_reload:
            return _in_memory_dfs

        loaded: Dict[str, pd.DataFrame] = {}

        # 1. First priority: Check local parquet dataset
        parquet_files = get_daily_parquet_files()
        if parquet_files:
            logger.info(f"Loading {len(parquet_files)} stocks from local parquet files...")

            def _read_parquet(p):
                sym = extract_symbol_from_path(p)
                try:
                    df = pd.read_parquet(p)
                    # Capitalize columns to standard: Open, High, Low, Close, Volume
                    df.columns = [c.capitalize() for c in df.columns]
                    if not isinstance(df.index, pd.DatetimeIndex):
                        if "Date" in df.columns or "date" in df.columns:
                            dcol = "Date" if "Date" in df.columns else "date"
                            df[dcol] = pd.to_datetime(df[dcol])
                            df.set_index(dcol, inplace=True)
                        else:
                            df.index = pd.to_datetime(df.index)
                    for col in ["High", "Low", "Close", "Volume"]:
                        df[col] = pd.to_numeric(df[col], errors="coerce")
                    if "Open" not in df.columns:
                        df["Open"] = df["Close"]
                    df.dropna(subset=["High", "Low", "Close", "Volume"], inplace=True)
                    if len(df) >= 30:
                        return sym, df
                except Exception as ex:
                    logger.debug(f"Error reading {p.name}: {ex}")
                return sym, None

            import os
            workers = min(os.cpu_count() or 4, 4)
            with ThreadPoolExecutor(max_workers=workers) as ex:
                for sym, df in ex.map(_read_parquet, parquet_files):
                    if df is not None:
                        loaded[sym] = df

            _in_memory_dfs = loaded
            logger.info(f"Successfully loaded {len(loaded)} stocks from local parquet files")
            return _in_memory_dfs

        # 2. Fallback: SQLite stock_history table
        with _db_pool.get() as conn:
            rows = conn.execute(
                "SELECT symbol, history_json FROM stock_history WHERE exchange = ?",
                (exchange,),
            ).fetchall()

        for r in rows:
            sym = r["symbol"]
            try:
                candles = json.loads(r["history_json"])
                if not candles:
                    continue
                df = pd.DataFrame(candles, columns=["Date", "Open", "High", "Low", "Close", "Volume"])
                df["Date"] = pd.to_datetime(df["Date"])
                df.set_index("Date", inplace=True)
                for col in ["Open", "High", "Low", "Close", "Volume"]:
                    df[col] = pd.to_numeric(df[col], errors="coerce")
                df.dropna(subset=["High", "Low", "Close", "Volume"], inplace=True)
                if len(df) >= 10:
                    loaded[sym] = df
            except Exception as e:
                logger.debug(f"Failed parsing cached history for {sym}: {e}")

        _in_memory_dfs = loaded
        return _in_memory_dfs


def get_cached_symbols_count(exchange: str = "NSE") -> int:
    with _dfs_lock:
        if _in_memory_dfs:
            return len(_in_memory_dfs)
    parquets = get_daily_parquet_files()
    if parquets:
        return len(parquets)
    with _db_pool.get() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM stock_history WHERE exchange = ?", (exchange,)
        ).fetchone()
        return int(row["cnt"]) if row else 0


# ── Instrument Map Operations (Kite Ticker) ──────────────────────────────────

def save_instruments(instruments: List[Dict[str, Any]], exchange: str = "NSE"):
    """Saves Kite instruments list to instrument_map table strictly for genuine NSE equities."""
    valid_map = {}
    for inst in instruments:
        inst_exch = inst.get("exchange", exchange)
        if inst_exch != "NSE":
            continue
        raw_sym = inst.get("tradingsymbol", "")
        token = inst.get("instrument_token", 0)
        company = inst.get("name", "")
        lot = inst.get("lot_size", 1)
        if raw_sym and token and is_valid_nse_equity(raw_sym, company):
            clean_sym = re.sub(r"-(BE|BZ)$", "", raw_sym).strip().upper()
            # If standard EQ is already present, don't overwrite with -BE; otherwise register
            if clean_sym not in valid_map or not raw_sym.endswith(("-BE", "-BZ")):
                valid_map[clean_sym] = (clean_sym, "NSE", token, company, lot, raw_sym)

    records = list(valid_map.values())
    if not records:
        return

    active_symbols = set(valid_map.keys())

    with _tx() as conn:
        conn.executemany(
            """
            INSERT INTO instrument_map (symbol, exchange, inst_token, company, lot_size, tradingsymbol)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol, exchange) DO UPDATE SET
                inst_token = excluded.inst_token,
                company = excluded.company,
                lot_size = excluded.lot_size,
                tradingsymbol = excluded.tradingsymbol
            """,
            records,
        )
        # Prune dead/delisted symbols no longer present in active NSE instruments
        existing = [
            r[0] for r in conn.execute(
                "SELECT symbol FROM instrument_map WHERE exchange = ?", (exchange,)
            ).fetchall()
        ]
        stale = [s for s in existing if s not in active_symbols]
        if stale:
            placeholders = ",".join("?" * len(stale))
            conn.execute(
                f"DELETE FROM instrument_map WHERE exchange = ? AND symbol IN ({placeholders})",
                [exchange, *stale],
            )
            logger.info(f"Pruned {len(stale)} obsolete instruments from instrument_map")

    logger.info(f"Saved {len(records)} instruments to instrument_map")


def get_instrument_tokens(symbols: List[str], exchange: str = "NSE") -> Dict[str, int]:
    """Returns mapping from symbol -> Kite instrument_token."""
    if not symbols:
        return {}

    with _db_pool.get() as conn:
        placeholders = ",".join("?" * len(symbols))
        rows = conn.execute(
            f"SELECT symbol, inst_token FROM instrument_map WHERE exchange = ? AND symbol IN ({placeholders})",
            [exchange, *symbols],
        ).fetchall()

    return {r["symbol"]: r["inst_token"] for r in rows}


def get_all_symbols_from_db(exchange: str = "NSE") -> List[str]:
    """Returns all symbol names cached in instrument_map, parquet directory, or stock_history."""
    with _db_pool.get() as conn:
        # First check instrument_map
        rows = conn.execute(
            "SELECT symbol FROM instrument_map WHERE exchange = ? ORDER BY symbol",
            (exchange,),
        ).fetchall()
        if rows:
            return [r["symbol"] for r in rows]

    # Check local parquet directory
    if DAILY_DIR.exists():
        parquets = list(DAILY_DIR.glob("*_daily.parquet"))
        if parquets:
            return sorted([p.name.replace("_daily.parquet", "").strip() for p in parquets])

    # Otherwise check stock_history
    with _db_pool.get() as conn:
        rows = conn.execute(
            "SELECT symbol FROM stock_history WHERE exchange = ? ORDER BY symbol",
            (exchange,),
        ).fetchall()
        return [r["symbol"] for r in rows]


# ── Metadata Operations ─────────────────────────────────────────────────────

def set_meta(key: str, value: str):
    with _tx() as conn:
        conn.execute(
            """
            INSERT INTO cache_meta (key, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
            """,
            (key, value, _now()),
        )


def get_meta(key: str, default: str = "") -> str:
    with _db_pool.get() as conn:
        row = conn.execute("SELECT value FROM cache_meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default


def get_cache_date_summary() -> Dict[str, Any]:
    """
    Returns summary of historical data present in cache:
    - min_date: earliest date across stocks (e.g. '2016-01-01')
    - max_date: latest date across stocks (e.g. '2026-09-09')
    - years: duration in years (e.g. 10.7)
    - total_stocks: count of loaded stocks
    - last_refresh: timestamp of last cache update
    """
    global _in_memory_dfs
    with _dfs_lock:
        dfs = _in_memory_dfs

    total_stocks = len(dfs)
    if not dfs:
        parquets = get_daily_parquet_files()
        total_stocks = len(parquets)
        if not parquets:
            return {
                "min_date": None,
                "max_date": None,
                "years": 0.0,
                "total_stocks": 0,
                "last_refresh": get_meta("last_cache_update", ""),
            }
        min_dates = []
        max_dates = []
        for p in parquets[:25]:
            try:
                df = pd.read_parquet(p)
                idx = df.index if isinstance(df.index, pd.DatetimeIndex) else pd.to_datetime(df.get("Date", df.get("date", [])))
                if len(idx) > 0:
                    min_dates.append(idx.min())
                    max_dates.append(idx.max())
            except Exception:
                pass
        if min_dates and max_dates:
            earliest = min(min_dates)
            latest = max(max_dates)
            days = (latest - earliest).days
            years = round(days / 365.25, 1)
            return {
                "min_date": earliest.strftime("%Y-%m-%d"),
                "max_date": latest.strftime("%Y-%m-%d"),
                "years": years,
                "total_stocks": total_stocks,
                "last_refresh": get_meta("last_cache_update", ""),
            }

    min_dates = []
    max_dates = []
    # Sample up to 50 DataFrames to avoid blocking UI thread on thousands of DataFrames
    sample_dfs = list(dfs.values())[:50]
    for df in sample_dfs:
        if len(df) > 0:
            min_dates.append(df.index.min())
            max_dates.append(df.index.max())

    if not min_dates or not max_dates:
        return {
            "min_date": None,
            "max_date": None,
            "years": 0.0,
            "total_stocks": total_stocks,
            "last_refresh": get_meta("last_cache_update", ""),
        }

    earliest = min(min_dates)
    latest = max(max_dates)
    days = (latest - earliest).days
    years = round(days / 365.25, 1)

    return {
        "min_date": earliest.strftime("%Y-%m-%d"),
        "max_date": latest.strftime("%Y-%m-%d"),
        "years": years,
        "total_stocks": total_stocks,
        "last_refresh": get_meta("last_cache_update", ""),
    }