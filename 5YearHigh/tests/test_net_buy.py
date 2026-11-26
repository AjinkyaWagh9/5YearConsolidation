import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root -> finance_suite

from finance_suite.five_year_high.db import (
    init_db, add_open_position, update_position_cost_tier, update_all_positions_cost_tier,
    get_open_positions, close_position, get_closed_positions, update_position_strategy
)
from finance_suite.five_year_high.positions import (
    compute_position_metrics, compute_net_sell,
    OPEN_COLUMNS, CLOSED_COLUMNS, BUY_COST_RATES, SELL_COST_RATES,
    export_closed_to_xlsx, OpenPositionsModel
)


def test_net_buy_calculation_0_10_percent():
    # Buy price 100 -> Net buy price at 0.10% tier (0.1370% multiplier) = 100.1370
    pos = {
        "buy_price": 100.0,
        "qty": 50,
        "highest_price": 100.0,
        "cost_tier": "0.10%",
    }
    metrics = compute_position_metrics(pos, cmp=105.0)
    assert "net_buy" in metrics
    assert round(metrics["net_buy"], 4) == 100.1370
    # Original value and MTM unchanged
    assert metrics["value"] == 5000.0
    assert metrics["mtm"] == 250.0


def test_net_buy_calculation_0_20_percent():
    # Buy price 100 -> Net buy price at 0.20% tier (0.2548% multiplier) = 100.2548
    pos = {
        "buy_price": 100.0,
        "qty": 50,
        "highest_price": 100.0,
        "cost_tier": "0.20%",
    }
    metrics = compute_position_metrics(pos, cmp=105.0)
    assert "net_buy" in metrics
    assert round(metrics["net_buy"], 4) == 100.2548


def test_net_sell_calculation_0_10_percent():
    # Close price 100 -> Net sell price at 0.10% tier (0.1203% deduction) = 100 - 0.1203 = 99.8797
    net_sell = compute_net_sell(100.0, "0.10%")
    assert round(net_sell, 4) == 99.8797


def test_net_sell_calculation_0_20_percent():
    # Close price 100 -> Net sell price at 0.20% tier (0.2401% deduction) = 100 - 0.2401 = 99.7599
    net_sell = compute_net_sell(100.0, "0.20%")
    assert round(net_sell, 4) == 99.7599


def test_columns_structure():
    expected_open_columns = [
        "Symbol", "Strategy", "Date", "Qty", "Buy (₹)", "Value (₹)",
        "Net Buy (₹)", "CMP (₹)", "MTM (₹)", "MTM %", "S.L Type", "SL %", "Stop Loss (₹)",
        "To S.L", "S.L Status",
        "Close",
    ]
    assert OPEN_COLUMNS == expected_open_columns
    assert "To SL" not in OPEN_COLUMNS
    assert "5Y High" not in OPEN_COLUMNS
    assert "Cost" not in OPEN_COLUMNS
    assert "Strategy" in OPEN_COLUMNS
    assert "Net Buy (₹)" in OPEN_COLUMNS
    assert OPEN_COLUMNS.index("Symbol") + 1 == OPEN_COLUMNS.index("Strategy")
    assert OPEN_COLUMNS.index("Net Buy (₹)") + 1 == OPEN_COLUMNS.index("CMP (₹)")
    assert "Client" not in CLOSED_COLUMNS
    assert "Max Drawdown %" not in CLOSED_COLUMNS
    assert "MFE %" not in CLOSED_COLUMNS
    assert "Strategy Note" not in CLOSED_COLUMNS
    assert "Remarks" in CLOSED_COLUMNS
    assert CLOSED_COLUMNS[-1] == "Remarks"
    assert CLOSED_COLUMNS.index("Lowest (₹)") < CLOSED_COLUMNS.index("Remarks")
    assert "Net Sell (₹)" in CLOSED_COLUMNS
    assert CLOSED_COLUMNS.index("Close (₹)") < CLOSED_COLUMNS.index("Net Sell (₹)")


