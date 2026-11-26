"""
5YearHigh Pro — Position Tracking (positions.py)
==================================================
Screen 2: Open positions — live MTM + trailing stop loss
Screen 3: Closed positions — booked P&L + Excel export

Stop loss (5-year-high based)
-----------------------------
    stop_loss = high_basis × (1 − SL_TRAIL_PCT)

where high_basis is the stock's 5-YEAR HIGH (the highest price over the last
5 years, from the cache) and rises if the stock makes a new high afterwards.
It never moves down. On each cache rebuild the basis is re-anchored UP to the
latest cached 5-year high (reanchor_from_cache), so a higher historical high
discovered after buy time is picked up. The basis is persisted in SQLite so
it survives restarts.
Zone colouring by distance from the stop loss:
    green   — more than SL_YELLOW_PCT above SL
    yellow  — between SL_RED_PCT and SL_YELLOW_PCT above SL
    red     — within SL_RED_PCT of SL, or SL hit
"""

from __future__ import annotations

import logging
from typing import Optional

from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, Signal
from PySide6.QtGui import QColor, QFont

from .db import (
    add_open_position, get_open_positions, update_position_high,
    close_position, get_closed_positions, get_cached, get_cached_batch,
    delete_closed_positions, delete_open_position,
    update_position_custom_sl, update_position_target, clear_custom_sl, update_position_extremes,
    update_strategy_note, update_position_strategy, get_clients,
)

logger = logging.getLogger("5yearhigh.positions")

SL_TRAIL_PCT  = 0.10   # stop loss trails 10% below the highest price
SL_YELLOW_PCT = 0.02   # closer than 2% to SL → yellow
SL_RED_PCT    = 0.01   # closer than 1% to SL → red


def _format_date(date_str) -> str:
    """Format YYYY-MM-DD string to DD/Mon/YY format (e.g. '2026-08-27' -> '27/Aug/26')."""
    if not date_str:
        return "—"
    try:
        from datetime import datetime
        s = str(date_str).strip().split()[0]
        dt = datetime.strptime(s, "%Y-%m-%d")
        return dt.strftime("%d/%b/%y")
    except Exception:
        return str(date_str)


def fetch_holding_period_extremes(symbol: str, exchange: str,
                                  open_date: str, close_date: str,
                                  buy_price: float, close_price: float,
                                  live_max: Optional[float] = None,
                                  live_min: Optional[float] = None) -> tuple[float, float]:
    """
    Compute or fetch the true highest and lowest prices hit during the holding period [open_date, close_date].
    Combines live recorded extremes, buy/close prices, and historical OHLC data if available.
    """
    candidates_max = [p for p in (buy_price, close_price, live_max) if p is not None and p > 0]
    candidates_min = [p for p in (buy_price, close_price, live_min) if p is not None and p > 0]

    h_max = max(candidates_max) if candidates_max else buy_price
    h_min = min(candidates_min) if candidates_min else buy_price

    if not open_date or not close_date:
        return (round(h_max, 2), round(h_min, 2))

    try:
        from datetime import datetime, timedelta
        d_start = datetime.strptime(str(open_date).strip().split()[0], "%Y-%m-%d")
        d_end = datetime.strptime(str(close_date).strip().split()[0], "%Y-%m-%d")

        end_query = (d_end + timedelta(days=1)).strftime("%Y-%m-%d")
        start_query = d_start.strftime("%Y-%m-%d")

        import yfinance as yf
        import pandas as pd
        ticker = symbol + (".NS" if exchange == "NSE" else ".BO")
        df = yf.download(
            ticker,
            start=start_query,
            end=end_query,
            progress=False,
            auto_adjust=True,
            threads=False,
        )
        if df is not None and not df.empty:
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            if "High" in df.columns:
                highs = df["High"].dropna()
                if not highs.empty:
                    hist_high = float(highs.max())
                    if hist_high > 0:
                        h_max = max(h_max, hist_high)
            if "Low" in df.columns:
                lows = df["Low"].dropna()
                if not lows.empty:
                    hist_low = float(lows.min())
                    if hist_low > 0:
                        h_min = min(h_min, hist_low)
    except Exception as e:
        logger.debug(f"Historical extreme lookup for {symbol} failed: {e}")

    return (round(h_max, 2), round(h_min, 2))



BUY_COST_RATES = {
    "0.10%": 0.001370,
    "0.20%": 0.002548,
    0.10: 0.001370,
    0.20: 0.002548,
}


