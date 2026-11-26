---
status: active
tags: [project, trading]
---
# 5YearHigh

**Goal:** Build a low-latency, real-time stock screener tracking proximity to 5-year highs with volume confirmation.

## Core Architecture
- **Data Providers:** 
  - Primary (Live Ticks): [[Kite-Connect-API]] (WebSockets & REST)
  - Historical Data (Cache Build): `yfinance` (Generates daily cache of 5Y highs)
  - Charts (Live OHLCV): `tvDatafeed` (Bypasses Kite's historical data limits for charting)
- **Engine Logic:** Stepwise proximity check (1% to 5%) and volume filter (Traded Value > 10L).
- **Concurrency:** Qt Main Thread + Twisted Reactor (for WS) + Worker Threads for historical fetching and database operations.
- **Data Storage:** SQLite (`db.py`) handling high-frequency positional updates, cached daily 5Y data, and complete Kite instrument maps.

## Key Technical Decisions
- We use a [[Token-Bucket-Rate-Limiter]] to respect Kite's 3 req/sec limit on historical data (when not using `tvDatafeed`).
- The [[Twisted-Reactor-Singleton]] issue: We can never `stop()` the ticker reactor, otherwise we can't reconnect. We use logical disconnects (unsubscribing tokens) instead.
- Subscriptions are capped at 3000 tokens (Kite limit). We prioritize NSE over BSE when limits are hit.
- **BSE Scrip Format:** BSE instruments are stored and referenced using robust numeric scrip codes, removing expiry date suffixes to ensure compatibility across Kite, yfinance, and tvDatafeed.
- **Three-Layer Crash Capture:** Guaranteed traceback capture using standard Python logging, native `faulthandler`, and a raw `sys.excepthook` dump (`crash.txt`).

## Open Problems
- [ ] Handle Kite token expiration gracefully mid-session.
- [ ] Optimize the `_process_batch` lock contention if ticks exceed 5000/sec.

## Feature Log
- **BSE Scrip Codes:** Migrated BSE instruments to use purely numeric scrip codes (without expiry dates) to ensure consistency across Kite, yfinance, and tvDatafeed.
- **tvDatafeed Integration:** Replaced reliance on Kite for intraday chart data with `tvDatafeed` via background workers (`ChartFetchWorker`) to provide responsive, limit-free charting.
- **Selectable Stop Loss Strategies:** The Stop Loss logic has been completely upgraded into three distinct, per-position strategies: Trailing 5-Year High %, Fixed % Below Buy Price, and Custom Absolute Price. Positions clearly display their active strategy in the UI, and legacy custom SLs were seamlessly migrated.
- **Profit Target Tracker:** Users can now set custom Profit Targets (by % or absolute price) via context menus. A new dedicated "🎯 Target Tracker" dashboard monitors these positions, automatically sorting them by proximity to their target, calculating potential profits, and alerting users visually and audibly when targets are hit.
- **Client Account Tracking:** Added the ability to track stocks across multiple client accounts. The system allows adding, managing, and deleting client codes via a database table. Positions can be filtered by client code, and multiple lots of the same stock across different clients are individually tracked but updated concurrently via the same websocket ticks.
- **Closed Positions Analytics:** Rebuilt the Closed Positions section to provide deeper analytics, showing realized profits/losses, holding duration, and performance metrics formatted efficiently.
- **UI Streamlining:** Cleaned up the Open Positions header to remove redundant labels and reduce visual clutter, favoring a minimalist icon-driven layout.

## Issue Log & Resolutions

### Historical Issues (Pre-2026-07-01)
- **Open Positions CMP Not Updating for External Stocks:** Manually added positions (external stocks) weren't receiving price ticks because the WebSocket was only subscribing to the 5-year high cache list. **Fix:** Updated `ticker.py` to dynamically fetch and subscribe to tokens for newly added external positions, and bypassed the cache-check filter for owned positions during batch processing.
- **Autocomplete Missing External Stocks:** The `QCompleter` dropdown was originally sourced only from the 5-year high `stock_cache`. **Fix:** Modified `main.py` to source autocomplete symbols from the master `instrument_map` table, allowing users to search and add any NSE/BSE stock.
- **Cache Builder Failing (2271 invalid stocks):** `yfinance` returns a final row of `NaN`s when querying on an active trading day with an explicit `end` date. The script parsed this as `0.0`, triggering an empty-data sanity check. **Fix:** Updated `cache_builder.py` to explicitly drop `NaN`s before calculating the `last_close` and 10-day volume average.
- **PyInstaller Generating Two EXEs:** The build process was generating both `5YearHigh.exe` and `KiteLogin.exe`. This is by design: the `.spec` file is configured to build a windowed GUI app (`console=False`) and a separate standalone CLI app (`console=True`) for automating the daily Kite login process from the terminal.

### Critical Bugs Fixed (2026-07-01)

#### Bug: Chart Shows Stale Stock Graph, Then Crashes
**Symptom:** User clicks stock A → chart renders stock A's graph. User clicks stock B before stock A's fetch completes → chart header shows "B", but the graph still displays stock A's data. Then the app crashes.
**Fix:** 
- **Request token guard** (`chart_panel.py`): Each fetch now increments a monotonic counter (`_req_seq`), and every worker is stamped with the `req_id` it was started with. When a result arrives, it is dropped if `req_id != self._req_seq`.

#### Bug: Windows `.exe` Crashes Leave No Trace
**Fix:** Three-layer crash capture (`main.py`):
- **Layer 1: Python logging** (`5yearhigh.log`) 
- **Layer 2: Direct exception dump** (`crash.txt`) 
- **Layer 3: Fault handler** (`faulthandler.log`) 

#### Bug: PyInstaller Build Produces Weird Folder Structure (One-File, Not One-Folder)
**Fix:**
- Updated `5yearhigh.spec` to use `exclude_binaries=True` in both `EXE()` calls, and added a `COLLECT()` step that gathers all binaries and data into one clean `dist\5YearHigh\` folder.

#### Build Documentation
Created `[[BUILD.md]]` — comprehensive Windows build guide.

---

## Status Summary (Post-2026-07-13)
- ✅ **BSE Scrip Codes:** Successfully transitioned BSE instruments to use numeric scrip codes, improving integration with charting and caching providers.
- ✅ **tvDatafeed Charting:** Chart rendering is now fully backed by `tvDatafeed`, bypassing Kite API historical limits.
- ✅ **Crash logging:** Three-layer capture guarantees every crash leaves a trace (`crash.txt`, `5yearhigh.log`, `faulthandler.log`).
- ✅ **Build folder structure:** Corrected to proper one-folder layout; no more weird directories.
---