def test_db_cost_tier_persistence_and_closed_inheritance():
    init_db()
    pos_id = add_open_position(
        symbol="TEST_RELIANCE",
        exchange="NSE",
        buy_price=2000.0,
        qty=10,
        cost_tier="0.20%"
    )
    positions = get_open_positions()
    row = next((p for p in positions if p["id"] == pos_id), None)
    assert row is not None
    assert row.get("cost_tier") == "0.20%"

    # Close the position -> verify closed position inherits cost_tier "0.20%"
    closed = close_position(pos_id, close_price=2200.0)
    assert closed is not None
    assert closed.get("cost_tier") == "0.20%"

    closed_all = get_closed_positions()
    closed_row = next((c for c in closed_all if c["id"] == closed["id"]), None)
    assert closed_row is not None
    assert closed_row.get("cost_tier") == "0.20%"


def test_batch_cost_tier_update_and_closed_inheritance():
    init_db()
    pos1 = add_open_position("TEST_BATCH1", "NSE", 1000.0, 5, cost_tier="0.10%")
    pos2 = add_open_position("TEST_BATCH2", "NSE", 500.0, 10, cost_tier="0.10%")

    from PySide6.QtCore import QCoreApplication
    app = QCoreApplication.instance() or QCoreApplication([])
    model = OpenPositionsModel({"text": "#fff", "green": "#0f0", "red": "#f00", "muted": "#888"})
    
    # Verify initial cost tier
    r1 = next((p for p in model._rows if p["id"] == pos1), None)
    assert r1["cost_tier"] == "0.10%"
    assert round(r1["net_buy"], 4) == round(1000.0 * (1.0 + 0.001370), 4)

    # Change all positions to 0.20%
    model.set_all_cost_tier("0.20%")
    r1_updated = next((p for p in model._rows if p["id"] == pos1), None)
    assert r1_updated["cost_tier"] == "0.20%"
    assert round(r1_updated["net_buy"], 4) == round(1000.0 * (1.0 + 0.002548), 4)

    # Close position -> verify closed position picks up the active cost tier (0.20%)
    closed = model.close_at(next(i for i, r in enumerate(model._rows) if r["id"] == pos1), 1100.0)
    assert closed is not None
    assert closed.get("cost_tier") == "0.20%"
    net_sell = compute_net_sell(1100.0, closed["cost_tier"])
    assert round(net_sell, 4) == round(1100.0 * (1.0 - 0.002401), 4)


def test_open_position_strategy_persistence_and_closed_inheritance():
    init_db()
    pos_id = add_open_position(
        symbol="TEST_STRAT",
        exchange="NSE",
        buy_price=1500.0,
        qty=5,
        strategy="Breakout 5Y"
    )
    positions = get_open_positions()
    row = next((p for p in positions if p["id"] == pos_id), None)
    assert row is not None
    assert row.get("strategy") == "Breakout 5Y"

    # Update strategy note
    update_position_strategy(pos_id, "Breakout 5Y + EMA20")
    positions = get_open_positions()
    row = next((p for p in positions if p["id"] == pos_id), None)
    assert row is not None
    assert row.get("strategy") == "Breakout 5Y + EMA20"

    # Close position and verify strategy note is preserved
    closed = close_position(pos_id, close_price=1600.0)
    assert closed is not None
    assert closed.get("strategy_note") == "Breakout 5Y + EMA20"


def test_export_closed_to_xlsx(tmp_path):
    rows = [
        {
            "symbol": "RELIANCE",
            "client_code": "CLI01",
            "open_date": "2026-08-01",
            "buy_price": 2500.0,
            "qty": 10,
            "close_date": "2026-08-15",
            "close_price": 2700.0,
            "pnl": 2000.0,
            "max_price_held": 2750.0,
            "min_price_held": 2480.0,
            "cost_tier": "0.10%",
            "strategy_note": "5Y High Breakout"
        }
    ]
    out_file = str(tmp_path / "closed_export.xlsx")
    written = export_closed_to_xlsx(out_file, rows)
    assert Path(written).exists()


