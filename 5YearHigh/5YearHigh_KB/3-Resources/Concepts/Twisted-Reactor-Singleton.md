---
tags: [concept, python, twisted, bug-fix]
---
# Twisted Reactor Singleton Problem

**What is it?**
The KiteConnect WebSocket ticker relies on Twisted. In Twisted, the `reactor` is a singleton and is **not restartable**. If you call `reactor.stop()`, you cannot start it again in the same Python process (`ReactorNotRestartable` error).

**Why do we care?**
In 5YearHigh, users need to switch between NSE, BSE, or BOTH exchanges. Initially, we might think to disconnect the WebSocket and reconnect. If we stop the ticker, the reactor dies, and the app must be completely restarted to reconnect.

**The Solution:**
Instead of stopping the ticker/reactor, we perform a **logical disconnect**:
1. Keep the reactor running.
2. `unsubscribe()` all tokens.
3. To switch exchanges, we build the new token map and `subscribe()` to the new tokens on the *existing* active connection.

**Code Pointers:**
- `ticker.py` -> `KiteTickerWorker.disconnect()` and `KiteTickerWorker.change_exchange()`