def compute_position_metrics(pos: dict, cmp: float) -> dict:
    """
    Pure function: derive all live fields for one open position.
    pos needs: buy_price, qty, highest_price, stop_loss_pct (optional),
               custom_sl_price (optional), cost_tier (optional).
    """
    buy_price = pos["buy_price"]
    qty       = pos["qty"]
    highest   = max(pos["highest_price"], cmp) if cmp > 0 else pos["highest_price"]
    sl_pct    = pos.get("stop_loss_pct", 0.10)
    custom_sl = pos.get("custom_sl_price")  # None or a float

    strategy  = pos.get("sl_strategy", 0)
    custom_sl = pos.get("custom_sl_price")
    if strategy == 1 and custom_sl and custom_sl > 0:
        stop_loss = custom_sl                      # absolute
    elif strategy == 2:
        stop_loss = buy_price * (1 - sl_pct)       # fixed from buy, never trails
    else:
        stop_loss = highest * (1 - sl_pct)         # trailing 5Y high (default)

    cost_tier = pos.get("cost_tier", "0.10%")
    buy_rate  = BUY_COST_RATES.get(cost_tier, 0.001370)
    net_buy   = buy_price * (1.0 + buy_rate) if buy_price > 0 else 0.0

    value   = buy_price * qty
    mtm     = (cmp - buy_price) * qty if cmp > 0 else 0.0
    mtm_pct = ((cmp - buy_price) / buy_price) * 100 if (cmp > 0 and buy_price > 0) else 0.0

    if cmp <= 0 or stop_loss <= 0:
        dist_pct, to_sl_pct, zone, sl_hit = 0.0, 0.0, "muted", False
    else:
        dist_pct = ((cmp - stop_loss) / stop_loss) * 100
        to_sl_pct = ((cmp - stop_loss) / cmp) * 100
        sl_hit   = cmp <= stop_loss
        if sl_hit or to_sl_pct < 4.0:
            zone = "red"
        elif to_sl_pct < 5.0:
            zone = "yellow"
        else:
            zone = "green"

    target_price = pos.get("target_price")
    target_hit = False
    dist_to_target_pct = 0.0
    potential_profit = 0.0
    
    if target_price and target_price > 0:
        potential_profit = (target_price - buy_price) * qty
        if cmp > 0:
            dist_to_target_pct = ((target_price - cmp) / cmp) * 100
            target_hit = cmp >= target_price

    return {
        "highest":      highest,
        "stop_loss":    stop_loss,
        "cost_tier":    cost_tier,
        "net_buy":      net_buy,
        "value":        value,
        "mtm":          mtm,
        "mtm_pct":      mtm_pct,
        "dist_pct":     dist_pct,
        "to_sl_pct":    to_sl_pct,
        "zone":         zone,
        "sl_hit":       sl_hit,
        "has_custom_sl": strategy == 1 and custom_sl and custom_sl > 0,
        "target_price": target_price,
        "target_hit":   target_hit,
        "dist_to_target_pct": dist_to_target_pct,
        "potential_profit": potential_profit,
    }


# =============================================================================
# SCREEN 2 — OPEN POSITIONS MODEL
# =============================================================================

_STRATEGY_LABELS = {0: "Trailing 5Y", 1: "Fixed Price", 2: "Fixed % (Buy)"}

OPEN_COLUMNS = [
    "Symbol", "Strategy", "Date", "Qty", "Buy (₹)", "Value (₹)",
    "Net Buy (₹)", "CMP (₹)", "MTM (₹)", "MTM %", "S.L Type", "SL %", "Stop Loss (₹)",
    "To S.L", "S.L Status",
    "Close",
]
OPEN_CLOSE_COL = len(OPEN_COLUMNS) - 1   # last column = Close button
OPEN_DELETE_COL = -1


