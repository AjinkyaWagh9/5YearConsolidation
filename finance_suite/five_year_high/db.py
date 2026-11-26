"""
5YearHigh Pro — Database Manager (db.py)
==========================================
Single source of truth for all SQLite operations.
Thread-safe, schema-versioned, clean API — no raw SQL outside this file.

Schema
------
  stock_cache     — 5Y highs + volume averages, keyed by (symbol, exchange)
  instrument_map  — Kite instrument tokens for WebSocket subscription
  cache_meta      — Key/value store for build timestamps, version info
  cache_log       — Per-run build history (start time, count, source, duration)
"""

import json
import sqlite3
import threading
import time
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from .config import CACHE_DB, get_lookback_days

logger = logging.getLogger("5yearhigh.db")

# ── Schema version — bump when tables change ────────────────────────────────
SCHEMA_VERSION = 23

# ── Connection Pool ─────────────────────────────────────────────
import queue
import weakref

class ConnectionPool:
    def __init__(self, db_path: str, max_connections: int = 15):
        self.db_path = db_path
        self.max_connections = max_connections
        self._pool = queue.Queue(maxsize=max_connections)
        self._local = threading.local()
        # Pre-fill pool
        for _ in range(max_connections):
            self._pool.put(self._create_conn())
            
    def _create_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA cache_size=-64000")   # 64 MB page cache
        conn.execute("PRAGMA mmap_size=268435456") # 256 MB Memory-Mapped I/O (safe on Windows)
        conn.execute("PRAGMA temp_store=MEMORY")   # RAM for temp tables
        conn.execute("PRAGMA busy_timeout=30000")  # 30s busy timeout for concurrent threads
        conn.execute("PRAGMA foreign_keys=ON")
        return conn
        
    @contextmanager
    def get(self):
        """Borrow a connection from the pool and return it when done."""
        if hasattr(self._local, "conn") and self._local.conn is not None:
            # Reentrant use on the same thread
            yield self._local.conn
            return
            
        try:
            conn = self._pool.get(timeout=30.0)
        except queue.Empty:
            # Fallback if pool is exhausted (should not happen with max_connections matching workers)
            logger.warning("Connection pool exhausted, creating temporary connection")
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

# Initialize global pool
_db_pool = ConnectionPool(str(CACHE_DB), max_connections=15)

def _get_conn() -> sqlite3.Connection:
    """Fallback for direct calls: uses thread-local if active, else pulls from pool temporarily.
    WARNING: Use `with _db_pool.get() as conn:` instead for proper lifecycle."""
    if hasattr(_db_pool._local, "conn") and _db_pool._local.conn is not None:
        return _db_pool._local.conn
    # If called outside context manager, create an unmanaged connection (legacy compatibility)
    return _db_pool._create_conn()

def delete_open_position(position_id: int):
    """Delete an open position entirely without moving it to closed."""
    with _tx() as conn:
        conn.execute("DELETE FROM open_positions WHERE id = ?", (position_id,))


def close_thread_conn():
    """No-op for compatibility. ConnectionPool manages lifecycles via `with _tx()`."""
    pass


@contextmanager
def _tx(max_retries: int = 5):
    """Context manager for a committed transaction with exponential backoff retries."""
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
                    logger.warning(f"Database locked, retrying transaction in {sleep_time}s ({retries}/{max_retries})")
                    time.sleep(sleep_time)
                else:
                    raise
            except Exception:
                conn.rollback()
                raise


# =============================================================================
# SCHEMA INIT & MIGRATIONS
# =============================================================================

