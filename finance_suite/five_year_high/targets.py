from PySide6.QtCore import Qt, QSortFilterProxyModel, QModelIndex
from PySide6.QtGui import QColor

TARGET_COLUMNS = [
    "Symbol", "Buy (₹)", "Qty", "CMP (₹)", "Target (₹)", "To Target", "Pot. Profit (₹)", "Close", "Delete"
]
TARGET_DELETE_COL = len(TARGET_COLUMNS) - 1
TARGET_CLOSE_COL = len(TARGET_COLUMNS) - 2

class TargetsProxyModel(QSortFilterProxyModel):
    def __init__(self, source_model, colors, parent=None):
        super().__init__(parent)
        self.setSourceModel(source_model)
        self.C = colors
        self._source = source_model

    def filterAcceptsRow(self, source_row, source_parent):
        r = self._source.row_at(source_row)
        if not r: 
            return False
        t = r.get("target_price")
        return t is not None and t > 0

    def columnCount(self, parent=QModelIndex()):
        return len(TARGET_COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return TARGET_COLUMNS[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
            
        src_idx = self.mapToSource(index)
        r = self._source.row_at(src_idx.row())
        if not r: 
            return None
            
        col = index.column()

        if role == Qt.DisplayRole:
            if col == TARGET_CLOSE_COL: return "✕"
            if col == TARGET_DELETE_COL: return "🗑"

            cmp_txt = f"₹{r['cmp']:,.2f}" if r['cmp'] > 0 else "—"
            tgt = r.get('target_price', 0)
            tgt_txt = f"₹{tgt:,.2f}" if tgt > 0 else "—"
            
            dist = r.get('dist_to_target_pct', 0)
            to_tgt_txt = f"{dist:.2f}%" if r['cmp'] > 0 else "—"
            
            pot = r.get('potential_profit', 0)
            pot_txt = f"₹{pot:,.0f}" if pot > 0 else "—"

            return [
                r["symbol"],
                f"₹{r['buy_price']:,.2f}",
                f"{r['qty']:,}",
                cmp_txt,
                tgt_txt,
                to_tgt_txt,
                pot_txt,
                "✕",
                "🗑"
            ][col]

        if role == Qt.ForegroundRole:
            k = TARGET_COLUMNS[col]
            if k == "To Target":
                dist = r.get('dist_to_target_pct', 100)
                if r['cmp'] > 0 and dist <= 2.0 and dist >= 0:
                    return QColor("#15803D")
                if r['cmp'] > 0 and dist < 0:
                    return QColor("#15803D") # target hit
                return QColor("#1E293B")
            if k == "Pot. Profit (₹)":
                return QColor("#15803D")
            if k == "Close":
                return QColor("#DC2626")
            if k == "Delete":
                return QColor("#94A3B8")
            return QColor("#1E293B")

        if role == Qt.FontRole:
            from PySide6.QtGui import QFont
            f = QFont("Segoe UI", 11)
            if TARGET_COLUMNS[col] in ("Close", "Delete"):
                f.setPointSize(12)
                f.setBold(True)
                return f
            f.setWeight(QFont.DemiBold if TARGET_COLUMNS[col] in ("Symbol", "Target (₹)", "Pot. Profit (₹)", "To Target", "CMP (₹)") else QFont.Medium)
            return f

        if role == Qt.BackgroundRole:
            if r.get("target_hit"):
                return QColor("#DCFCE7") # soft pastel mint
            return QColor("#F2EFE9" if index.row() % 2 == 0 else "#FAF8F5")
            
        if role == Qt.TextAlignmentRole:
            if col in (TARGET_CLOSE_COL, TARGET_DELETE_COL):
                return Qt.AlignCenter
            if col > 0:
                return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter

        return None

