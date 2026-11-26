---
tags: [concept, quantitative-finance, volatility, architecture, future-scope]
date: 2026-09-03
---

# 20-Day Standard Deviation & Realized Volatility

## 1. Overview & Concept
**20-Day Standard Deviation ($\sigma_{20D}$)** measures the historical/realized volatility of a stock over approximately one trading month (~20 trading days). It quantifies the expected dispersion of day-to-day price moves around the mean.

### Mathematical Definitions
1. **Percentage Return Volatility ($\sigma_{\%}$)**:
   $$R_t = \frac{\text{Close}_t - \text{Close}_{t-1}}{\text{Close}_{t-1}} \times 100$$
   $$\sigma_{\%} = \sqrt{\frac{1}{N-1}\sum_{t=1}^{N}(R_t - \bar{R})^2}$$
   *Allows apples-to-apples volatility comparison across stocks of differing nominal prices (e.g. MRF vs Tata Steel).*

2. **Absolute Point Volatility ($\sigma_{\text{points}}$)**:
   $$\Delta_t = \text{Close}_t - \text{Close}_{t-1}$$
   $$\sigma_{\text{points}} = \sqrt{\frac{1}{N-1}\sum_{t=1}^{N}(\Delta_t - \bar{\Delta})^2}$$
   *Quantifies expected daily move in Rupee/point terms for precise stop-loss and target calculations.*

---

## 2. Current Implementation (Engine, Storage, & GUI Table)

The 20-Day Standard Deviation is active across both the backend and GUI:

1. **Database Schema & Migrations (`Scripts/db.py`)**:
   - `stock_cache` table includes `std_20d_pct` (`REAL NOT NULL DEFAULT 0`) and `std_20d_pts` (`REAL NOT NULL DEFAULT 0`).
   - SQLite migrations **v24** and **v25** automatically migrate existing database files.
   - `get_cached()`, `get_cached_batch()`, `set_cached()`, `bulk_set_cached()`, and `recompute_cached_highs()` store and return `std_20d_pct` and `std_20d_pts`.

2. **Parallel Historical Fetcher (`Scripts/cache_builder.py` & `Scripts/cache.py`)**:
   - Computes sample standard deviation across the most recent 21 candles (20 daily transitions).

3. **Market Alert Scanner Table (`Scripts/main.py`)**:
   - Added **`20D StdDev (₹)`** as an active column in the Market Alert Monitor table.
   - Values are rendered dynamically in Rupees (e.g. `₹42.30`), color-coded in accent blue with rich tooltips (`₹42.30 (±1.85%/day)`).
   - Fully interactive sorting: click the column header to sort breakout stocks by their absolute rupee daily standard deviation.

---

## 3. Future Scope Integrations

The following UI and algorithmic integrations remain documented for subsequent phases:

### Future Integration #1: Slide-in Detail Drawer & Chart Overlay (`Scripts/chart_panel.py`)
* **Key Stats Grid Card**:
  * Add a `"20D Volatility"` card in `sg_frame` displaying `±X.XX% (₹Y.YY)`.
  * Display the **Expected 1-Day Range** at $1\sigma$ (68% probability) and $2\sigma$ (95% probability).
* **Chart Bollinger Bands Overlay**:
  * Add an interactive toggle on the chart canvas to draw standard Bollinger Bands:
    $$\text{Upper Band} = \text{SMA}_{20} + 2\sigma, \quad \text{Lower Band} = \text{SMA}_{20} - 2\sigma$$

### Future Integration #2: Open Positions Dynamic Volatility Stop Loss (`Scripts/positions.py`)
* **New Strategy Option**: Add `"Volatility Trailing (2σ)"` to `_STRATEGY_LABELS`.
* **Formula**:
  $$\text{Stop Loss} = \text{Period High} - (2 \times \sigma_{\text{points}})$$
