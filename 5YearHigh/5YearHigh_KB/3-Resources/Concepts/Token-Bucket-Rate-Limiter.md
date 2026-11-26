---
tags: [concept, architecture, algorithm]
---
# Token Bucket Rate Limiter

**What is it?**
An algorithm used to control the rate of outgoing requests or incoming traffic. It guarantees that we don't exceed `X` calls per `Y` seconds.

**Why do we care?**
Zerodha's Kite Historical API strictly rate-limits to 3 requests per second. If we blast it during the caching phase, we get HTTP 429 Too Many Requests and IP bans.

**Implementation in 5YearHigh:**
We implemented a thread-safe token bucket in `engine.py`.
- We maintain a list of timestamps (`_calls`).
- Before a request, we lock and prune timestamps older than the window (1 second).
- If the list length >= 3, we calculate `sleep_for = period - (now - oldest_call)`.
- We sleep *outside* the lock so we don't block other threads from doing their checks.

**Code Pointers:**
- `engine.py` -> `class RateLimiter`
