# **Consolidation — Technical Specification & Implementation Document**

This document defines the architecture, quantitative logic, data pipeline, and UI parameters for **Consolidation**. It provides the complete implementation details for a developer or coding agent to build the screening engine and integrate it into the application.

## **1\. Executive Summary & Objective**

The screener identifies equity instruments that have suffered a major macro decline from their multi-year peak and are currently stabilizing in an extended, low-volatility base (consolidation phase).  
The tool functions strictly as a **stage screener**, not a trade-execution trigger. It displays all qualifying instruments currently residing within the defined consolidation corridor, along with trend indicators and liquidity metrics.

## **2\. Core Quantitative Logic & Pipeline**

[Universe Ingestion: Zerodha Kite Connect & Local 5Y Parquet Dataset]  
                         │  
                         ▼  
             [Step 1: Liquidity Filter]  
         30-Day Avg Daily Turnover (₹) ≥ User Custom Input  
                         │  
                         ▼  
       [Step 2: Macro Peak & Drawdown Check]  
        Lookback: 1Y / 2Y / 3Y / 5Y (Adjusted)  
         Drop: (Peak \- Lowest\_Low) / Peak ≥ X%  
                         │  
                         ▼  
        \[Step 3: Base Consolidation Window\]  
           Slice Recent N Days (30 / 60 / 90\)  
             Mean \= Average(Close\[N\])  
     Corridor \= \[0.80 × Mean, 1.20 × Mean\] (±20%)  
                         │  
                         ▼  
        \[Step 4: Outlier & In-Range Tolerance\]  
     ≥95% of Close prices in window within corridor  
                CMP within corridor  
                         │  
                         ▼  
        \[Step 5: Visual Indicators & Display\]  
           Compute 10 DMA and 21 DMA  
         Flag: 10 DMA \> 21 DMA (✅ / ❌)

## **3\. Detailed Parameter Specifications**

### **Filter 1: Lookback Period (Peak Detection)**

* **UI Input:** Dropdown menu  
* **Values:** 1 Year (252 bars), 2 Years (504 bars), 3 Years (756 bars), 5 Years (1260 bars)  
* **Logic:**  
  * Extract the maximum high price in the lookback window:  
    $$\\text{Peak High} \= \\max(\\text{High}\_{t \- L : t})$$  
  * Record Peak Date corresponding to this maximum.

### **Filter 2: Drop from Peak Threshold**

* **UI Input:** Dropdown menu  
* **Values:** 30%, 40%, 50%, 60%, 70%  
* **Logic:**  
  * Calculate the maximum drawdown following the peak:  
    $$\\text{Max Drawdown} \= \\frac{\\text{Peak High} \- \\min(\\text{Low}\_{\\text{peak\\\_date} : t})}{\\text{Peak High}}$$  
  * Condition: $\\text{Max Drawdown} \\ge \\text{Selected Threshold}$.  
  * Guard condition: Current Market Price (CMP) must remain depressed (e.g., $\\text{CMP} \\le 0.85 \\times \\text{Peak High}$) to prevent selecting assets that have already recovered.

### **Filter 3: Consolidation Duration ($N$-Day Window)**

* **UI Input:** Numeric input box (Trading days)  
* **Default:** 60  
* **Logic:**  
  * Slice the most recent $N$ completed trading bars up to the current date:  
    $$\\text{Window} \= \\text{DataFrame.iloc}\[-N:\]$$

### **Filter 4: ±20% Base Corridor & Tolerance**

* **Center Line Calculation:**  
  $$\\text{Mean}\_{\\text{base}} \= \\frac{1}{N} \\sum\_{i=1}^{N} \\text{Close}\_i$$  
* **Corridor Boundaries:**  
  $$\\text{Lower Bound} \= 0.80 \\times \\text{Mean}\_{\\text{base}}$$  
  $$\\text{Upper Bound} \= 1.20 \\times \\text{Mean}\_{\\text{base}}$$  
* **Candle Check:** Evaluated strictly on the **Close** price of each bar in the $N$-day window.  
* **Outlier Tolerance:**  
  $$\\text{In-Range Percentage} \= \\frac{\\sum\_{i=1}^{N} \\mathbb{I}(\\text{Lower Bound} \\le \\text{Close}\_i \\le \\text{Upper Bound})}{N} \\times 100$$  
  * Condition: $\\text{In-Range Percentage} \\ge 95\\%$.  