def test_model_quote_update_skips_editable_strategy_column():
    from PySide6.QtCore import QCoreApplication
    app = QCoreApplication.instance() or QCoreApplication([])
    init_db()
    pos_id = add_open_position("TEST_LIVE", "NSE", 100.0, 10, strategy="MyStrategy")
    model = OpenPositionsModel({"text": "#fff", "green": "#0f0", "red": "#f00", "muted": "#888"})
    
    emitted_ranges = []
    def on_changed(tl, br):
        emitted_ranges.append((tl.column(), br.column()))
    model.dataChanged.connect(on_changed)

    # Trigger live quote update
    model.update_price("TEST_LIVE", 105.0)

    strat_col = OPEN_COLUMNS.index("Strategy")
    buy_col = OPEN_COLUMNS.index("Buy (₹)")
    sl_type_col = OPEN_COLUMNS.index("S.L Type")

    for start_col, end_col in emitted_ranges:
        # None of the emitted ranges should cover any editable column
        assert not (start_col <= strat_col <= end_col), f"Strategy column {strat_col} was included in {start_col}-{end_col}"
        assert not (start_col <= buy_col <= end_col), f"Buy column {buy_col} was included in {start_col}-{end_col}"
        assert not (start_col <= sl_type_col <= end_col), f"S.L Type column {sl_type_col} was included in {start_col}-{end_col}"


def test_open_positions_sorting():
    from PySide6.QtCore import QCoreApplication, Qt
    from finance_suite.five_year_high.main import SLFilterProxyModel
    from finance_suite.five_year_high.positions import ClosedPositionsModel
    app = QCoreApplication.instance() or QCoreApplication([])
    init_db()

    model = OpenPositionsModel({"text": "#fff", "green": "#0f0", "red": "#f00", "muted": "#888"})
    model._rows = [
        {"id": 1, "symbol": "ZOMATO", "open_date": "2026-08-01", "cmp": 200.0, "qty": 10, "buy_price": 180.0, "value": 2000.0, "mtm": 200.0, "mtm_pct": 11.11, "strategy": "Beta", "sl_strategy": 0, "stop_loss_pct": 0.10, "stop_loss": 180.0},
        {"id": 2, "symbol": "AAPL", "open_date": "2026-08-10", "cmp": 150.0, "qty": 5, "buy_price": 160.0, "value": 750.0, "mtm": -50.0, "mtm_pct": -6.25, "strategy": "Alpha", "sl_strategy": 1, "stop_loss_pct": 0.05, "stop_loss": 140.0},
    ]

    proxy = SLFilterProxyModel()
    proxy.setSourceModel(model)

    # Sort Alphabetical (Symbol) Ascending -> AAPL then ZOMATO
    proxy.sort(OPEN_COLUMNS.index("Symbol"), Qt.AscendingOrder)
    assert proxy.data(proxy.index(0, OPEN_COLUMNS.index("Symbol")), Qt.DisplayRole) == "AAPL"
    assert proxy.data(proxy.index(1, OPEN_COLUMNS.index("Symbol")), Qt.DisplayRole) == "ZOMATO"

    # Sort Date Ascending -> 2026-08-01 then 2026-08-10
    proxy.sort(OPEN_COLUMNS.index("Date"), Qt.AscendingOrder)
    assert proxy.data(proxy.index(0, OPEN_COLUMNS.index("Symbol")), Qt.DisplayRole) == "ZOMATO"
    assert proxy.data(proxy.index(1, OPEN_COLUMNS.index("Symbol")), Qt.DisplayRole) == "AAPL"

    # Sort MTM Descending -> +200 (ZOMATO) then -50 (AAPL)
    proxy.sort(OPEN_COLUMNS.index("MTM (₹)"), Qt.DescendingOrder)
    assert proxy.data(proxy.index(0, OPEN_COLUMNS.index("Symbol")), Qt.DisplayRole) == "ZOMATO"
    assert proxy.data(proxy.index(1, OPEN_COLUMNS.index("Symbol")), Qt.DisplayRole) == "AAPL"

    # Sort Strategy Alphabetical Ascending -> "Alpha" (AAPL) then "Beta" (ZOMATO)
    proxy.sort(OPEN_COLUMNS.index("Strategy"), Qt.AscendingOrder)
    assert proxy.data(proxy.index(0, OPEN_COLUMNS.index("Symbol")), Qt.DisplayRole) == "AAPL"
    assert proxy.data(proxy.index(1, OPEN_COLUMNS.index("Symbol")), Qt.DisplayRole) == "ZOMATO"


