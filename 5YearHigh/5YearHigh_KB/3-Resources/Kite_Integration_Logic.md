# Kite API Integration & Live Screening Logic

This document explains the architecture and logic behind the Kite API integration within the 5YearHigh Pro application. It details how authentication is handled, how historical and live data are fetched, and how background workers and threads are used to ensure smooth performance.

## 1. Authentication and Initialization (`kite_login.py`)

The application requires a valid Kite session to access historical and real-time data. This is handled by `kite_login.py`, which is run once daily.

*   **Process**:
    1.  It starts a local HTTP server (`127.0.0.1:8080`) to capture the redirect from Zerodha.
    2.  It opens the user's browser to the Kite login page using the `KITE_API_KEY`.
    3.  After the user logs in, Zerodha redirects to the local server with a `request_token`.
    4.  The script captures the `request_token` and exchanges it for an `access_token` using the `KITE_API_SECRET`.
    5.  The `access_token` is saved locally (usually in `data/access_token.json`) for the main app to use.
*   **Instrument Caching**: As part of the login process, the script also fetches and caches the latest instrument lists (NSE and BSE) from Kite. This is crucial because Kite assigns a unique `instrument_token` to each stock, which is required for fetching historical data and subscribing to live WebSocket feeds.

## 2. Data Providers & Rate Limiting (`engine.py`)

The `engine.py` file defines the core logic for fetching data and screening stocks. It uses a dual-provider approach:
*   **Primary**: `KiteProvider` (Zerodha Kite Connect API for real-time and accurate data).
*   **Fallback**: `YFinanceProvider` (Yahoo Finance for delayed, free data).

### Rate Limiting
Kite imposes strict rate limits (e.g., 3 historical requests per second). To prevent the app from being blocked:
*   A `RateLimiter` class (Token Bucket algorithm) is implemented.
*   It is shared across all worker threads (`_kite_rate_limiter = RateLimiter(max_calls=3, period=1.0)`).
*   Workers call `_kite_rate_limiter.wait()` before making a historical API request. This blocks the specific thread without blocking the main UI thread.
*   Retries with exponential backoff (1s, 2s, 4s) are implemented for `Too Many Requests` errors.

### Batch Operations
For Last Traded Price (LTP) and Quotes, the `KiteProvider` chunks requests (up to 500 symbols per call) to efficiently update prices without hitting rate limits.

## 3. Real-Time Live Screening (`ticker.py`)

The `ticker.py` file manages the live WebSocket connection using `KiteTicker`.

### WebSocket Singleton Architecture
*   **Twisted Reactor Constraints**: The underlying KiteTicker uses the Twisted reactor framework. The reactor is a **singleton**—once started, if it is stopped, it cannot be restarted in the same Python process.
*   **Connection Strategy**: To handle this, `ticker.stop()` is never called. Instead, to change exchanges or disconnect, the app **unsubscribes** all tokens (`ticker.unsubscribe()`) and keeps the reactor running in the background. To reconnect, it simply subscribes to the new tokens.

### Batch Processing of Ticks
Live prices update extremely fast, generating thousands of ticks per second. Updating the UI for every single tick would freeze the application.
*   **Tick Accumulation**: As ticks arrive from the WebSocket, they are caught in the `_on_ticks` callback and temporarily stored in a dictionary (`_pending_ticks`).
*   **Main Thread Processing**: A Qt timer (`QTimer`) fires every 100ms (`TICK_BATCH_MS`). It locks the dictionary, copies the batch of ticks, clears the pending queue, and then processes the batch on the main thread.
*   **Efficiency**: This ensures that even during market volatility, the UI only updates 10 times a second, screening 3000 symbols in < 2ms.

## 4. Screening Logic

When a tick is processed, it goes through two primary filters:

1.  **Proximity Filter**: Checks how close the current price (`cmp`) is to the 5-year high. It evaluates in stages: AT/ABOVE -> within 1% -> 2% -> 3% -> 4% -> 5%.
2.  **Volume Filter**: Checks if the `traded_value` (volume_traded * CMP) is greater than the minimum threshold (e.g., ₹10 lakh).

If a stock passes both, it triggers a `row_added` or `tick_update` signal to display in the UI. If it hits a new 5-year high with sufficient volume, it emits an `alert_triggered` signal.

## 5. Workers and Concurrency

The application heavily utilizes concurrency to prevent UI blocking:

*   **KiteTicker Thread**: The Kite WebSocket client runs on a dedicated background daemon thread.
*   **Batch Timer (`QTimer`)**: Runs on the main UI thread, pulling data safely from the WebSocket thread using thread locks (`threading.Lock()`).
*   **Thread Safety**: Locks are used extensively (e.g., `_tick_lock`, `_maps_lock`, `_active_lock`) to prevent race conditions when the background WebSocket thread writes ticks while the main thread reads them, or when the user switches exchanges and the internal symbol maps are being rebuilt.

## Summary Flow
1. Run `kite_login.py` (saves token, caches instruments).
2. Start `main.py`.
3. `KiteTickerWorker` starts, loads cached instruments, and connects to Kite WebSocket.
4. Ticks stream in via background thread and are batched.
5. `QTimer` processes batches every 100ms, running the `engine.py` screening logic.
6. Qt Signals update the GUI and trigger alerts.