def init_db():
    """Create all tables and run any pending migrations. Call once at startup."""
    conn = _get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS schema_version (
            version     INTEGER PRIMARY KEY,
            applied_at  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS stock_cache (
            symbol       TEXT NOT NULL,
            exchange     TEXT NOT NULL,
            high_5y      REAL NOT NULL,
            high_date    TEXT NOT NULL,
            high_52w     REAL NOT NULL DEFAULT 0,
            vol_avg_10d  REAL NOT NULL,
            last_close   REAL NOT NULL DEFAULT 0,
            std_20d_pct  REAL NOT NULL DEFAULT 0,
            std_20d_pts  REAL NOT NULL DEFAULT 0,
            cache_date   TEXT NOT NULL,
            source       TEXT NOT NULL DEFAULT 'yfinance',
            updated_at   TEXT NOT NULL,
            PRIMARY KEY (symbol, exchange)
        );

        CREATE TABLE IF NOT EXISTS instrument_map (
            symbol         TEXT NOT NULL,
            exchange       TEXT NOT NULL,
            inst_token     INTEGER NOT NULL,
            company        TEXT NOT NULL DEFAULT '',
            lot_size       INTEGER NOT NULL DEFAULT 1,
            tradingsymbol  TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (symbol, exchange)
        );

        CREATE TABLE IF NOT EXISTS cache_meta (
            key          TEXT PRIMARY KEY,
            value        TEXT NOT NULL,
            updated_at   TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS cache_log (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            run_date     TEXT NOT NULL,
            exchange     TEXT NOT NULL,
            source       TEXT NOT NULL,
            total        INTEGER NOT NULL DEFAULT 0,
            succeeded    INTEGER NOT NULL DEFAULT 0,
            failed       INTEGER NOT NULL DEFAULT 0,
            duration_sec REAL NOT NULL DEFAULT 0,
            forced       INTEGER NOT NULL DEFAULT 0,
            started_at   TEXT NOT NULL,
            finished_at  TEXT
        );

        CREATE TABLE IF NOT EXISTS open_positions (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol          TEXT NOT NULL,
            exchange        TEXT NOT NULL DEFAULT 'NSE',
            buy_price       REAL NOT NULL CHECK(buy_price > 0),
            qty             INTEGER NOT NULL CHECK(qty > 0),
            open_date       TEXT NOT NULL,
            highest_price   REAL NOT NULL,
            stop_loss_pct   REAL NOT NULL DEFAULT 0.10,
            client_code     TEXT NOT NULL DEFAULT '',
            custom_sl_price REAL DEFAULT NULL,
            max_price_held  REAL DEFAULT NULL,
            min_price_held  REAL DEFAULT NULL,
            target_price    REAL DEFAULT NULL,
            sl_strategy     INTEGER NOT NULL DEFAULT 0,
            cost_tier       TEXT NOT NULL DEFAULT '0.10%',
            strategy        TEXT NOT NULL DEFAULT ''
            -- Note: Foreign key on client_code is omitted to allow empty defaults for legacy rows
        );

        CREATE TABLE IF NOT EXISTS closed_positions (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol          TEXT NOT NULL,
            exchange        TEXT NOT NULL DEFAULT 'NSE',
            buy_price       REAL NOT NULL CHECK(buy_price > 0),
            qty             INTEGER NOT NULL CHECK(qty > 0),
            open_date       TEXT NOT NULL,
            close_date      TEXT NOT NULL,
            close_price     REAL NOT NULL,
            pnl             REAL NOT NULL,
            client_code     TEXT NOT NULL DEFAULT '',
            max_price_held  REAL DEFAULT NULL,
            min_price_held  REAL DEFAULT NULL,
            strategy_note   TEXT NOT NULL DEFAULT '',
            cost_tier       TEXT NOT NULL DEFAULT '0.10%'
        );

        CREATE TABLE IF NOT EXISTS clients (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            client_code  TEXT NOT NULL UNIQUE,
            created_at   TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_cache_date
            ON stock_cache(cache_date);
        CREATE INDEX IF NOT EXISTS idx_cache_exchange
            ON stock_cache(exchange);
        CREATE INDEX IF NOT EXISTS idx_cache_exch_date
            ON stock_cache(exchange, cache_date);
        CREATE INDEX IF NOT EXISTS idx_inst_token
            ON instrument_map(inst_token);
        CREATE INDEX IF NOT EXISTS idx_inst_exchange
            ON instrument_map(exchange);
        CREATE INDEX IF NOT EXISTS idx_open_pos_symbol
            ON open_positions(symbol);
        CREATE INDEX IF NOT EXISTS idx_closed_pos_symbol
            ON closed_positions(symbol);
        CREATE INDEX IF NOT EXISTS idx_open_pos_client
            ON open_positions(client_code);
        CREATE INDEX IF NOT EXISTS idx_closed_pos_client
            ON closed_positions(client_code);

        CREATE TABLE IF NOT EXISTS corporate_filings (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol            TEXT NOT NULL,
            exchange          TEXT NOT NULL,
            category          TEXT NOT NULL,
            title             TEXT NOT NULL,
            details           TEXT,
            announcement_date TEXT NOT NULL,
            fetched_at        TEXT NOT NULL,
            link              TEXT DEFAULT '',
            UNIQUE(symbol, exchange, category, announcement_date, title)
        );
        CREATE INDEX IF NOT EXISTS idx_filings_symbol
            ON corporate_filings(symbol, exchange, announcement_date DESC);

        CREATE TABLE IF NOT EXISTS bonus_announcements (
            key               TEXT PRIMARY KEY,
            company           TEXT NOT NULL,
            symbol_bse        TEXT NOT NULL DEFAULT '',
            symbol_nse        TEXT NOT NULL DEFAULT '',
            ratio             TEXT,
            pdf_url           TEXT,
            source            TEXT NOT NULL,
            event_type        TEXT DEFAULT 'Bonus',
            raw_title         TEXT NOT NULL,
            announcement_time TEXT NOT NULL,
            fetched_at        TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_bonus_fetched
            ON bonus_announcements(fetched_at DESC);

        CREATE TABLE IF NOT EXISTS stock_history (
            symbol       TEXT NOT NULL,
            exchange     TEXT NOT NULL,
            history_json TEXT NOT NULL,
            updated_at   TEXT NOT NULL,
            PRIMARY KEY (symbol, exchange)
        );
        CREATE INDEX IF NOT EXISTS idx_stock_history_exch
            ON stock_history(exchange);

        CREATE TABLE IF NOT EXISTS strategy_notes (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_date    TEXT NOT NULL,
            strategy_type TEXT NOT NULL DEFAULT '',
            comments      TEXT NOT NULL DEFAULT '',
            created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_strategy_notes_date
            ON strategy_notes(entry_date DESC);
    """)
    conn.commit()
    _apply_migrations(conn)
    
    # Backfill sl_strategy for existing custom_sl_price positions (Strategy 1)
    conn.execute("""
        UPDATE open_positions SET sl_strategy = 1 
        WHERE custom_sl_price IS NOT NULL AND custom_sl_price > 0 
          AND sl_strategy = 0
    """)
    conn.commit()

    # Purge any legacy cached ETFs, Liquid/BEES funds from stock_cache
    _purge_excluded_instruments(conn)
    
    logger.debug("DB initialised")


def _purge_excluded_instruments(conn: sqlite3.Connection):
    """Purge any legacy cached ETFs, Liquid/Overnight funds, and BEES from stock_cache."""
    try:
        from .config import is_liquidcase
        rows = conn.execute("SELECT DISTINCT symbol FROM stock_cache").fetchall()
        to_purge = [r["symbol"] for r in rows if is_liquidcase(r["symbol"])]
        if to_purge:
            conn.executemany("DELETE FROM stock_cache WHERE symbol = ?", [(s,) for s in to_purge])
            conn.commit()
            logger.info("Purged %d excluded ETF/liquid symbols from stock_cache", len(to_purge))
    except Exception as e:
        logger.debug("Failed to purge excluded instruments: %s", e)


def _apply_migrations(conn: sqlite3.Connection):
    """Run schema migrations in version order."""
    row = conn.execute(
        "SELECT MAX(version) as v FROM schema_version"
    ).fetchone()
    current = row["v"] or 0

    migrations = {
        1: "SELECT 1",   # baseline
        2: "SELECT 1",   # reserved
        3: "SELECT 1",   # current
        4: "ALTER TABLE instrument_map ADD COLUMN tradingsymbol TEXT NOT NULL DEFAULT ''",
        5: "ALTER TABLE stock_cache ADD COLUMN high_52w REAL NOT NULL DEFAULT 0",
        6: "ALTER TABLE open_positions ADD COLUMN stop_loss_pct REAL NOT NULL DEFAULT 0.10",
        # ── v7–v14: Custom SL, Client Codes, Closed Position Analytics ──
        7:  "ALTER TABLE open_positions ADD COLUMN client_code TEXT NOT NULL DEFAULT ''",
        8:  "ALTER TABLE open_positions ADD COLUMN custom_sl_price REAL DEFAULT NULL",
        9:  "ALTER TABLE open_positions ADD COLUMN max_price_held REAL DEFAULT NULL",
        10: "ALTER TABLE open_positions ADD COLUMN min_price_held REAL DEFAULT NULL",
        11: "ALTER TABLE closed_positions ADD COLUMN client_code TEXT NOT NULL DEFAULT ''",
        12: "ALTER TABLE closed_positions ADD COLUMN max_price_held REAL DEFAULT NULL",
        13: "ALTER TABLE closed_positions ADD COLUMN min_price_held REAL DEFAULT NULL",
        14: "ALTER TABLE closed_positions ADD COLUMN strategy_note TEXT NOT NULL DEFAULT ''",
        15: "ALTER TABLE open_positions ADD COLUMN target_price REAL DEFAULT NULL",
        16: "ALTER TABLE open_positions ADD COLUMN sl_strategy INTEGER NOT NULL DEFAULT 0",
        17: "SELECT 1",
        18: "ALTER TABLE corporate_filings ADD COLUMN link TEXT DEFAULT ''",
        19: """CREATE TABLE IF NOT EXISTS bonus_announcements (
            key               TEXT PRIMARY KEY,
            company           TEXT NOT NULL,
            symbol_bse        TEXT NOT NULL DEFAULT '',
            symbol_nse        TEXT NOT NULL DEFAULT '',
            ratio             TEXT,
            pdf_url           TEXT,
            source            TEXT NOT NULL,
            event_type        TEXT DEFAULT 'Bonus',
            raw_title         TEXT NOT NULL,
            announcement_time TEXT NOT NULL,
            fetched_at        TEXT NOT NULL
        )""",
        20: "ALTER TABLE bonus_announcements ADD COLUMN event_type TEXT DEFAULT 'Bonus'",
        21: """CREATE TABLE IF NOT EXISTS stock_history (
            symbol       TEXT NOT NULL,
            exchange     TEXT NOT NULL,
            history_json TEXT NOT NULL,
            updated_at   TEXT NOT NULL,
            PRIMARY KEY (symbol, exchange)
        )""",
        22: "ALTER TABLE open_positions ADD COLUMN cost_tier TEXT NOT NULL DEFAULT '0.10%'",
        23: "ALTER TABLE closed_positions ADD COLUMN cost_tier TEXT NOT NULL DEFAULT '0.10%'",
        24: "ALTER TABLE stock_cache ADD COLUMN std_20d_pct REAL NOT NULL DEFAULT 0",
        25: "ALTER TABLE stock_cache ADD COLUMN std_20d_pts REAL NOT NULL DEFAULT 0",
        26: "ALTER TABLE open_positions ADD COLUMN strategy TEXT NOT NULL DEFAULT ''",
        27: """CREATE TABLE IF NOT EXISTS strategy_notes (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_date    TEXT NOT NULL,
            strategy_type TEXT NOT NULL DEFAULT '',
            comments      TEXT NOT NULL DEFAULT '',
            created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        28: "CREATE INDEX IF NOT EXISTS idx_strategy_notes_date ON strategy_notes(entry_date DESC)"
    }

    for ver, sql in sorted(migrations.items()):
        if ver > current:
            try:
                conn.execute(sql)
                conn.execute(
                    "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
                    (ver, _now()),
                )
                conn.commit()
            except sqlite3.OperationalError as e:
                # e.g. fresh DB where CREATE TABLE already includes the column
                if "duplicate column" not in str(e).lower():
                    conn.rollback()
                    logger.error(f"Migration v{ver} failed: {e}")
                    raise
                else:
                    # Still record version even if column existed
                    conn.execute(
                        "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
                        (ver, _now()),
                    )
                    conn.commit()
            except sqlite3.Error as e:
                conn.rollback()
                logger.error(f"Migration v{ver} failed with database error: {e}")
                raise


# =============================================================================
# STOCK CACHE — read / write
# =============================================================================

def get_cached(symbol: str, exchange: str = "NSE") -> Optional[dict]:
    """
    Return cached data for a symbol if it was built today.
    Returns None if missing or stale (different date).
    """
    today = _today()
    conn = _get_conn()
    row = conn.execute(
        "SELECT high_5y, high_date, high_52w, vol_avg_10d, last_close, "
        "std_20d_pct, std_20d_pts, source "
        "FROM stock_cache "
        "WHERE symbol = ? AND exchange = ? AND cache_date = ?",
        (symbol, exchange, today),
    ).fetchone()
    if row:
        return {
            "high_5y":     row["high_5y"],
            "high_date":   row["high_date"],
            "high_52w":    row["high_52w"],
            "vol_avg_10d": row["vol_avg_10d"],
            "last_close":  row["last_close"],
            "std_20d_pct": row["std_20d_pct"] if "std_20d_pct" in row.keys() else 0.0,
            "std_20d_pts": row["std_20d_pts"] if "std_20d_pts" in row.keys() else 0.0,
            "source":      row["source"],
        }
    return None


def get_cached_batch(pairs: list[tuple[str, str]]) -> dict[tuple[str, str], dict]:
    """
    Batched form of get_cached(): looks up today's cache row for each
    (symbol, exchange) pair in one query instead of one query per pair.
    Returns a dict keyed by (symbol, exchange); missing/stale pairs are omitted.
    """
    if not pairs:
        return {}
    today = _today()
    conn = _get_conn()
    
    # SQLite has a limit on parameters (usually 999 or 32766). 
    # To be safe and performant, we chunk if pairs > 200.
    result = {}
    wanted = set(pairs)
    
    # Process in chunks of 200
    chunk_size = 200
    for i in range(0, len(pairs), chunk_size):
        chunk = pairs[i:i+chunk_size]
        exchanges = sorted({exchange for _, exchange in chunk})
        symbols = sorted({symbol for symbol, _ in chunk})
        sym_placeholders = ",".join("?" * len(symbols))
        exch_placeholders = ",".join("?" * len(exchanges))
        
        rows = conn.execute(
            "SELECT symbol, exchange, high_5y, high_date, high_52w, vol_avg_10d, "
            "last_close, std_20d_pct, std_20d_pts, source "
            "FROM stock_cache "
            f"WHERE symbol IN ({sym_placeholders}) AND exchange IN ({exch_placeholders}) "
            "AND cache_date = ?",
            (*symbols, *exchanges, today),
        ).fetchall()
        
        for row in rows:
            key = (row["symbol"], row["exchange"])
            if key in wanted:
                result[key] = {
                    "high_5y":     row["high_5y"],
                    "high_date":   row["high_date"],
                    "high_52w":    row["high_52w"],
                    "vol_avg_10d": row["vol_avg_10d"],
                    "last_close":  row["last_close"],
                    "std_20d_pct": row["std_20d_pct"] if "std_20d_pct" in row.keys() else 0.0,
                    "std_20d_pts": row["std_20d_pts"] if "std_20d_pts" in row.keys() else 0.0,
                    "source":      row["source"],
                }
    return result


def set_cached(
    symbol: str,
    exchange: str,
    high_5y: float,
    high_date: str,
    vol_avg_10d: float,
    last_close: float = 0.0,
    source: str = "yfinance",
    high_52w: float = 0.0,
    std_20d_pct: float = 0.0,
    std_20d_pts: float = 0.0,
):
    """Upsert one stock's cache entry for today."""
    with _tx() as conn:
        conn.execute(
            """
            INSERT INTO stock_cache
                (symbol, exchange, high_5y, high_date, high_52w, vol_avg_10d,
                 last_close, std_20d_pct, std_20d_pts, cache_date, source, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol, exchange) DO UPDATE SET
                high_5y      = excluded.high_5y,
                high_date    = excluded.high_date,
                high_52w     = excluded.high_52w,
                vol_avg_10d  = excluded.vol_avg_10d,
                last_close   = excluded.last_close,
                std_20d_pct  = excluded.std_20d_pct,
                std_20d_pts  = excluded.std_20d_pts,
                cache_date   = excluded.cache_date,
                source       = excluded.source,
                updated_at   = excluded.updated_at
            """,
            (symbol, exchange,
             _clean_float(high_5y), high_date, _clean_float(high_52w),
             _clean_float(vol_avg_10d), _clean_float(last_close),
             _clean_float(std_20d_pct), _clean_float(std_20d_pts),
             _today(), source, _now()),
        )


def _clean_float(val, fallback=0.0) -> float:
    """Coerce val to float, replacing None/NaN/Inf with fallback."""
    import math
    try:
        v = float(val)
        return fallback if (math.isnan(v) or math.isinf(v)) else v
    except (TypeError, ValueError):
        return fallback


def bulk_set_cached(rows: list[dict]):
    """
    Bulk upsert many stocks at once — much faster than individual set_cached calls.

    Each dict must have: symbol, exchange, high_5y, high_date,
                         vol_avg_10d, last_close, source
    All numeric fields are sanitised (NaN/None → 0.0) before insert.
    """
    today = _today()
    now   = _now()
    data  = [
        (
            r["symbol"],
            r["exchange"],
            _clean_float(r["high_5y"]),
            r["high_date"],
            _clean_float(r.get("high_52w", 0.0)),
            _clean_float(r["vol_avg_10d"]),
            _clean_float(r.get("last_close", 0.0)),
            _clean_float(r.get("std_20d_pct", 0.0)),
            _clean_float(r.get("std_20d_pts", 0.0)),
            today,
            r.get("source", "yfinance"),
            now,
        )
        for r in rows
    ]
    chunk_size = 500
    for i in range(0, len(data), chunk_size):
        chunk = data[i:i+chunk_size]
        with _tx() as conn:
            conn.executemany(
                """
                INSERT INTO stock_cache
                    (symbol, exchange, high_5y, high_date, high_52w, vol_avg_10d,
                     last_close, std_20d_pct, std_20d_pts, cache_date, source, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, exchange) DO UPDATE SET
                    high_5y      = excluded.high_5y,
                    high_date    = excluded.high_date,
                    high_52w     = excluded.high_52w,
                    vol_avg_10d  = excluded.vol_avg_10d,
                    last_close   = excluded.last_close,
                    std_20d_pct  = excluded.std_20d_pct,
                    std_20d_pts  = excluded.std_20d_pts,
                    cache_date   = excluded.cache_date,
                    source       = excluded.source,
                    updated_at   = excluded.updated_at
                """,
                chunk,
            )
    logger.debug(f"bulk_set_cached: {len(data)} rows")


# In-memory history cache to avoid parsing JSON repeatedly when user changes lookback days
_in_memory_history: dict[tuple[str, str], list] = {}


def bulk_save_stock_history(rows: list[dict]):
    """
    Bulk upsert full historical candle series for stocks.
    Each dict must have: symbol, exchange, candles (list of [date_str, high, close, volume])
    """
    now = _now()
    data = []
    for r in rows:
        sym = r["symbol"]
        exch = r["exchange"]
        candles = r.get("candles") or []
        history_json = r.get("history_json")
        if history_json is None:
            history_json = json.dumps(candles)
        data.append((sym, exch, history_json, now))
        _in_memory_history[(sym, exch)] = candles if isinstance(candles, list) else json.loads(history_json)
        
    chunk_size = 500
    for i in range(0, len(data), chunk_size):
        chunk = data[i:i+chunk_size]
        with _tx() as conn:
            conn.executemany(
                """
                INSERT INTO stock_history (symbol, exchange, history_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(symbol, exchange) DO UPDATE SET
                    history_json = excluded.history_json,
                    updated_at   = excluded.updated_at
                """,
                chunk,
            )
    logger.debug(f"bulk_save_stock_history: {len(data)} rows")


def load_all_stock_history(exchange: str | None = None) -> dict[tuple[str, str], list]:
    """Load historical candles into _in_memory_history from DB if not already loaded."""
    global _in_memory_history
    conn = _get_conn()
    if exchange:
        rows = conn.execute(
            "SELECT symbol, exchange, history_json FROM stock_history WHERE exchange = ?",
            (exchange,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT symbol, exchange, history_json FROM stock_history"
        ).fetchall()
    for r in rows:
        key = (r["symbol"], r["exchange"])
        try:
            _in_memory_history[key] = json.loads(r["history_json"])
        except Exception:
            pass
    return _in_memory_history


def recompute_cached_highs(
    lookback_days: int | None = None,
    exchange: str | None = None,
) -> dict[str, dict]:
    """
    Recompute period high, high date, and statistics for all cached stocks
    based on a custom calendar lookback period without re-fetching from the web.
    Updates the stock_cache table and returns the recomputed cache dictionary.
    """
    if lookback_days is None:
        lookback_days = get_lookback_days()

    cutoff_date = (datetime.today() - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    cutoff_52w = (datetime.today() - timedelta(days=365)).strftime("%Y-%m-%d")

    # Ensure in-memory history is loaded
    if not _in_memory_history:
        load_all_stock_history()

    # If still empty for exchange, try loading for that exchange
    if exchange and not any(k[1] == exchange for k in _in_memory_history.keys()):
        load_all_stock_history(exchange)

    updated_cache_rows = []
    result_map = {}

    for (sym, exch), candles in _in_memory_history.items():
        if exchange and exch != exchange:
            continue
        if not candles:
            continue

        # candles is a list of [date_str, high, close, volume] sorted chronologically
        window_candles = [c for c in candles if c[0] >= cutoff_date]
        if not window_candles:
            window_candles = candles[-1:]  # Fallback to latest available candle

        # Find max high and its date in the lookback window
        max_high = -1.0
        max_date = ""
        for c in window_candles:
            h = float(c[1]) if c[1] is not None else 0.0
            if h > max_high:
                max_high = h
                max_date = str(c[0])

        # 52-week high
        w52_candles = [c for c in candles if c[0] >= cutoff_52w]
        if not w52_candles:
            w52_candles = candles[-min(250, len(candles)):]
        high_52w = max([float(c[1]) for c in w52_candles if c[1] is not None] or [max_high])

        # 10-day avg volume and last close
        recent_10 = candles[-min(10, len(candles)):]
        vols = [float(c[3]) for c in recent_10 if len(c) > 3 and c[3] is not None]
        vol_avg_10d = (sum(vols) / len(vols)) if vols else 0.0
        last_close = float(candles[-1][2]) if (len(candles[-1]) > 2 and candles[-1][2] is not None) else 0.0

        # 20-day standard deviation (% return volatility and absolute rupee distance)
        recent_21 = candles[-min(21, len(candles)):]
        std_20d_pct = 0.0
        std_20d_pts = 0.0
        if len(recent_21) >= 2:
            closes_21 = [float(c[2]) for c in recent_21 if len(c) > 2 and c[2] is not None]
            if len(closes_21) >= 2:
                diffs = [closes_21[i] - closes_21[i-1] for i in range(1, len(closes_21))]
                pcts = [(closes_21[i] - closes_21[i-1]) / closes_21[i-1] * 100.0 for i in range(1, len(closes_21)) if closes_21[i-1] > 0]
                if len(diffs) > 1:
                    mean_diff = sum(diffs) / len(diffs)
                    std_20d_pts = (sum((x - mean_diff) ** 2 for x in diffs) / (len(diffs) - 1)) ** 0.5
                if len(pcts) > 1:
                    mean_pct = sum(pcts) / len(pcts)
                    std_20d_pct = (sum((x - mean_pct) ** 2 for x in pcts) / (len(pcts) - 1)) ** 0.5

        row_dict = {
            "symbol": sym,
            "exchange": exch,
            "high_5y": max_high,
            "high_date": max_date,
            "high_52w": high_52w,
            "vol_avg_10d": vol_avg_10d,
            "last_close": last_close,
            "std_20d_pct": std_20d_pct,
            "std_20d_pts": std_20d_pts,
            "source": "yfinance",
        }
        updated_cache_rows.append(row_dict)
        result_map[sym] = {
            "high_5y": max_high,
            "high_date": max_date,
            "high_52w": high_52w,
            "vol_avg_10d": vol_avg_10d,
            "last_close": last_close,
            "std_20d_pct": std_20d_pct,
            "std_20d_pts": std_20d_pts,
        }

    if updated_cache_rows:
        bulk_set_cached(updated_cache_rows)
        logger.info(
            f"Recomputed {len(updated_cache_rows)} stock highs for lookback "
            f"{lookback_days} days (cutoff: {cutoff_date})"
        )

    return result_map


def get_cache_coverage(exchange: str = "NSE") -> dict:
    """
    Return cache coverage stats for an exchange.
    {total_cached, today_cached, last_build_date, stale_count}
    """
    today = _today()
    conn  = _get_conn()

    total = conn.execute(
        "SELECT COUNT(*) as n FROM stock_cache WHERE exchange = ?",
        (exchange,),
    ).fetchone()["n"]

    today_count = conn.execute(
        "SELECT COUNT(*) as n FROM stock_cache "
        "WHERE exchange = ? AND cache_date = ?",
        (exchange, today),
    ).fetchone()["n"]

    last_date_row = conn.execute(
        "SELECT MAX(cache_date) as d FROM stock_cache WHERE exchange = ?",
        (exchange,),
    ).fetchone()
    last_date = last_date_row["d"] or "Never"

    stale = conn.execute(
        "SELECT COUNT(*) as n FROM stock_cache "
        "WHERE exchange = ? AND cache_date != ?",
        (exchange, today),
    ).fetchone()["n"]

    return {
        "total_cached":    total,
        "today_cached":    today_count,
        "last_build_date": last_date,
        "stale_count":     stale,
    }


def get_all_cached_for_exchange(exchange: str) -> dict[str, dict]:
    """Return all today's cached entries for an exchange as {symbol: data}."""
    today = _today()
    conn  = _get_conn()
    rows  = conn.execute(
        "SELECT symbol, high_5y, high_date, high_52w, vol_avg_10d, last_close, "
        "std_20d_pct, std_20d_pts "
        "FROM stock_cache "
        "WHERE exchange = ? AND cache_date = ?",
        (exchange, today),
    ).fetchall()
    return {
        r["symbol"]: {
            "high_5y":     r["high_5y"],
            "high_date":   r["high_date"],
            "high_52w":    r["high_52w"],
            "vol_avg_10d": r["vol_avg_10d"],
            "last_close":  r["last_close"],
            "std_20d_pct": r["std_20d_pct"] if "std_20d_pct" in r.keys() else 0.0,
            "std_20d_pts": r["std_20d_pts"] if "std_20d_pts" in r.keys() else 0.0,
        }
        for r in rows
    }


def get_all_cached_symbols() -> list[str]:
    """Retrieve all unique stock symbols present in the stock_cache table (any date)."""
    conn = _get_conn()
    rows = conn.execute("SELECT DISTINCT symbol FROM stock_cache ORDER BY symbol").fetchall()
    return [r["symbol"] for r in rows if r["symbol"]]


def purge_stale_cache(keep_days: int = 7):
    """Delete cache entries older than keep_days. Keeps today always."""
    cutoff = (datetime.now() - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    with _tx() as conn:
        n = conn.execute(
            "DELETE FROM stock_cache WHERE cache_date < ?", (cutoff,)
        ).rowcount
    logger.info(f"Purged {n} stale cache rows (older than {cutoff})")
    return n


def force_clear_cache(exchange: str):
    """Force-clear today's cache for an exchange (used by Refresh button)."""
    with _tx() as conn:
        n = conn.execute(
            "DELETE FROM stock_cache WHERE exchange = ? AND cache_date = ?",
            (exchange, _today()),
        ).rowcount
    logger.info(f"Force-cleared {n} cache rows for {exchange}")
    return n


# =============================================================================
# INSTRUMENT MAP
# =============================================================================

def save_instruments(instruments: list[dict]):
    """
    Bulk-save Kite instrument tokens. Only processes equities ('EQ').
    """
    data = []
    exchange_to_clear = set()
    for i in instruments:
        if i.get("instrument_type") != "EQ":
            continue
        exchange = i.get("exchange", "")
        if exchange:
            exchange_to_clear.add(exchange)

        ts = i["tradingsymbol"]
        if exchange == "BSE":
            symbol = str(i.get("exchange_token", ts))
        else:
            symbol = ts
            
        data.append((
            symbol,
            exchange,
            i["instrument_token"],
            i.get("name", ""),
            i.get("lot_size", 1),
            ts,
        ))

    with _tx() as conn:
        # Clear out old instruments for the exchanges we're updating
        # (this removes any lingering bonds/ETFs from before the EQ filter was added)
        for ex in exchange_to_clear:
            conn.execute("DELETE FROM instrument_map WHERE exchange = ?", (ex,))
            
        conn.executemany(
            """
            INSERT INTO instrument_map
                (symbol, exchange, inst_token, company, lot_size, tradingsymbol)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol, exchange) DO UPDATE SET
                inst_token    = excluded.inst_token,
                company       = excluded.company,
                lot_size      = excluded.lot_size,
                tradingsymbol = excluded.tradingsymbol
            """,
            data,
        )
    logger.info(f"Saved {len(data)} instrument tokens")


def get_tradingsymbols_for_scrip(scrip_codes: list[str], exchange: str = "BSE") -> dict:
    """
    Return {scrip_code: tradingsymbol} for BSE scrip codes.
    Used by fetch_quotes/fetch_ltp to translate scrip codes to Kite ticker names.
    """
    if not scrip_codes:
        return {}
    conn = _get_conn()
    placeholders = ",".join("?" * len(scrip_codes))
    rows = conn.execute(
        f"SELECT symbol, tradingsymbol FROM instrument_map "
        f"WHERE symbol IN ({placeholders}) AND exchange = ?",
        [*scrip_codes, exchange],
    ).fetchall()
    return {r["symbol"]: r["tradingsymbol"] for r in rows if r["tradingsymbol"]}


def get_instrument_token(symbol: str, exchange: str = "NSE") -> Optional[int]:
    conn = _get_conn()
    row  = conn.execute(
        "SELECT inst_token FROM instrument_map WHERE symbol=? AND exchange=?",
        (symbol, exchange),
    ).fetchone()
    return row["inst_token"] if row else None


def get_all_instrument_tokens(symbols: list[str], exchange: str = "NSE") -> dict:
    """Return {symbol: token} for a batch of symbols."""
    if not symbols:
        return {}
    conn   = _get_conn()
    placeholders = ",".join("?" * len(symbols))
    rows   = conn.execute(
        f"SELECT symbol, inst_token FROM instrument_map "
        f"WHERE symbol IN ({placeholders}) AND exchange=?",
        [*symbols, exchange],
    ).fetchall()
    return {r["symbol"]: r["inst_token"] for r in rows}


def get_all_stocks_from_db(exchange: str) -> list[tuple[str, str]]:
    """Retrieve all cached stocks for a given exchange from the instrument_map table."""
    conn = _get_conn()
    rows = conn.execute(
        "SELECT symbol, company FROM instrument_map WHERE exchange = ? ORDER BY symbol",
        (exchange,),
    ).fetchall()
    return [(r["symbol"], r["company"] if r["company"] else r["symbol"]) for r in rows if r["symbol"]]


# =============================================================================
# CACHE METADATA
# =============================================================================

def set_meta(key: str, value: str):
    with _tx() as conn:
        conn.execute(
            "INSERT INTO cache_meta (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, _now()),
        )


def get_meta(key: str, default: str = "") -> str:
    conn = _get_conn()
    row  = conn.execute(
        "SELECT value FROM cache_meta WHERE key=?", (key,)
    ).fetchone()
    return row["value"] if row else default


# =============================================================================
# CACHE BUILD LOG
# =============================================================================

def log_build_start(exchange: str, source: str, total: int, forced: bool) -> int:
    """Insert a build log row. Returns the row id."""
    with _tx() as conn:
        cur = conn.execute(
            "INSERT INTO cache_log "
            "(run_date, exchange, source, total, started_at, forced) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (_today(), exchange, source, total, _now(), int(forced)),
        )
        return cur.lastrowid


def log_build_finish(log_id: int, succeeded: int, failed: int, duration: float):
    with _tx() as conn:
        conn.execute(
            "UPDATE cache_log SET succeeded=?, failed=?, "
            "duration_sec=?, finished_at=? WHERE id=?",
            (succeeded, failed, duration, _now(), log_id),
        )


def get_build_history(limit: int = 10) -> list[dict]:
    conn = _get_conn()
    rows = conn.execute(
        "SELECT * FROM cache_log ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    return [dict(r) for r in rows]


# =============================================================================
# DB STATS (for UI info panel)
# =============================================================================

def get_db_stats() -> dict:
    """Return overall DB stats for display in the UI."""
    conn = _get_conn()

    def count(table):
        return conn.execute(f"SELECT COUNT(*) as n FROM {table}").fetchone()["n"]

    db_path = Path(str(CACHE_DB))
    size_mb = db_path.stat().st_size / (1024 * 1024) if db_path.exists() else 0

    last_build = get_meta("last_build_nse") or get_meta("last_build_bse") or "Never"

    return {
        "cache_rows":    count("stock_cache"),
        "instruments":   count("instrument_map"),
        "build_runs":    count("cache_log"),
        "db_size_mb":    round(size_mb, 2),
        "last_build":    last_build,
        "schema_version": SCHEMA_VERSION,
    }


# =============================================================================
# POSITIONS — open / closed trade tracking
# =============================================================================

def add_open_position(symbol: str, exchange: str, buy_price: float,
                      qty: int, open_date: str = None,
                      initial_high: float = 0.0,
                      stop_loss_pct: float = 0.10,
                      client_code: str = '',
                      target_price: float = None,
                      cost_tier: str = "0.10%",
                      strategy: str = "") -> int:
    """
    Record a newly opened position.
    highest_price starts at the stock's 52-week high (initial_high) so the
    stop loss is 52w_high − 10% from day one; it only ever moves up.
    """
    base = max(_clean_float(buy_price), _clean_float(initial_high))
    with _tx() as conn:
        cur = conn.execute(
            "INSERT INTO open_positions "
            "(symbol, exchange, buy_price, qty, open_date, highest_price, "
            " stop_loss_pct, client_code, target_price, max_price_held, min_price_held, cost_tier, strategy) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (symbol, exchange, _clean_float(buy_price), int(qty),
             open_date or _today(), base, _clean_float(stop_loss_pct), client_code, target_price,
             _clean_float(buy_price), _clean_float(buy_price), str(cost_tier), str(strategy)),
        )
        return cur.lastrowid


def get_open_positions() -> list[dict]:
    conn = _get_conn()
    rows = conn.execute(
        "SELECT * FROM open_positions ORDER BY id"
    ).fetchall()
    return [dict(r) for r in rows]


def update_position_high(position_id: int, highest_price: float):
    """Persist a new highest-price-since-buy (drives the trailing stop loss)."""
    with _tx() as conn:
        conn.execute(
            "UPDATE open_positions SET highest_price = ? WHERE id = ?",
            (_clean_float(highest_price), position_id),
        )


def update_position_sl_pct(position_id: int, sl_pct: float):
    """Update the trailing stop loss percentage of an open position."""
    with _tx() as conn:
        conn.execute(
            "UPDATE open_positions SET stop_loss_pct = ? WHERE id = ?",
            (_clean_float(sl_pct), position_id),
        )


def update_position_sl_strategy(position_id: int, strategy: int):
    """Update the active stop-loss strategy of an open position."""
    with _tx() as conn:
        conn.execute(
            "UPDATE open_positions SET sl_strategy = ? WHERE id = ?",
            (int(strategy), position_id),
        )


def update_position_buy_price(position_id: int, buy_price: float):
    """Update the buy price of an open position in the database."""
    with _tx() as conn:
        conn.execute(
            "UPDATE open_positions SET buy_price = ? WHERE id = ?",
            (_clean_float(buy_price), position_id),
        )


def update_position_cost_tier(position_id: int, cost_tier: str):
    """Update the cost category ('0.10%' or '0.20%') of an open position."""
    with _tx() as conn:
        conn.execute(
            "UPDATE open_positions SET cost_tier = ? WHERE id = ?",
            (str(cost_tier), position_id),
        )


def update_all_positions_cost_tier(cost_tier: str):
    """Update the cost category ('0.10%' or '0.20%') of all open positions."""
    with _tx() as conn:
        conn.execute(
            "UPDATE open_positions SET cost_tier = ?",
            (str(cost_tier),),
        )


def update_position_strategy(position_id: int, strategy: str):
    """Update the free-text strategy note of an open position."""
    with _tx() as conn:
        conn.execute(
            "UPDATE open_positions SET strategy = ? WHERE id = ?",
            (str(strategy).strip(), position_id),
        )


def update_closed_position_price(position_id: int, close_price: float, pnl: float):
    """Update the close price and P&L of a closed position."""
    with _tx() as conn:
        conn.execute(
            "UPDATE closed_positions SET close_price = ?, pnl = ? WHERE id = ?",
            (_clean_float(close_price), _clean_float(pnl), position_id),
        )


def close_position(position_id: int, close_price: float,
                   max_price_held: float = None,
                   min_price_held: float = None) -> Optional[dict]:
    """
    Move an open position to closed_positions, booking P&L.
    Returns the closed row as a dict, or None if the id doesn't exist.
    """
    if close_price <= 0:
        return None
    with _tx() as conn:
        row = conn.execute(
            "SELECT * FROM open_positions WHERE id = ?", (position_id,)
        ).fetchone()
        if not row:
            return None

        pnl = (close_price - row["buy_price"]) * row["qty"]

        final_max = max_price_held if max_price_held is not None else row["max_price_held"]
        final_min = min_price_held if min_price_held is not None else row["min_price_held"]

        c_max = [p for p in (row["buy_price"], close_price, final_max) if p is not None and p > 0]
        c_min = [p for p in (row["buy_price"], close_price, final_min) if p is not None and p > 0]
        final_max = max(c_max) if c_max else close_price
        final_min = min(c_min) if c_min else close_price

        cost_tier = row["cost_tier"] if ("cost_tier" in row.keys() and row["cost_tier"]) else "0.10%"
        strat_note = row["strategy"] if ("strategy" in row.keys() and row["strategy"]) else ""

        cur = conn.execute(
            "INSERT INTO closed_positions "
            "(symbol, exchange, buy_price, qty, open_date, "
            " close_date, close_price, pnl, client_code, "
            " max_price_held, min_price_held, cost_tier, strategy_note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (row["symbol"], row["exchange"], row["buy_price"], row["qty"],
             row["open_date"], _today(), _clean_float(close_price),
             _clean_float(pnl), row["client_code"] or '',
             _clean_float(final_max), _clean_float(final_min),
             str(cost_tier), str(strat_note)),
        )
        closed_id = cur.lastrowid
        conn.execute("DELETE FROM open_positions WHERE id = ?", (position_id,))

    return {
        "id":             closed_id,
        "symbol":         row["symbol"],
        "exchange":       row["exchange"],
        "buy_price":      row["buy_price"],
        "qty":            row["qty"],
        "open_date":      row["open_date"],
        "close_date":     _today(),
        "close_price":    close_price,
        "pnl":            pnl,
        "client_code":    row["client_code"] or '',
        "max_price_held": final_max,
        "min_price_held": final_min,
        "strategy_note":  strat_note,
        "cost_tier":      cost_tier,
    }


def get_closed_positions() -> list[dict]:
    conn = _get_conn()
    rows = conn.execute(
        "SELECT * FROM closed_positions ORDER BY id DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def delete_closed_positions(ids: list[int]) -> int:
    """Delete closed-position records by id. Returns the number removed."""
    ids = [int(i) for i in ids]
    if not ids:
        return 0
    placeholders = ",".join("?" * len(ids))
    with _tx() as c:
        cur = c.execute(
            f"DELETE FROM closed_positions WHERE id IN ({placeholders})", ids
        )
        deleted = cur.rowcount
    logger.info(f"delete_closed_positions: removed {deleted} of {len(ids)} requested")
    return deleted


# =============================================================================
# CUSTOM STOP LOSS
# =============================================================================

def update_position_custom_sl(position_id: int, custom_sl_price: float):
    """Set or clear a custom absolute stop loss."""
    with _tx() as conn:
        conn.execute(
            "UPDATE open_positions SET custom_sl_price = ? WHERE id = ?",
            (custom_sl_price, position_id),
        )


def update_position_target(position_id: int, target_price: float):
    """Set or clear a custom take-profit target."""
    with _tx() as conn:
        conn.execute(
            "UPDATE open_positions SET target_price = ? WHERE id = ?",
            (target_price, position_id),
        )


def clear_custom_sl(position_id: int):
    """Clear the custom SL, reverting to the trailing percentage SL."""
    with _tx() as conn:
        conn.execute(
            "UPDATE open_positions SET custom_sl_price = NULL WHERE id = ?",
            (position_id,),
        )


# =============================================================================
# POSITION EXTREMES TRACKING (for MFE / Drawdown analytics)
# =============================================================================

def update_position_extremes(position_id: int, max_price: Optional[float],
                             min_price: Optional[float]):
    """Update the max/min price held for an open position."""
    with _tx() as conn:
        conn.execute(
            "UPDATE open_positions SET max_price_held = ?, min_price_held = ? "
            "WHERE id = ?",
            (max_price, min_price, position_id),
        )


# =============================================================================
# STRATEGY NOTES (closed positions)
# =============================================================================

def update_strategy_note(closed_id: int, note: str):
    """Update the free-text strategy note on a closed position."""
    with _tx() as conn:
        conn.execute(
            "UPDATE closed_positions SET strategy_note = ? WHERE id = ?",
            (note, closed_id),
        )


# =============================================================================
# CORPORATE FILINGS (News & Events)
# =============================================================================

def save_filings(symbol: str, exchange: str, filings: list[dict]):
    """Save a list of corporate filings to the local cache."""
    if not filings:
        return
    conn = _get_conn()
    now = _now()
    
    with _tx() as conn:
        for f in filings:
            title = f.get("title", "").strip().lower()
            conn.execute(
                """
                INSERT OR IGNORE INTO corporate_filings 
                (symbol, exchange, category, title, details, announcement_date, fetched_at, link)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    exchange,
                    f.get("category", ""),
                    title,
                    f.get("details", ""),
                    f.get("announcement_date", ""),
                    now,
                    f.get("link", "")
                )
            )


# =============================================================================
# BONUS ANNOUNCEMENTS
# =============================================================================

def get_seen_bonus_keys() -> set[str]:
    """Return all dedup keys seen so far."""
    conn = _get_conn()
    rows = conn.execute("SELECT key FROM bonus_announcements").fetchall()
    return {r["key"] for r in rows}

def has_any_splits() -> bool:
    """Check if there are any stock splits in the DB (useful for detecting upgrades)."""
    conn = _get_conn()
    try:
        count = conn.execute("SELECT COUNT(*) FROM bonus_announcements WHERE event_type = 'Split'").fetchone()[0]
        return count > 0
    except Exception:
        return False


def save_bonus_announcement(ann: dict) -> bool:
    """Insert one announcement. Returns True if newly inserted, False if duplicate."""
    conn = _get_conn()
    now = _now()
    try:
        with _tx() as conn:
            exists = conn.execute("SELECT 1 FROM bonus_announcements WHERE key = ?", (ann["key"],)).fetchone()
            if exists:
                return False
                
            cursor = conn.execute(
                """
                INSERT INTO bonus_announcements
                (key, company, symbol_bse, symbol_nse, ratio, pdf_url, source, event_type, raw_title, announcement_time, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ann["key"],
                    ann["company"],
                    ann.get("symbol_bse", ""),
                    ann.get("symbol_nse", ""),
                    ann.get("ratio", ""),
                    ann.get("pdf_url", ""),
                    ann["source"],
                    ann.get("event_type", "Bonus"),
                    ann["raw_title"],
                    ann["announcement_time"],
                    now,
                )
            )
            return cursor.rowcount > 0
    except Exception as e:
        logger.error(f"Failed to save bonus announcement {ann.get('key')}: {e}")
        return False


def get_all_bonus_announcements(limit: int = 200) -> list[dict]:
    """Return the latest N announcements for the UI table."""
    conn = _get_conn()
    rows = conn.execute(
        "SELECT * FROM bonus_announcements ORDER BY fetched_at DESC LIMIT ?",
        (limit,)
    ).fetchall()
    return [dict(r) for r in rows]

def get_cached_filings(symbol: str, exchange: str, max_age_hours: int = 24) -> tuple[list[dict], bool]:
    """
    Return cached corporate filings for a symbol.
    Returns (filings, is_stale). is_stale is True if the newest fetched_at is older than max_age_hours.
    """
    conn = _get_conn()
    rows = conn.execute(
        "SELECT * FROM corporate_filings "
        "WHERE symbol = ? AND exchange = ? "
        "ORDER BY announcement_date DESC "
        "LIMIT 50",
        (symbol, exchange),
    ).fetchall()
    
    filings = [dict(r) for r in rows]
    is_stale = True
    if filings:
        newest = max(f["fetched_at"] for f in filings)
        newest_dt = datetime.strptime(newest, "%Y-%m-%d %H:%M:%S")
        if datetime.now() - newest_dt < timedelta(hours=max_age_hours):
            is_stale = False
            
    return filings, is_stale


# =============================================================================
# CLIENT MANAGEMENT
# =============================================================================

def add_client(client_code: str) -> int:
    """Register a new client. Returns the client id."""
    with _tx() as conn:
        cur = conn.execute(
            "INSERT INTO clients (client_code, created_at) VALUES (?, ?)",
            (client_code.strip().upper(), _now()),
        )
        return cur.lastrowid


def get_clients() -> list[dict]:
    """Return all registered clients."""
    conn = _get_conn()
    rows = conn.execute(
        "SELECT * FROM clients ORDER BY client_code"
    ).fetchall()
    return [dict(r) for r in rows]


def remove_client(client_code: str) -> tuple[bool, str]:
    """
    Delete a client code. Blocks if any open positions still reference it.
    Returns (success: bool, message: str).
    """
    code = client_code.strip().upper()
    try:
        with _tx() as conn:
            count = conn.execute(
                "SELECT COUNT(*) as n FROM open_positions WHERE client_code = ?",
                (code,),
            ).fetchone()["n"]
            if count > 0:
                return False, f"Cannot delete — {count} open position(s) use client '{code}'."
            conn.execute("DELETE FROM clients WHERE client_code = ?", (code,))
        return True, f"Client '{code}' deleted."
    except Exception as e:
        logger.error(f"Failed to remove client {code}: {e}")
        return False, f"Error: {str(e)}"


# =============================================================================
# HELPERS
# =============================================================================

def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def backup_database(backup_dir: str = "backups") -> str:
    """Create a point-in-time snapshot of the database, rotating backups older than 2 days."""
    import os
    import glob
    
    # Store backups in app directory parallel to cache.db
    base_dir = CACHE_DB.parent
    backup_path = base_dir / backup_dir
    backup_path.mkdir(exist_ok=True, parents=True)
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest_file = backup_path / f"cache_{timestamp}.db"
    
    with _tx() as conn:
        bck = sqlite3.connect(str(dest_file))
        with bck:
            conn.backup(bck)
        bck.close()
        
    logger.info(f"Database backed up to {dest_file}")
        
    # Rotate: remove backups older than 2 days
    cutoff_time = time.time() - (2 * 24 * 60 * 60)
    for f in glob.glob(str(backup_path / "cache_*.db")):
        if os.path.getmtime(f) < cutoff_time:
            try:
                os.remove(f)
                logger.info(f"Removed old backup: {f}")
            except Exception as e:
                logger.warning(f"Failed to remove old backup {f}: {e}")
                
    return str(dest_file)


# =============================================================================
# STRATEGY NOTES (TAB 6)
# =============================================================================

def add_strategy_note(strategy_type: str, comments: str, entry_date: str = None) -> int:
    """Record a new strategy note. entry_date defaults to today's date if not provided."""
    date_str = str(entry_date).strip() if entry_date else _today()
    with _tx() as conn:
        cur = conn.execute(
            "INSERT INTO strategy_notes (entry_date, strategy_type, comments) VALUES (?, ?, ?)",
            (date_str, str(strategy_type).strip(), str(comments).strip())
        )
        return cur.lastrowid


def get_strategy_notes() -> list[dict]:
    """Fetch all strategy notes ordered by entry_date DESC, id DESC."""
    conn = _get_conn()
    rows = conn.execute(
        "SELECT id, entry_date, strategy_type, comments, created_at FROM strategy_notes ORDER BY entry_date DESC, id DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def update_strategy_note_field(note_id: int, field: str, value: str):
    """Update a specific field (entry_date, strategy_type, comments) of a strategy note."""
    if field not in ("entry_date", "strategy_type", "comments"):
        raise ValueError(f"Invalid field: {field}")
    with _tx() as conn:
        conn.execute(
            f"UPDATE strategy_notes SET {field} = ? WHERE id = ?",
            (str(value).strip(), int(note_id))
        )


def delete_strategy_notes(note_ids: list[int]):
    """Delete strategy notes by their IDs."""
    if not note_ids:
        return
    placeholders = ",".join("?" * len(note_ids))
    with _tx() as conn:
        conn.execute(
            f"DELETE FROM strategy_notes WHERE id IN ({placeholders})",
            note_ids
        )