* **Current Position Check:**  
  * Condition: $\\text{Lower Bound} \\le \\text{CMP} \\le \\text{Upper Bound}$.

### **Filter 5: 30-Day Average Daily Turnover (Liquidity)**

* **UI Input:** Numeric input box with unit dropdown (`Cr` / `Lakh`).  
* **Default:** `1 Cr` (₹1 Crore daily turnover)  
* **Logic:**  
  $$\text{Turnover}_i = \text{Close}_i \times \text{Volume}_i$$  
  $$\text{Avg Turnover}_{30\text{d}} = \frac{1}{30} \sum_{i=1}^{30} \text{Turnover}_i$$  
  * Condition: $\text{Avg Turnover}_{30\text{d}} \ge \text{Selected Turnover Threshold}$.

### **Indicator: DMA Crossover Status**

* **Type:** Visual column / status tag (Not a hard exclusion filter).  
* **Moving Averages:** Simple Moving Average over 10 and 21 periods:  
  $$\\text{DMA}\_{10} \= \\text{SMA}(\\text{Close}, 10), \\quad \\text{DMA}\_{21} \= \\text{SMA}(\\text{Close}, 21)$$  
* **Condition:**  
  * If $\\text{DMA}\_{10} \> \\text{DMA}\_{21}$: Display **✅**  
  * Else: Display **❌**

## **4\. Engine Implementation (recovery\_scanner.py)**

Python  
import numpy as np  
import pandas as pd  
import yfinance as yf

def evaluate\_base\_candidate(  
    df: pd.DataFrame,  
    lookback\_days: int \= 756,  \# Default 3Y  
    min\_drop\_pct: float \= 0.50,  \# Default 50%  
    base\_window\_days: int \= 63,  \# Default \~3M  
    band\_pct: float \= 0.20,  \# Default ±20%  
    tolerance\_pct: float \= 0.95,  \# Default 95%  
    min\_avg\_volume: int \= 100000,  
) \-\> dict | None:  
    """Evaluates whether an equity DataFrame qualifies as a consolidating Fallen Giant.

    Assumes df has DateTimeIndex and adjusted columns: \['Open', 'High', 'Low',  
    'Close', 'Volume'\].  
    """  
    if (  
        df is None  
        or len(df) \< base\_window\_days  
        or len(df) \< min(lookback\_days, 252)  
    ):  
        return None

    \# 1\. Liquidity Pre-filter  
    avg\_vol\_30 \= df\["Volume"\].iloc\[-30:\].mean()  
    if avg\_vol\_30 \< min\_avg\_volume:  
        return None

    \# 2\. Slice Lookback Period for Macro Peak  
    lookback\_df \= df.iloc\[-lookback\_days:\]  
    peak\_high \= lookback\_df\["High"\].max()  
    peak\_date \= lookback\_df\["High"\].idxmax()

    \# Calculate post-peak trough  
    post\_peak\_df \= lookback\_df.loc\[peak\_date:\]  
    trough\_low \= post\_peak\_df\["Low"\].min()  
    max\_drop \= (peak\_high \- trough\_low) / peak\_high

    cmp \= df\["Close"\].iloc\[-1\]  
    current\_drop \= (peak\_high \- cmp) / peak\_high

    \# Macro conditions: Must have dropped by threshold and not fully recovered  
    if max\_drop \< min\_drop\_pct or current\_drop \< (min\_drop\_pct \* 0.7):  
        return None

    \# 3\. Base Window Extraction & Corridor Construction  
    base\_df \= df.iloc\[-base\_window\_days:\]  
    mean\_close \= base\_df\["Close"\].mean()  
    if mean\_close \<= 0:  
        return None

    lower\_boundary \= mean\_close \* (1.0 \- band\_pct)  
    upper\_boundary \= mean\_close \* (1.0 \+ band\_pct)

    \# 4\. Outlier Tolerance Check (Only Close prices evaluated)  
    closes \= base\_df\["Close"\]  
    in\_range\_count \= ((closes \>= lower\_boundary) & (closes \<= upper\_boundary)).sum()  
    in\_range\_ratio \= in\_range\_count / base\_window\_days

    if in\_range\_ratio \< tolerance\_pct:  
        return None

    \# CMP must be actively within the base corridor  
    if not (lower\_boundary \<= cmp \<= upper\_boundary):  
        return None

    \# 5\. Technical Indicators  
    dma\_10 \= df\["Close"\].rolling(10).mean().iloc\[-1\]  
    dma\_21 \= df\["Close"\].rolling(21).mean().iloc\[-1\]  
    dma\_bullish \= dma\_10 \> dma\_21

    \# Distance to upper breakout boundary  
    pct\_to\_boundary \= ((upper\_boundary \- cmp) / cmp) \* 100.0

    return {  
        "Peak High": round(float(peak\_high), 2),  
        "Peak Date": peak\_date.strftime("%Y-%m-%d"),  
        "CMP": round(float(cmp), 2),  
        "Drop %": round(float(current\_drop \* 100), 1),  
        "Base Mean": round(float(mean\_close), 2),  
        "Base Low": round(float(lower_boundary), 2),  
        "Base High": round(float(upper_boundary), 2),  
        "Base Range": f"₹{lower_boundary:.2f} – ₹{upper_boundary:.2f}",
        "Min Close": round(float(min_close), 2),
        "Max Close": round(float(max_close), 2),
        "In-Range %": round(float(in_range_ratio * 100), 1),  
        "To Breakout %": round(float(pct_to_boundary), 1),  
        "To Max C %": round(float(pct_to_max_c), 1),  
        "30D Avg Vol": int(avg_vol_30),  
        "DMA 10 > 21": "✅" if dma_bullish else "❌",  
        "Stage": "Buy Trigger 🟢" if cmp >= max_close else "Consolidating",  
    }