class OpenPositionsModel(QAbstractTableModel):
    """
    Open positions with live MTM and trailing stop loss.
    sl_alert(symbol, price, stop_loss) fires once per position when SL is hit.
    """

    sl_alert   = Signal(str, float, float)
    target_alert = Signal(str, float, float) # symbol, price, target_price
    # zone worsened: (symbol, zone, price, stop_loss, dist_pct)
    sl_warning = Signal(str, str, float, float, float)

    _ZONE_RANK = {"muted": 0, "green": 0, "yellow": 1, "red": 2}

    def __init__(self, colors: dict, parent=None):
        super().__init__(parent)
        self.C = colors
        self._rows: list[dict] = []
        self._sym_index: dict[str, list[int]] = {}   # symbol → row indexes
        self.reload()

    # ── data loading ─────────────────────────────────────────────────────
    def reload(self):
        self.beginResetModel()
        self._rows = []
        for pos in get_open_positions():
            pos["cmp"] = 0.0          # unknown until first tick/quote
            pos["_alerted"] = False
            pos["_target_alerted"] = False
            pos.update(compute_position_metrics(pos, 0.0))
            self._rows.append(pos)
        self._rebuild_sym_index()
        self.endResetModel()
        self.reanchor_from_cache()

    def reanchor_from_cache(self) -> int:
        """
        Ratchet each open position's stop-loss basis UP to the live cached
        5-year high. This picks up corrections — e.g. a fresh intraday high
        that printed after the position was opened, so the buy-time basis was
        captured too low. The basis NEVER moves down (we only bump when the
        cached high exceeds the stored basis), preserving the monotonic SL.
        Returns the number of positions whose basis was raised.
        """
        bumped = 0
        eligible = [pos for pos in self._rows if pos.get("sl_strategy", 0) == 0]
        cache_map = get_cached_batch([(pos["symbol"], pos["exchange"]) for pos in eligible])
        for i, pos in enumerate(self._rows):
            if pos.get("sl_strategy", 0) != 0:
                continue   # only the trailing strategy re-anchors
            cached = cache_map.get((pos["symbol"], pos["exchange"]))
            if not cached:
                continue
            high_5y = cached.get("high_5y", 0) or 0.0
            if high_5y > pos["highest_price"]:
                pos["highest_price"] = high_5y
                update_position_high(pos["id"], high_5y)   # persist
                pos.update(compute_position_metrics(pos, pos.get("cmp", 0.0)))
                self._emit_dynamic_data_changed(i)
                bumped += 1
        return bumped

    def _emit_dynamic_data_changed(self, row_idx: int):
        """
        Emit dataChanged only across non-user-editable column segments.
        This prevents active in-cell text editors (like Strategy or Buy Price)
        from being interrupted, reverted, or closed by background price ticks.
        """
        editable_names = {"Buy (₹)", "Strategy", "S.L Type"}
        editable_indices = {OPEN_COLUMNS.index(name) for name in editable_names if name in OPEN_COLUMNS}

        start = None
        for col_idx in range(len(OPEN_COLUMNS)):
            if col_idx not in editable_indices:
                if start is None:
                    start = col_idx
            else:
                if start is not None:
                    self.dataChanged.emit(self.index(row_idx, start), self.index(row_idx, col_idx - 1))
                    start = None
        if start is not None:
            self.dataChanged.emit(self.index(row_idx, start), self.index(row_idx, len(OPEN_COLUMNS) - 1))

    def _rebuild_sym_index(self):
        self._sym_index = {}
        for i, r in enumerate(self._rows):
            self._sym_index.setdefault(r["symbol"], []).append(i)

    # ── public API ───────────────────────────────────────────────────────
    def open_position(self, symbol: str, exchange: str,
                      buy_price: float, qty: int,
                      initial_high: float = 0.0,
                      stop_loss_pct: float = 0.10,
                      client_code: str = '',
                      target_price: float = None,
                      open_date: str = None,
                      cost_tier: str = "0.10%",
                      strategy: str = "") -> dict:
        """initial_high = the stock's 5-year high → stop-loss basis."""
        pos_id = add_open_position(symbol, exchange, buy_price, qty,
                                   open_date=open_date,
                                   initial_high=initial_high,
                                   stop_loss_pct=stop_loss_pct,
                                   client_code=client_code,
                                   target_price=target_price,
                                   cost_tier=cost_tier,
                                   strategy=strategy)
        pos = {
            "id": pos_id, "symbol": symbol, "exchange": exchange,
            "buy_price": buy_price, "qty": qty,
            "open_date": open_date or __import__("datetime").datetime.now().strftime("%Y-%m-%d"),
            "highest_price": max(buy_price, initial_high),
            "stop_loss_pct": stop_loss_pct,
            "client_code": client_code,
            "custom_sl_price": None,
            "target_price": target_price,
            "max_price_held": buy_price,
            "min_price_held": buy_price,
            "cost_tier": cost_tier,
            "strategy": strategy,
            "cmp": buy_price, "_alerted": False, "_target_alerted": False,
        }
        pos.update(compute_position_metrics(pos, buy_price))
        n = len(self._rows)
        self.beginInsertRows(QModelIndex(), n, n)
        self._rows.append(pos)
        self._sym_index.setdefault(symbol, []).append(n)
        self.endInsertRows()
        return pos

    def close_at(self, row_idx: int, close_price: float) -> Optional[dict]:
        if not (0 <= row_idx < len(self._rows)):
            return None
        pos = self._rows[row_idx]

        # Calculate/fetch the full holding period highest & lowest prices
        h_max, h_min = fetch_holding_period_extremes(
            pos["symbol"],
            pos.get("exchange", "NSE"),
            pos.get("open_date", ""),
            __import__("datetime").datetime.now().strftime("%Y-%m-%d"),
            pos["buy_price"],
            close_price,
            pos.get("max_price_held"),
            pos.get("min_price_held"),
        )

        closed = close_position(pos["id"], close_price, max_price_held=h_max, min_price_held=h_min)
        if closed is None:
            return None
        self.beginRemoveRows(QModelIndex(), row_idx, row_idx)
        del self._rows[row_idx]
        self._rebuild_sym_index()
        self.endRemoveRows()
        return closed

    def delete_at(self, row_idx: int) -> bool:
        """Completely delete an open position without moving it to closed."""
        if row_idx < 0 or row_idx >= len(self._rows):
            return False
            
        pos = self._rows[row_idx]
        try:
            delete_open_position(pos["id"])
            self.beginRemoveRows(QModelIndex(), row_idx, row_idx)
            del self._rows[row_idx]
            self.endRemoveRows()
            
            # Rebuild symbol index
            self._sym_index.clear()
            for i, r in enumerate(self._rows):
                self._sym_index.setdefault(r["symbol"], []).append(i)
                
            return True
        except Exception as e:
            logger.error(f"Failed to delete open position: {e}")
            return False

    def update_price(self, symbol: str, price: float):
        """Live tick → recompute MTM/SL for every lot of this symbol."""
        import math
        if (not math.isfinite(price)) or price <= 0:
            return
        indices = self._sym_index.get(symbol, [])
        for i in indices:
            # Guard against stale index after a position close
            if i >= len(self._rows):
                continue
            pos = self._rows[i]
            if pos["symbol"] != symbol:
                # Index is stale — rebuild and retry
                self._rebuild_sym_index()
                self.update_price(symbol, price)
                return
            pos["cmp"] = price
            new_high = price > pos["highest_price"]
            m = compute_position_metrics(pos, price)
            if new_high:
                pos["highest_price"] = m["highest"]
                # Debounce DB writes: only persist when high changes by ≥0.1%
                last_persisted = pos.get("_last_persisted_high", 0.0)
                if last_persisted <= 0 or (m["highest"] - last_persisted) / last_persisted >= 0.001:
                    update_position_high(pos["id"], m["highest"])
                    pos["_last_persisted_high"] = m["highest"]

            # ── Track max/min price held for MFE/Drawdown analytics ──
            cur_max = pos.get("max_price_held")
            cur_min = pos.get("min_price_held")
            extremes_changed = False
            if cur_max is None or price > cur_max:
                pos["max_price_held"] = price
                extremes_changed = True
            if cur_min is None or price < cur_min:
                pos["min_price_held"] = price
                extremes_changed = True
            if extremes_changed:
                last_p_max = pos.get("_last_persisted_max", 0.0)
                last_p_min = pos.get("_last_persisted_min", 0.0)
                # Debounce DB writes: persist when unpersisted or changed by >=0.1%
                should_save = (
                    last_p_max <= 0 or last_p_min <= 0
                    or (cur_max and abs(pos["max_price_held"] - last_p_max) / (last_p_max or 1.0) >= 0.001)
                    or (cur_min and abs(pos["min_price_held"] - last_p_min) / (last_p_min or 1.0) >= 0.001)
                )
                if should_save:
                    update_position_extremes(
                        pos["id"], pos["max_price_held"], pos["min_price_held"]
                    )
                    pos["_last_persisted_max"] = pos["max_price_held"]
                    pos["_last_persisted_min"] = pos["min_price_held"]

            prev_zone = pos.get("zone", "green")
            pos.update(m)

            # Toast on every worsening zone transition (green→yellow→red);
            # recovery resets the baseline so a re-approach warns again.
            if self._ZONE_RANK[m["zone"]] > self._ZONE_RANK.get(prev_zone, 0):
                self.sl_warning.emit(symbol, m["zone"], price,
                                     m["stop_loss"], m["dist_pct"])

            if m["sl_hit"] and not pos["_alerted"]:
                pos["_alerted"] = True
                self.sl_alert.emit(symbol, price, m["stop_loss"])
            elif not m["sl_hit"]:
                pos["_alerted"] = False    # re-arm if it recovers
                
            if m["target_hit"] and not pos.get("_target_alerted"):
                pos["_target_alerted"] = True
                self.target_alert.emit(symbol, price, m["target_price"])
            elif not m["target_hit"]:
                pos["_target_alerted"] = False

            self._emit_dynamic_data_changed(i)

    def symbols(self) -> set[str]:
        return set(self._sym_index.keys())

    def row_at(self, i: int) -> Optional[dict]:
        return self._rows[i] if 0 <= i < len(self._rows) else None

    def totals(self) -> dict:
        inv = sum(r["value"] for r in self._rows)
        mtm = sum(r["mtm"] for r in self._rows)
        return {"invested": inv, "mtm": mtm, "count": len(self._rows)}

    # ── Qt model interface ───────────────────────────────────────────────
    def rowCount(self, _=QModelIndex()):    return len(self._rows)
    def columnCount(self, _=QModelIndex()): return len(OPEN_COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return OPEN_COLUMNS[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r   = self._rows[index.row()]
        col = index.column()
        C   = self.C

        if role == Qt.EditRole:
            col_name = OPEN_COLUMNS[col]
            if col_name == "Buy (₹)":
                return f"{r['buy_price']:.2f}"
            if col_name == "Strategy":
                return r.get("strategy", "")
            return None

        if role == Qt.DisplayRole:
            if col == OPEN_CLOSE_COL: return "✕"
            
            cmp_txt = f"₹{r['cmp']:,.2f}" if r["cmp"] > 0 else "—"
            mtm_txt = f"{r['mtm']:+,.0f}" if r["cmp"] > 0 else "—"
            pct_txt = f"{r['mtm_pct']:+.2f}%" if r["cmp"] > 0 else "—"
            sl_txt  = (f"{r.get('dist_pct', 0.0):+.1f}%"
                       if r["cmp"] > 0 else "awaiting price")
            if r["cmp"] > 0 and r.get("sl_hit", False):
                sl_txt = f"SL HIT ({r.get('dist_pct', 0.0):+.1f}%)"

            # SL display: show custom SL with [C] marker
            sl_price_txt = f"₹{r['stop_loss']:,.2f}"
            if r.get("has_custom_sl"):
                sl_price_txt += " [C]"

            strategy = r.get("sl_strategy", 0)
            if strategy == 1:
                sl_pct_txt = "Custom"
            elif strategy == 2:
                sl_pct_txt = f"{r.get('stop_loss_pct', 0.10) * 100:.1f}% (Buy)"
            else:
                sl_pct_txt = f"{r.get('stop_loss_pct', 0.10) * 100:.1f}% (Trail)"

            to_sl_val = r.get("to_sl_pct", 0.0)
            to_sl_txt = f"{to_sl_val:+.1f}%" if r["cmp"] > 0 else "—"
            if r["cmp"] > 0:
                sl_status_txt = "Above SL" if r["cmp"] > r["stop_loss"] else "Crossed SL"
            else:
                sl_status_txt = "—"

            return [
                r["symbol"],
                r.get("strategy", "") or "",
                _format_date(r.get("open_date", "")),
                f"{r['qty']:,}",
                f"₹{r['buy_price']:,.2f}",
                f"₹{r['value']:,.0f}",
                f"₹{r.get('net_buy', r['buy_price']):,.4f}",
                cmp_txt,
                mtm_txt,
                pct_txt,
                _STRATEGY_LABELS.get(r.get("sl_strategy", 0), "Trailing 5Y"),
                sl_pct_txt,
                sl_price_txt,
                to_sl_txt,
                sl_status_txt,
                "✕",
            ][col]

        if role == Qt.BackgroundRole:
            k = OPEN_COLUMNS[col]
            if k == "To S.L" and r["cmp"] > 0:
                to_sl = r.get("to_sl_pct", 0.0)
                if to_sl >= 5.0:
                    return QColor("#DCFCE7")
                elif to_sl >= 4.0:
                    return QColor("#FEF3C7")
                else:
                    return QColor("#FEE2E2")
            if k == "S.L Status" and r["cmp"] > 0:
                if r["cmp"] > r["stop_loss"]:
                    return QColor("#DCFCE7")
                else:
                    return QColor("#FEE2E2")

            zone = r.get("zone", "muted")
            if zone == "red":    return QColor("#FEE2E2")
            if zone == "yellow": return QColor("#FEF3C7")
            return QColor("#F2EFE9" if index.row() % 2 == 0 else "#FAF8F5")

        if role == Qt.ForegroundRole:
            k = OPEN_COLUMNS[col]
            if k in ("MTM (₹)", "MTM %"):
                if r["cmp"] <= 0: return QColor("#64748B")
                return QColor("#15803D" if r["mtm"] >= 0 else "#DC2626")
            if k == "To S.L":
                if r["cmp"] <= 0: return QColor("#64748B")
                to_sl = r.get("to_sl_pct", 0.0)
                if to_sl >= 5.0:
                    return QColor("#15803D")
                elif to_sl >= 4.0:
                    return QColor("#B45309")
                else:
                    return QColor("#DC2626")
            if k == "S.L Status":
                if r["cmp"] <= 0: return QColor("#64748B")
                return QColor("#15803D" if r["cmp"] > r["stop_loss"] else "#DC2626")
            if k == "Close":
                return QColor("#DC2626")
            if k in ("Symbol", "CMP (₹)", "Net Buy (₹)", "Strategy", "Buy (₹)", "Value (₹)", "Qty"):
                return QColor("#1E293B")
            return QColor("#64748B")

        if role == Qt.TextAlignmentRole:
            return Qt.AlignCenter

        if role == Qt.FontRole:
            f = QFont("Segoe UI", 11)
            if OPEN_COLUMNS[col] == "Close":
                f.setPointSize(12)
                f.setBold(True)
                return f
            f.setWeight(QFont.DemiBold if OPEN_COLUMNS[col] in ("Symbol", "MTM (₹)", "MTM %", "Net Buy (₹)", "Buy (₹)", "CMP (₹)", "To S.L", "S.L Status") else QFont.Medium)
            return f

        if role == Qt.ToolTipRole:
            sl_pct = r.get("stop_loss_pct", 0.10)
            custom_sl = r.get("custom_sl_price")
            if custom_sl is not None and custom_sl > 0:
                sl_info = f"Custom SL: ₹{custom_sl:,.2f}"
            else:
                sl_info = (
                    f"SL: 5-year high ₹{r['highest']:,.2f} − {sl_pct*100:.1f}% "
                    f"= ₹{r['stop_loss']:,.2f}"
                )
            return (
                f"<div style='font-family: -apple-system, Segoe UI, sans-serif; font-size: 11pt; color: #1E293B; line-height: 1.4;'>"
                f"<b>{r['symbol']}</b> &nbsp;·&nbsp; opened {_format_date(r.get('open_date', ''))}<br/>"
                f"<span style='color: #64748B;'>Client:</span> {r.get('client_code') or 'None'}<br/>"
                f"<span style='color: #64748B;'>Buy:</span> ₹{r['buy_price']:,.2f} × {r['qty']:,}<br/>"
                f"<span style='color: #64748B;'>Cost Tier:</span> {r.get('cost_tier', '0.10%')} &nbsp;|&nbsp; <span style='color: #64748B;'>Net Buy:</span> ₹{r.get('net_buy', r['buy_price']):,.4f}<br/>"
                f"<span style='color: #DC2626; font-weight: bold;'>{sl_info}</span>"
                f"</div>"
            )

        if role == Qt.UserRole:
            return r

    def flags(self, index):
        base = super().flags(index)
        col_name = OPEN_COLUMNS[index.column()]
        if index.isValid() and col_name in ("Buy (₹)", "Strategy", "S.L Type"):
            return base | Qt.ItemIsEditable
        return base

    def setData(self, index, value, role=Qt.EditRole):
        if role != Qt.EditRole or not index.isValid():
            return False

        col_name = OPEN_COLUMNS[index.column()]
        pos = self._rows[index.row()]

        if col_name == "Buy (₹)":
            try:
                clean_val = str(value).replace("₹", "").replace(",", "").strip()
                price = float(clean_val)
                if price <= 0: return False
            except (TypeError, ValueError):
                return False
                
            pos["buy_price"] = price
            from .db import update_position_buy_price
            update_position_buy_price(pos["id"], price)

            pos.update(compute_position_metrics(pos, pos.get("cmp", 0.0)))

        elif col_name == "Strategy":
            strat = str(value).strip()
            pos["strategy"] = strat
            update_position_strategy(pos["id"], strat)

        else:
            return False

        tl = self.index(index.row(), 0)
        br = self.index(index.row(), len(OPEN_COLUMNS) - 1)
        self.dataChanged.emit(tl, br)
        return True

    # ── Custom SL management ─────────────────────────────────────────────
    def set_custom_sl_at(self, row_idx: int, price: float) -> bool:
        """Set a custom absolute SL for the position at the given row."""
        if not (0 <= row_idx < len(self._rows)):
            return False
        pos = self._rows[row_idx]
        pos["custom_sl_price"] = price
        update_position_custom_sl(pos["id"], price)
        pos.update(compute_position_metrics(pos, pos.get("cmp", 0.0)))
        tl = self.index(row_idx, 0)
        br = self.index(row_idx, len(OPEN_COLUMNS) - 1)
        self.dataChanged.emit(tl, br)
        return True

    def clear_custom_sl_at(self, row_idx: int) -> bool:
        """Clear custom SL and revert to trailing."""
        if not (0 <= row_idx < len(self._rows)):
            return False
        pos = self._rows[row_idx]
        pos["custom_sl_price"] = None
        clear_custom_sl(pos["id"])
        pos.update(compute_position_metrics(pos, pos.get("cmp", 0.0)))
        tl = self.index(row_idx, 0)
        br = self.index(row_idx, len(OPEN_COLUMNS) - 1)
        self.dataChanged.emit(tl, br)
        return True

    # ── Custom Target management ─────────────────────────────────────────
    def set_target_at(self, row_idx: int, target_price: Optional[float]) -> bool:
        """Set a profit target for the position."""
        if not (0 <= row_idx < len(self._rows)):
            return False
        pos = self._rows[row_idx]
        pos["target_price"] = target_price
        update_position_target(pos["id"], target_price)
        pos.update(compute_position_metrics(pos, pos.get("cmp", 0.0)))
        tl = self.index(row_idx, 0)
        br = self.index(row_idx, len(OPEN_COLUMNS) - 1)
        self.dataChanged.emit(tl, br)
        return True

    def set_sl_strategy_at(self, row_idx: int, strategy: int, value: float) -> bool:
        """Set the active stop loss strategy and its accompanying value."""
        if not (0 <= row_idx < len(self._rows)):
            return False
        pos = self._rows[row_idx]
        pos["sl_strategy"] = strategy
        
        from .db import update_position_sl_strategy, update_position_sl_pct, update_position_custom_sl
        update_position_sl_strategy(pos["id"], strategy)
        
        if strategy == 1:
            pos["custom_sl_price"] = value
            update_position_custom_sl(pos["id"], value)
        else:
            sl_pct = value / 100.0   # menu always passes a percentage (1–99)
            pos["stop_loss_pct"] = sl_pct
            update_position_sl_pct(pos["id"], sl_pct)
            
            # If switching to trail (0), clear custom SL so it doesn't linger
            if strategy == 0:
                pos["custom_sl_price"] = None
                from .db import clear_custom_sl
                clear_custom_sl(pos["id"])
                
        pos.update(compute_position_metrics(pos, pos.get("cmp", 0.0)))
        tl = self.index(row_idx, 0)
        br = self.index(row_idx, len(OPEN_COLUMNS) - 1)
        self.dataChanged.emit(tl, br)
        return True

    def set_cost_tier_at(self, row_idx: int, cost_tier: str) -> bool:
        """Set the cost tier ('0.10%' or '0.20%') for the position at the given row."""
        if not (0 <= row_idx < len(self._rows)):
            return False
        pos = self._rows[row_idx]
        pos["cost_tier"] = cost_tier
        from .db import update_position_cost_tier
        update_position_cost_tier(pos["id"], cost_tier)
        pos.update(compute_position_metrics(pos, pos.get("cmp", 0.0)))
        tl = self.index(row_idx, 0)
        br = self.index(row_idx, len(OPEN_COLUMNS) - 1)
        self.dataChanged.emit(tl, br)
        return True

    def set_all_cost_tier(self, cost_tier: str) -> bool:
        """Set the cost tier ('0.10%' or '0.20%') for all open positions and recalculate metrics."""
        from .db import update_all_positions_cost_tier
        update_all_positions_cost_tier(cost_tier)
        for pos in self._rows:
            pos["cost_tier"] = cost_tier
            pos.update(compute_position_metrics(pos, pos.get("cmp", 0.0)))
        if self._rows:
            tl = self.index(0, 0)
            br = self.index(len(self._rows) - 1, len(OPEN_COLUMNS) - 1)
            self.dataChanged.emit(tl, br)
        return True


# =============================================================================
# SCREEN 3 — CLOSED POSITIONS MODEL
# =============================================================================

SELL_COST_RATES = {
    "0.10%": 0.001203,
    "0.20%": 0.002401,
    0.10: 0.001203,
    0.20: 0.002401,
}

def compute_net_sell(close_price: float, cost_tier: str = "0.10%") -> float:
    """Net sell price after deducting brokerage/cost percentage."""
    rate = SELL_COST_RATES.get(cost_tier, 0.001203)
    return close_price * (1.0 - rate) if (close_price and close_price > 0) else 0.0

CLOSED_COLUMNS = [
    "Symbol", "Open Date", "Buy (₹)", "Qty",
    "Close Date", "Close (₹)", "Net Sell (₹)", "Booked P&L (₹)",
    "Days Held", "ROI %", "Highest (₹)", "Lowest (₹)",
    "Remarks",
]


def _holding_days(open_date: str, close_date: str) -> str:
    """Calculate holding period in days. Returns '—' on parse failure."""
    try:
        from datetime import datetime
        d1 = datetime.strptime(open_date, "%Y-%m-%d")
        d2 = datetime.strptime(close_date, "%Y-%m-%d")
        return str((d2 - d1).days)
    except Exception:
        return "—"


def _pct(numerator: float, denominator: float) -> str:
    """Safe percentage string. Returns '—' if denominator is zero or None."""
    if not denominator or denominator <= 0:
        return "—"
    return f"{(numerator / denominator) * 100:+.2f}%"


def _excursion_pct(extreme_price, buy_price) -> str:
    """MFE or Drawdown percentage relative to buy price."""
    if extreme_price is None or not buy_price or buy_price <= 0:
        return "N/A"
    return f"{((extreme_price - buy_price) / buy_price) * 100:+.2f}%"


class ClosedPositionsModel(QAbstractTableModel):
    def __init__(self, colors: dict, parent=None):
        super().__init__(parent)
        self.C = colors
        self._rows: list[dict] = []
        self.reload()

    def reload(self):
        self.beginResetModel()
        self._rows = get_closed_positions()
        self.endResetModel()

    def add_closed(self, closed: dict):
        self.beginInsertRows(QModelIndex(), 0, 0)
        self._rows.insert(0, closed)     # newest first
        self.endInsertRows()

    def all_rows(self) -> list[dict]:
        return list(self._rows)

    def delete_by_rows(self, row_indices: list[int]) -> int:
        """Delete the closed trades at the given model rows. Returns count removed."""
        ids = [
            self._rows[i]["id"]
            for i in row_indices
            if 0 <= i < len(self._rows)
        ]
        if not ids:
            return 0
        deleted = delete_closed_positions(ids)
        self.reload()     # re-fetch keeps newest-first ordering correct
        return deleted

    def totals(self) -> dict:
        pnl = sum(r["pnl"] for r in self._rows)
        return {"pnl": pnl, "count": len(self._rows)}

    def rowCount(self, _=QModelIndex()):    return len(self._rows)
    def columnCount(self, _=QModelIndex()): return len(CLOSED_COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return CLOSED_COLUMNS[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r   = self._rows[index.row()]
        col = index.column()
        C   = self.C

        if role == Qt.EditRole:
            col_name = CLOSED_COLUMNS[col]
            if col_name == "Close (₹)":
                return r["close_price"]
            if col_name == "Remarks":
                return r.get("strategy_note", "") or r.get("strategy", "") or ""
            return None

        if role == Qt.DisplayRole:
            max_p = r.get("max_price_held")
            min_p = r.get("min_price_held")
            max_txt = f"₹{max_p:,.2f}" if max_p is not None and max_p > 0 else "—"
            min_txt = f"₹{min_p:,.2f}" if min_p is not None and min_p > 0 else "—"
            cost_tier = r.get("cost_tier", "0.10%")
            net_sell = compute_net_sell(r.get("close_price", 0.0), cost_tier)
            remarks_val = r.get("strategy_note", "") or r.get("strategy", "") or ""
            return [
                r["symbol"],
                _format_date(r.get("open_date", "")),
                f"₹{r['buy_price']:,.2f}",
                f"{r['qty']:,}",
                _format_date(r.get("close_date", "")),
                f"₹{r['close_price']:,.2f}",
                f"₹{net_sell:,.4f}",
                f"{r['pnl']:+,.0f}",
                _holding_days(r["open_date"], r["close_date"]),
                _pct(r["close_price"] - r["buy_price"], r["buy_price"]),
                max_txt,
                min_txt,
                remarks_val,
            ][col]

        if role == Qt.ForegroundRole:
            col_name = CLOSED_COLUMNS[col]
            if col_name == "Booked P&L (₹)":
                return QColor("#15803D" if r["pnl"] >= 0 else "#DC2626")
            if col_name == "ROI %":
                roi = r["close_price"] - r["buy_price"]
                return QColor("#15803D" if roi >= 0 else "#DC2626")
            if col_name in ("Symbol", "Remarks", "Net Sell (₹)", "Close (₹)", "Buy (₹)", "Qty", "Hold Days"):
                return QColor("#1E293B")
            return QColor("#64748B")

        if role == Qt.BackgroundRole:
            return QColor("#F2EFE9" if index.row() % 2 == 0 else "#FAF8F5")

        if role == Qt.TextAlignmentRole:
            return Qt.AlignCenter

        if role == Qt.FontRole:
            f = QFont("Segoe UI", 11)
            f.setWeight(QFont.DemiBold if CLOSED_COLUMNS[col] in ("Symbol", "Booked P&L (₹)", "ROI %", "Net Sell (₹)", "Close (₹)", "Buy (₹)") else QFont.Medium)
            return f

        if role == Qt.ToolTipRole:
            col_name = CLOSED_COLUMNS[col]
            if col_name == "Remarks":
                rem = r.get("strategy_note", "") or r.get("strategy", "") or ""
                return f"Remarks: {rem}" if rem else "Double-click to add remarks"

        if role == Qt.UserRole:
            return r

    def flags(self, index):
        base = super().flags(index)
        col_name = CLOSED_COLUMNS[index.column()]
        if index.isValid() and col_name in ("Close (₹)", "Remarks"):
            return base | Qt.ItemIsEditable
        return base

    def setData(self, index, value, role=Qt.EditRole):
        if role != Qt.EditRole or not index.isValid():
            return False

        col_name = CLOSED_COLUMNS[index.column()]
        pos = self._rows[index.row()]

        if col_name == "Close (₹)":
            try:
                clean_val = str(value).replace("₹", "").replace(",", "").strip()
                price = float(clean_val)
            except (TypeError, ValueError):
                return False
            if price <= 0:
                return False
            pos["close_price"] = price
            pos["pnl"] = (price - pos["buy_price"]) * pos["qty"]
            from .db import update_closed_position_price
            update_closed_position_price(pos["id"], price, pos["pnl"])

        elif col_name == "Remarks":
            note = str(value).strip()
            pos["strategy_note"] = note
            from .db import update_strategy_note
            update_strategy_note(pos["id"], note)

        else:
            return False

        tl = self.index(index.row(), 0)
        br = self.index(index.row(), len(CLOSED_COLUMNS) - 1)
        self.dataChanged.emit(tl, br)
        return True


# =============================================================================
# EXCEL EXPORT
# =============================================================================

def export_closed_to_xlsx(path: str, rows: list[dict]) -> str:
    """
    Export closed positions to .xlsx. Falls back to .csv if openpyxl
    is unavailable. Returns the path actually written.
    """
    headers = [
        "Stock Code", "Client", "Open Date", "Buy Price (₹)", "Qty",
        "Close Date", "Close Price (₹)", "Net Sell (₹)", "Booked P&L (₹)",
        "Days Held", "ROI %", "Highest Price (₹)", "Lowest Price (₹)",
        "Max Drawdown %", "MFE %", "Cost Tier", "Remarks"
    ]

    def _safe_roi(r):
        if r.get("buy_price") and r["buy_price"] > 0:
            return round(((r["close_price"] - r["buy_price"]) / r["buy_price"]) * 100, 2)
        return 0.0

    def _safe_excursion(extreme, buy):
        if extreme is None or not buy or buy <= 0:
            return ""
        return round(((extreme - buy) / buy) * 100, 2)

    records = [
        [
            r["symbol"],
            r.get("client_code", ""),
            _format_date(r.get("open_date", "")),
            r["buy_price"],
            r["qty"],
            _format_date(r.get("close_date", "")),
            r["close_price"],
            round(compute_net_sell(r.get("close_price", 0.0), r.get("cost_tier", "0.10%")), 4),
            round(r["pnl"], 2),
            _holding_days(r["open_date"], r["close_date"]),
            _safe_roi(r),
            r.get("max_price_held", ""),
            r.get("min_price_held", ""),
            _safe_excursion(r.get("min_price_held"), r["buy_price"]),
            _safe_excursion(r.get("max_price_held"), r["buy_price"]),
            r.get("cost_tier", "0.10%"),
            r.get("strategy_note", "") or r.get("strategy", ""),
        ]
        for r in rows
    ]

    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter

        wb = Workbook()
        ws = wb.active
        ws.title = "Closed Positions"

        head_font = Font(bold=True, color="FFFFFF")
        head_fill = PatternFill("solid", fgColor="2F3640")
        for c, h in enumerate(headers, start=1):
            cell = ws.cell(row=1, column=c, value=h)
            cell.font = head_font
            cell.fill = head_fill

        green = Font(color="1E7B33")
        red   = Font(color="C0392B")

        buy_col = headers.index("Buy Price (₹)") + 1
        close_col = headers.index("Close Price (₹)") + 1
        net_sell_col = headers.index("Net Sell (₹)") + 1
        pnl_col = headers.index("Booked P&L (₹)") + 1
        pnl_idx = headers.index("Booked P&L (₹)")

        for ri, rec in enumerate(records, start=2):
            for ci, val in enumerate(rec, start=1):
                cell = ws.cell(row=ri, column=ci, value=val)
                if ci in (buy_col, close_col, net_sell_col, pnl_col):
                    if isinstance(val, (int, float)):
                        cell.number_format = "#,##0.00"
                if ci == pnl_col:  # P&L column
                    cell.font = green if (val or 0) >= 0 else red

        # Totals row
        tr = len(records) + 2
        ws.cell(row=tr, column=pnl_col - 1, value="TOTAL").font = Font(bold=True)
        total_cell = ws.cell(row=tr, column=pnl_col,
                             value=round(sum((r[pnl_idx] or 0) for r in records), 2))
        total_cell.font = Font(bold=True)
        total_cell.number_format = "#,##0.00"

        for c in range(1, len(headers) + 1):
            ws.column_dimensions[get_column_letter(c)].width = 16

        wb.save(path)
        return path

    except ImportError:
        import csv
        csv_path = path.rsplit(".", 1)[0] + ".csv"
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(headers)
            w.writerows(records)
        logger.warning("openpyxl not installed — exported CSV instead")
        return csv_path
