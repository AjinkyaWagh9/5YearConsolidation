"""
5YearHigh Pro — Strategy Notes Tracking (notes.py)
==================================================
Screen 6: Strategy Notes — Journaling with auto-fetched entry date,
strategy type, and comments. Supports inline editing, sorting, search,
and Excel export.
"""

from __future__ import annotations

import logging
from typing import Optional
from datetime import datetime

from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, QSortFilterProxyModel
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QStyledItemDelegate, QLineEdit

from .db import (
    add_strategy_note, get_strategy_notes,
    update_strategy_note_field, delete_strategy_notes
)

logger = logging.getLogger("5yearhigh.notes")

NOTE_COLUMNS = ["Date", "Strategy Type", "Comments"]
NOTE_DATE_COL = 0
NOTE_STRATEGY_COL = 1
NOTE_COMMENTS_COL = 2


def _format_date(date_str: str) -> str:
    """Format YYYY-MM-DD string to DD/Mon/YY format (e.g. '2026-09-28' -> '28/Sep/26')."""
    if not date_str:
        return "—"
    try:
        s = str(date_str).strip().split()[0]
        dt = datetime.strptime(s, "%Y-%m-%d")
        return dt.strftime("%d/%b/%y")
    except Exception:
        return str(date_str)


class StrategyNotesModel(QAbstractTableModel):
    """
    Table model for Strategy Notes (Tab 6).
    Displays Date, Strategy Type, and Comments with inline editing and persistence.
    """

    def __init__(self, colors: dict, parent=None):
        super().__init__(parent)
        self.C = colors
        self._rows: list[dict] = []
        self.reload()

    def reload(self):
        """Reload notes from SQLite database."""
        self.beginResetModel()
        self._rows = get_strategy_notes()
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(NOTE_COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return NOTE_COLUMNS[section]
        return super().headerData(section, orientation, role)

    def row_at(self, row_idx: int) -> Optional[dict]:
        if 0 <= row_idx < len(self._rows):
            return self._rows[row_idx]
        return None

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None

        r = self._rows[index.row()]
        col = index.column()

        if role == Qt.DisplayRole:
            if col == NOTE_DATE_COL:
                return _format_date(r.get("entry_date", ""))
            if col == NOTE_STRATEGY_COL:
                return r.get("strategy_type", "") or "—"
            if col == NOTE_COMMENTS_COL:
                return r.get("comments", "")

        if role == Qt.EditRole:
            if col == NOTE_DATE_COL:
                return r.get("entry_date", "")
            if col == NOTE_STRATEGY_COL:
                return r.get("strategy_type", "")
            if col == NOTE_COMMENTS_COL:
                return r.get("comments", "")

        if role == Qt.ToolTipRole:
            if col == NOTE_COMMENTS_COL:
                return r.get("comments", "") or "Double-click to add comments"
            if col == NOTE_DATE_COL:
                return f"Entered on: {r.get('entry_date', '')}"
            return "Double-click to edit"

        if role == Qt.TextAlignmentRole:
            if col == NOTE_DATE_COL:
                return int(Qt.AlignCenter)
            return int(Qt.AlignLeft | Qt.AlignVCenter)

        if role == Qt.FontRole:
            f = QFont("Segoe UI", 11)
            if col == NOTE_STRATEGY_COL:
                f.setWeight(QFont.DemiBold)
            else:
                f.setWeight(QFont.Medium)
            return f

        if role == Qt.ForegroundRole:
            return QColor("#0F172A")

        if role == Qt.BackgroundRole:
            # Alternating light row backgrounds
            return QColor("#F8FAFC" if index.row() % 2 == 1 else "#FFFFFF")

        return None

    def flags(self, index: QModelIndex):
        base = super().flags(index)
        if index.isValid():
            return base | Qt.ItemIsEditable
        return base

    def setData(self, index: QModelIndex, value, role=Qt.EditRole):
        if role != Qt.EditRole or not index.isValid():
            return False

        col = index.column()
        row_idx = index.row()
        note = self._rows[row_idx]
        note_id = note.get("id")
        if not note_id:
            return False

        val_str = str(value).strip() if value is not None else ""

        if col == NOTE_DATE_COL:
            # Support updating the entry date (validate format or preserve)
            note["entry_date"] = val_str
            update_strategy_note_field(note_id, "entry_date", val_str)
        elif col == NOTE_STRATEGY_COL:
            note["strategy_type"] = val_str
            update_strategy_note_field(note_id, "strategy_type", val_str)
        elif col == NOTE_COMMENTS_COL:
            note["comments"] = val_str
            update_strategy_note_field(note_id, "comments", val_str)
        else:
            return False

        self.dataChanged.emit(index, index, [Qt.DisplayRole, Qt.EditRole, Qt.ToolTipRole])
        return True

    def add_note(self, strategy_type: str, comments: str, entry_date: Optional[str] = None) -> int:
        """
        Add a new note to the database and reload model.
        Auto-fetches the date on which the strategy was entered (today's date if omitted).
        """
        new_id = add_strategy_note(strategy_type=strategy_type, comments=comments, entry_date=entry_date)
        self.reload()
        return new_id

    def delete_notes(self, note_ids: list[int]):
        """Delete multiple notes by their IDs and reload model."""
        if not note_ids:
            return
        delete_strategy_notes(note_ids)
        self.reload()


class StrategyNotesProxyModel(QSortFilterProxyModel):
    """
    Sort & Filter proxy model for Strategy Notes.
    Enables searching by text across Strategy Type and Comments,
    and sorting correctly by Date (chronologically) and text (case-insensitively).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._filter_query = ""

    def set_filter_query(self, query: str):
        self._filter_query = (query or "").strip().lower()
        self.invalidate()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        if not self._filter_query:
            return True

        model = self.sourceModel()
        if not hasattr(model, "row_at"):
            return True

        row = model.row_at(source_row)
        if not row:
            return False

        strat = (row.get("strategy_type") or "").lower()
        comm = (row.get("comments") or "").lower()
        dt = (row.get("entry_date") or "").lower()

        return (self._filter_query in strat
                or self._filter_query in comm
                or self._filter_query in dt)

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:
        model = self.sourceModel()
        if not hasattr(model, "row_at"):
            return super().lessThan(left, right)

        l_row = model.row_at(left.row())
        r_row = model.row_at(right.row())
        if not l_row or not r_row:
            return super().lessThan(left, right)

        col = left.column()
        if col == NOTE_DATE_COL:
            l_dt = l_row.get("entry_date") or ""
            r_dt = r_row.get("entry_date") or ""
            return l_dt < r_dt
        elif col == NOTE_STRATEGY_COL:
            l_strat = (l_row.get("strategy_type") or "").lower()
            r_strat = (r_row.get("strategy_type") or "").lower()
            return l_strat < r_strat
        elif col == NOTE_COMMENTS_COL:
            l_comm = (l_row.get("comments") or "").lower()
            r_comm = (r_row.get("comments") or "").lower()
            return l_comm < r_comm

        return super().lessThan(left, right)


def export_strategy_notes_to_excel(filepath: str) -> bool:
    """
    Export all strategy notes to an Excel (.xlsx) or CSV file.
    """
    notes = get_strategy_notes()
    rows = []
    for n in notes:
        rows.append({
            "Date": n.get("entry_date", ""),
            "Strategy Type": n.get("strategy_type", ""),
            "Comments": n.get("comments", ""),
        })

    try:
        import pandas as pd
        df = pd.DataFrame(rows)
        if filepath.lower().endswith(".csv"):
            df.to_csv(filepath, index=False)
        else:
            df.to_excel(filepath, index=False, engine="openpyxl")
        return True
    except Exception as e:
        logger.error(f"Failed to export strategy notes: {e}")
        # Fallback to plain CSV export
        try:
            import csv
            with open(filepath, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=NOTE_COLUMNS)
                writer.writeheader()
                writer.writerows(rows)
            return True
        except Exception as e2:
            logger.error(f"Fallback CSV export failed: {e2}")
            return False


# =============================================================================
# STRATEGY NOTES DELEGATE — inline QLineEdit with teal highlight border
# =============================================================================
class NotesCellDelegate(QStyledItemDelegate):
    """
    Delegate for editing cells in Strategy Notes table (Date, Strategy Type, Comments).
    Uses an inline QLineEdit supporting arbitrary text with auto-selection on focus
    and crisp teal focus border (#0D9488).
    """
    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        editor.setStyleSheet("""
            QLineEdit {
                background: #FFFFFF;
                color: #0F172A;
                border: 1.5px solid #0D9488;
                border-radius: 4px;
                padding: 2px 6px;
                font-size: 11pt;
                font-weight: 500;
            }
        """)
        return editor

    def setEditorData(self, editor, index):
        val = index.model().data(index, Qt.EditRole)
        editor.setText(str(val) if val is not None else "")
        editor.selectAll()

    def setModelData(self, editor, model, index):
        model.setData(index, editor.text().strip(), Qt.EditRole)

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect)