## **5. Data Ingestion & Batch Processing**

To eliminate API rate-limiting and handle Indian corporate actions without false signals:

> 1. **Corporate Action Adjustment:** Pass auto_adjust=True into yf.download(). Historical prices will be retroactively adjusted for splits, reverse splits, and bonus issues.  
> 2. **Chunked Downloads:** Batch ticker lists in chunks of 50 to 100 symbols rather than iterating single requests.  
> 3. **Symbol Standard:** Append .NS or .BO appropriately for NSE/BSE stocks.

Python  
def fetch_universe_batch(symbols: list[str], period: str = "5y") -> dict:  
    """Downloads multi-ticker historical adjusted data in batches."""  
    formatted = [  
        s if (s.endswith(".NS") or s.endswith(".BO")) else f"{s}.NS"  
        for s in symbols  
    ]

    raw_data = yf.download(  
        tickers=formatted,  
        period=period,  
        interval="1d",  
        auto_adjust=True,  # Mandatory for split/bonus integrity  
        group_by="ticker",  
        threads=True,  
    )  
    return raw_data

## **6. Screener Output Interface & Schema**

The UI panel will display qualifying candidates in a table with sortable columns:

| Column Header | Format | Description |
| :---- | :---- | :---- |
| **Symbol** | String | Clean ticker symbol (without exchange suffix) |
| **Peak (₹)** | Currency (₹0.00) | Highest adjusted price in the selected lookback |
| **Peak Date** | Date (YYYY-MM-DD) | Date on which the peak was recorded |
| **CMP (₹)** | Currency (₹0.00) | Latest market closing price |
| **Drop %** | Percentage (0.0%) | Percentage discount from peak to CMP |
| **Base Range** | String (₹Low – ₹High) | Corridor boundaries (0.80 × Mean to 1.20 × Mean) |
| **Min C** | Currency (₹0.00) | Lowest close price in the base window (30/60/90 days) |
| **Max C** | Currency (₹0.00) | Highest close price in the base window (30/60/90 days) |
| **In-Range %** | Percentage (0.0%) | Closes inside corridor over window (must be $\ge 95\%$) |
| **To Max C** | Percentage (+0.0%) / BUY 🟢 | Distance to Base Window Max Close: ((Max C - CMP) / CMP) * 100. Fired as BUY 🟢 when CMP $\ge$ Max C |
| **Avg Turn.** | Currency / Abbrev | 30-day average daily turnover (₹) |
| **DMA Cross** | Icon (✅ / ❌) | ✅ if 10 DMA > 21 DMA; ❌ otherwise |