def test_closed_positions_sorting():
    from PySide6.QtCore import QCoreApplication, Qt
    from finance_suite.five_year_high.main import ClosedPositionsProxyModel
    from finance_suite.five_year_high.positions import ClosedPositionsModel
    app = QCoreApplication.instance() or QCoreApplication([])
    init_db()

    model = ClosedPositionsModel({"text": "#fff", "green": "#0f0", "red": "#f00", "muted": "#888"})
    model._rows = [
        {"id": 1, "symbol": "TCS", "open_date": "2026-07-01", "buy_price": 3000.0, "qty": 10, "close_date": "2026-08-20", "close_price": 3500.0, "pnl": 5000.0, "max_price_held": 3600.0, "min_price_held": 2900.0, "cost_tier": "0.10%"},
        {"id": 2, "symbol": "INFY", "open_date": "2026-07-15", "buy_price": 1500.0, "qty": 20, "close_date": "2026-08-10", "close_price": 1400.0, "pnl": -2000.0, "max_price_held": 1550.0, "min_price_held": 1380.0, "cost_tier": "0.10%"},
    ]

    proxy = ClosedPositionsProxyModel()
    proxy.setSourceModel(model)

    # Sort Alphabetical (Symbol) Ascending -> INFY then TCS
    proxy.sort(CLOSED_COLUMNS.index("Symbol"), Qt.AscendingOrder)
    assert proxy.data(proxy.index(0, CLOSED_COLUMNS.index("Symbol")), Qt.DisplayRole) == "INFY"
    assert proxy.data(proxy.index(1, CLOSED_COLUMNS.index("Symbol")), Qt.DisplayRole) == "TCS"

    # Sort Close Date Ascending -> 2026-08-10 (INFY) then 2026-08-20 (TCS)
    proxy.sort(CLOSED_COLUMNS.index("Close Date"), Qt.AscendingOrder)
    assert proxy.data(proxy.index(0, CLOSED_COLUMNS.index("Symbol")), Qt.DisplayRole) == "INFY"
    assert proxy.data(proxy.index(1, CLOSED_COLUMNS.index("Symbol")), Qt.DisplayRole) == "TCS"

    # Sort Booked P&L Descending -> +5000 (TCS) then -2000 (INFY)
    proxy.sort(CLOSED_COLUMNS.index("Booked P&L (₹)"), Qt.DescendingOrder)
    assert proxy.data(proxy.index(0, CLOSED_COLUMNS.index("Symbol")), Qt.DisplayRole) == "TCS"
    assert proxy.data(proxy.index(1, CLOSED_COLUMNS.index("Symbol")), Qt.DisplayRole) == "INFY"


