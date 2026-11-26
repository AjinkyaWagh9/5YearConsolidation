import sys
from pathlib import Path
from datetime import datetime
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root -> finance_suite

from PySide6.QtCore import QCoreApplication, Qt
from finance_suite.five_year_high.db import (
    init_db, add_strategy_note, get_strategy_notes,
    update_strategy_note_field, delete_strategy_notes
)
from finance_suite.five_year_high.notes import (
    StrategyNotesModel, StrategyNotesProxyModel, NOTE_COLUMNS,
    _format_date, export_strategy_notes_to_excel
)


@pytest.fixture(autouse=True)
def setup_test_db():
    init_db()


def test_note_columns_strictly_three():
    assert NOTE_COLUMNS == ["Date", "Strategy Type", "Comments"]
    assert len(NOTE_COLUMNS) == 3


def test_add_strategy_note_auto_fetches_date():
    today_str = datetime.now().strftime("%Y-%m-%d")
    
    # 1. Add note without entry_date -> should auto-fetch today's date
    note_id = add_strategy_note("5Y High Breakout", "RSI divergence confirmed")
    assert note_id > 0

    notes = get_strategy_notes()
    match = next((n for n in notes if n["id"] == note_id), None)
    assert match is not None
    assert match["entry_date"] == today_str
    assert match["strategy_type"] == "5Y High Breakout"
    assert match["comments"] == "RSI divergence confirmed"

    # 2. Add note with explicit entry_date (backdated)
    past_date = "2026-05-15"
    note_id_past = add_strategy_note("Trailing SL", "Exit trigger hit", entry_date=past_date)
    notes2 = get_strategy_notes()
    match_past = next((n for n in notes2 if n["id"] == note_id_past), None)
    assert match_past is not None
    assert match_past["entry_date"] == past_date
    assert match_past["strategy_type"] == "Trailing SL"
    assert match_past["comments"] == "Exit trigger hit"


def test_update_and_delete_strategy_note():
    note_id = add_strategy_note("Swing Trade", "Initial rationale")

    # Update strategy_type
    update_strategy_note_field(note_id, "strategy_type", "Momentum Breakout")
    # Update comments
    update_strategy_note_field(note_id, "comments", "Updated risk/reward 3:1")
    # Update entry_date
    update_strategy_note_field(note_id, "entry_date", "2026-09-01")

    notes = get_strategy_notes()
    match = next((n for n in notes if n["id"] == note_id), None)
    assert match is not None
    assert match["strategy_type"] == "Momentum Breakout"
    assert match["comments"] == "Updated risk/reward 3:1"
    assert match["entry_date"] == "2026-09-01"

    # Delete note
    delete_strategy_notes([note_id])
    notes_after = get_strategy_notes()
    assert not any(n["id"] == note_id for n in notes_after)


def test_strategy_notes_model():
    app = QCoreApplication.instance() or QCoreApplication([])
    colors = {"text": "#0F172A", "bg": "#FAF8F5", "card": "#FFFFFF", "surface": "#E2E8F0"}

    # Add a known note
    test_id = add_strategy_note("EMA Crossover", "20 EMA crossed 50 EMA", entry_date="2026-09-28")

    model = StrategyNotesModel(colors)
    assert model.columnCount() == 3
    assert model.headerData(0, Qt.Horizontal) == "Date"
    assert model.headerData(1, Qt.Horizontal) == "Strategy Type"
    assert model.headerData(2, Qt.Horizontal) == "Comments"

    # Find the row
    row_idx = next(i for i, r in enumerate(model._rows) if r["id"] == test_id)
    idx_date = model.index(row_idx, 0)
    idx_strat = model.index(row_idx, 1)
    idx_comm = model.index(row_idx, 2)

    # Flags: all must be editable
    assert model.flags(idx_date) & Qt.ItemIsEditable
    assert model.flags(idx_strat) & Qt.ItemIsEditable
    assert model.flags(idx_comm) & Qt.ItemIsEditable

    # DisplayRole vs EditRole
    assert model.data(idx_date, Qt.DisplayRole) == _format_date("2026-09-28")
    assert model.data(idx_date, Qt.EditRole) == "2026-09-28"
    assert model.data(idx_strat, Qt.DisplayRole) == "EMA Crossover"
    assert model.data(idx_strat, Qt.EditRole) == "EMA Crossover"
    assert model.data(idx_comm, Qt.DisplayRole) == "20 EMA crossed 50 EMA"
    assert model.data(idx_comm, Qt.EditRole) == "20 EMA crossed 50 EMA"

    # In-place editing via setData
    assert model.setData(idx_strat, "SuperTrend Cross", Qt.EditRole) is True
    assert model.data(idx_strat, Qt.DisplayRole) == "SuperTrend Cross"

    assert model.setData(idx_comm, "Added target 10% above", Qt.EditRole) is True
    assert model.data(idx_comm, Qt.DisplayRole) == "Added target 10% above"

    # Clean up
    model.delete_notes([test_id])
    assert not any(r["id"] == test_id for r in model._rows)


def test_strategy_notes_proxy_sorting_and_filtering():
    app = QCoreApplication.instance() or QCoreApplication([])
    colors = {"text": "#0F172A", "bg": "#FAF8F5", "card": "#FFFFFF", "surface": "#E2E8F0"}

    model = StrategyNotesModel(colors)
    # Manually populate test rows for deterministic sorting/filtering
    model._rows = [
        {"id": 1, "entry_date": "2026-01-10", "strategy_type": "Beta Pullback", "comments": "Watch for support"},
        {"id": 2, "entry_date": "2026-08-25", "strategy_type": "Alpha Breakout", "comments": "Volume spike 3x"},
        {"id": 3, "entry_date": "2026-05-12", "strategy_type": "Gamma Trend", "comments": "Trailing SL 5%"},
    ]

    proxy = StrategyNotesProxyModel()
    proxy.setSourceModel(model)

    # 1. Sort by Date Ascending
    proxy.sort(0, Qt.AscendingOrder)
    assert proxy.data(proxy.index(0, 0), Qt.EditRole) == "2026-01-10"
    assert proxy.data(proxy.index(1, 0), Qt.EditRole) == "2026-05-12"
    assert proxy.data(proxy.index(2, 0), Qt.EditRole) == "2026-08-25"

    # 2. Sort by Strategy Type Ascending
    proxy.sort(1, Qt.AscendingOrder)
    assert proxy.data(proxy.index(0, 1), Qt.DisplayRole) == "Alpha Breakout"
    assert proxy.data(proxy.index(1, 1), Qt.DisplayRole) == "Beta Pullback"
    assert proxy.data(proxy.index(2, 1), Qt.DisplayRole) == "Gamma Trend"

    # 3. Filter query
    proxy.set_filter_query("Volume")
    assert proxy.rowCount() == 1
    assert proxy.data(proxy.index(0, 1), Qt.DisplayRole) == "Alpha Breakout"

    proxy.set_filter_query("Pullback")
    assert proxy.rowCount() == 1
    assert proxy.data(proxy.index(0, 1), Qt.DisplayRole) == "Beta Pullback"

    proxy.set_filter_query("")
    assert proxy.rowCount() == 3


def test_export_strategy_notes(tmp_path):
    add_strategy_note("Export Test Strat", "Export test comment", entry_date="2026-09-28")
    csv_file = tmp_path / "notes_test.csv"
    ok = export_strategy_notes_to_excel(str(csv_file))
    assert ok is True
    assert csv_file.exists()
    content = csv_file.read_text(encoding="utf-8")
    assert "Export Test Strat" in content
    assert "Export test comment" in content



