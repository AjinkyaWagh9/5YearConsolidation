---
tags: [concept, architecture, ui]
---
# Dynamic Categorical Stop Loss

**What is it?**
A tracking system for open stock positions that moves away from global parameters. Each stock is assigned its own unique trailing stop loss percentage (e.g., 5%, 10%, 20%). The system groups and prioritizes stocks based on their SL threshold.

**Why do we care?**
Not all trades have the same risk profile. A highly volatile small-cap stock might need a 20% trailing stop, whereas a blue-chip index stock might need a tight 5% stop. Grouping them allows the user to mentally account for risk buckets.

**Implementation in 5YearHigh:**
- **Database:** `open_positions` table has a `stop_loss_pct` REAL column. SQLite migrations are used to safely inject this into existing databases.
- **Model Layer:** The PySide `OpenPositionsModel` calculates trailing values dynamically per row. A `QSortFilterProxyModel` wraps this to natively sort rows by SL percentage (tightest stops float to the top) and allows dropdown filtering.
- **Notification Engine:** A cross-platform fail-safe `os_notify` wrapper attempts to trigger native OS notifications (macOS `osascript`, Windows `plyer`). If OS permissions block it, it `try-except` falls back to in-app PySide Toasts so alerts are never missed.
- **UI:** A "🔇 Mute Alerts" toggle in the header immediately silences both OS and Toast alerts, routing them only to the quiet status bar.

**Code Pointers / Implementation:**
- `db.py` -> `update_position_sl_pct()` and migrations.
- `main.py` -> `SLFilterProxyModel`, `os_notify()`, `_on_sl_warning()`.
- `positions.py` -> `compute_position_metrics()`.