def test_closed_positions_remarks_editable_and_persistence():
    from PySide6.QtCore import QCoreApplication, Qt
    from finance_suite.five_year_high.positions import ClosedPositionsModel, OPEN_COLUMNS, CLOSED_COLUMNS
    from finance_suite.five_year_high.db import init_db, add_open_position, close_position, get_closed_positions

    app = QCoreApplication.instance() or QCoreApplication([])
    init_db()

    pos_id = add_open_position("TEST_REMARK", "NSE", 500.0, 10, strategy="InitialStrat")
    closed = close_position(pos_id, 550.0)
    assert closed is not None
    assert closed.get("strategy_note") == "InitialStrat"

    model = ClosedPositionsModel({"text": "#fff", "green": "#0f0", "red": "#f00", "muted": "#888"})
    # Find our row
    row_idx = next(i for i, r in enumerate(model._rows) if r["id"] == closed["id"])
    rem_col = CLOSED_COLUMNS.index("Remarks")
    idx = model.index(row_idx, rem_col)

    # 1. Verify flag is editable
    assert model.flags(idx) & Qt.ItemIsEditable

    # 2. Verify display role and edit role
    assert model.data(idx, Qt.DisplayRole) == "InitialStrat"
    assert model.data(idx, Qt.EditRole) == "InitialStrat"

    # 3. Edit with new text remark
    res = model.setData(idx, "Target 1 Hit - Booked Half", Qt.EditRole)
    assert res is True
    assert model.data(idx, Qt.DisplayRole) == "Target 1 Hit - Booked Half"
    assert model._rows[row_idx]["strategy_note"] == "Target 1 Hit - Booked Half"

    # Verify persisted in database
    db_rows = get_closed_positions()
    db_match = next(r for r in db_rows if r["id"] == closed["id"])
    assert db_match["strategy_note"] == "Target 1 Hit - Booked Half"

    # 4. Edit with numerical remark (e.g. 12345 or 45.50)
    res_num = model.setData(idx, "12345", Qt.EditRole)
    assert res_num is True
    assert model.data(idx, Qt.DisplayRole) == "12345"
    assert model._rows[row_idx]["strategy_note"] == "12345"

    db_rows2 = get_closed_positions()
    db_match2 = next(r for r in db_rows2 if r["id"] == closed["id"])
    assert db_match2["strategy_note"] == "12345"


def test_closed_positions_remarks_sorting():
    from PySide6.QtCore import QCoreApplication, Qt
    from finance_suite.five_year_high.main import ClosedPositionsProxyModel
    from finance_suite.five_year_high.positions import ClosedPositionsModel, CLOSED_COLUMNS

    app = QCoreApplication.instance() or QCoreApplication([])
    model = ClosedPositionsModel({"text": "#fff", "green": "#0f0", "red": "#f00", "muted": "#888"})

    # Test alphabetical remarks
    model._rows = [
        {"id": 1, "symbol": "AAA", "strategy_note": "Zeta Setup", "open_date": "2026-08-01", "close_date": "2026-08-02", "buy_price": 100, "close_price": 110, "qty": 1, "pnl": 10},
        {"id": 2, "symbol": "BBB", "strategy_note": "Alpha Breakout", "open_date": "2026-08-01", "close_date": "2026-08-02", "buy_price": 100, "close_price": 110, "qty": 1, "pnl": 10},
    ]
    proxy = ClosedPositionsProxyModel()
    proxy.setSourceModel(model)

    rem_col = CLOSED_COLUMNS.index("Remarks")
    proxy.sort(rem_col, Qt.AscendingOrder)
    assert proxy.data(proxy.index(0, rem_col), Qt.DisplayRole) == "Alpha Breakout"
    assert proxy.data(proxy.index(1, rem_col), Qt.DisplayRole) == "Zeta Setup"

    # Test numerical remarks (e.g. "2" should sort before "10")
    model._rows = [
        {"id": 3, "symbol": "CCC", "strategy_note": "10", "open_date": "2026-08-01", "close_date": "2026-08-02", "buy_price": 100, "close_price": 110, "qty": 1, "pnl": 10},
        {"id": 4, "symbol": "DDD", "strategy_note": "2", "open_date": "2026-08-01", "close_date": "2026-08-02", "buy_price": 100, "close_price": 110, "qty": 1, "pnl": 10},
    ]
    proxy.sort(rem_col, Qt.AscendingOrder)
    assert proxy.data(proxy.index(0, rem_col), Qt.DisplayRole) == "2"
    assert proxy.data(proxy.index(1, rem_col), Qt.DisplayRole) == "10"

