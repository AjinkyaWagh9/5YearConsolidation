import unittest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root -> finance_suite

from finance_suite.five_year_high import config
from finance_suite.five_year_high.main import StockTableModel, Sidebar


class TestAboveHighFilter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        config.set_above_high_filter_enabled(False)
        config.set_vol_spike_filter_enabled(False)
        config.set_min_traded_value(0.0)

    def tearDown(self):
        config.set_above_high_filter_enabled(False)
        config.set_vol_spike_filter_enabled(False)

    def _make_row(self, symbol, cmp, high_5y, tag="near", turnover=50_000_000.0):
        diff_pct = ((cmp - high_5y) / high_5y) * 100 if high_5y > 0 else 0.0
        return {
            "symbol": symbol,
            "company": symbol,
            "cmp": cmp,
            "high_5y": high_5y,
            "diff_pct": diff_pct,
            "turnover": turnover,
            "tag": tag,
            "proximity_tag": "new_high" if cmp >= high_5y else "within_2",
            "proximity_label": "NEW HIGH" if cmp >= high_5y else "WITHIN 2%",
            "volume_passed": True,
            "volume_label": "ok",
            "latest_volume": 1000.0,
            "vol_spike_pct": 50.0,
        }

    def test_filter_off_shows_both_near_and_above(self):
        model = StockTableModel()
        model.append_row(self._make_row("NEAR_STOCK", cmp=98.0, high_5y=100.0, tag="near"))
        model.append_row(self._make_row("ABOVE_STOCK", cmp=105.0, high_5y=100.0, tag="alert"))
        self.assertEqual(model.rowCount(), 2)

    def test_filter_on_shows_only_above_high(self):
        config.set_above_high_filter_enabled(True)
        model = StockTableModel()
        model.append_row(self._make_row("NEAR_STOCK", cmp=98.0, high_5y=100.0, tag="near"))
        model.append_row(self._make_row("EXACT_HIGH", cmp=100.0, high_5y=100.0, tag="alert"))
        model.append_row(self._make_row("ABOVE_STOCK", cmp=105.0, high_5y=100.0, tag="alert"))
        # NEAR_STOCK (98 < 100) should be hidden
        # EXACT_HIGH (100 >= 100) and ABOVE_STOCK (105 >= 100) should be shown
        self.assertEqual(model.rowCount(), 2)
        shown_symbols = [model._data[i]["symbol"] for i in range(model.rowCount())]
        self.assertIn("EXACT_HIGH", shown_symbols)
        self.assertIn("ABOVE_STOCK", shown_symbols)
        self.assertNotIn("NEAR_STOCK", shown_symbols)
        # All 3 rows should still be stored in backing list _all
        self.assertEqual(len(model.all_rows()), 3)

    def test_toggling_filter_dynamically_refreshes(self):
        model = StockTableModel()
        model.append_row(self._make_row("NEAR_STOCK", cmp=98.0, high_5y=100.0, tag="near"))
        model.append_row(self._make_row("ABOVE_STOCK", cmp=105.0, high_5y=100.0, tag="alert"))
        self.assertEqual(model.rowCount(), 2)

        # Toggle filter ON
        config.set_above_high_filter_enabled(True)
        model.refresh_filter()
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(model._data[0]["symbol"], "ABOVE_STOCK")

        # Toggle filter OFF
        config.set_above_high_filter_enabled(False)
        model.refresh_filter()
        self.assertEqual(model.rowCount(), 2)

    def test_live_price_tick_crosses_above_high_reveals_row(self):
        config.set_above_high_filter_enabled(True)
        model = StockTableModel()
        # Initially near 5Y high (98 < 100) -> hidden
        model.append_row(self._make_row("STOCK_A", cmp=98.0, high_5y=100.0, tag="near"))
        self.assertEqual(model.rowCount(), 0)

        # Price ticks up to 102 (CMP > high_5y) -> revealed
        model.update_live_price("STOCK_A", 102.0, 500_000.0)
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(model._data[0]["symbol"], "STOCK_A")

    def test_live_price_tick_falls_below_high_hides_row(self):
        config.set_above_high_filter_enabled(True)
        model = StockTableModel()
        # Initially above 5Y high (105 > 100) -> shown
        model.append_row(self._make_row("STOCK_B", cmp=105.0, high_5y=100.0, tag="alert"))
        self.assertEqual(model.rowCount(), 1)

        # Price drops to 99.0 (CMP < high_5y) -> hidden
        model.update_live_price("STOCK_B", 99.0, 500_000.0)
        self.assertEqual(model.rowCount(), 0)

    def test_sidebar_signal_emitted(self):
        sidebar = Sidebar()
        received = []
        sidebar.above_high_filter_changed.connect(lambda val: received.append(val))

        sidebar._above_high_check.setChecked(True)
        self.assertEqual(received, [True])

        sidebar._above_high_check.setChecked(False)
        self.assertEqual(received, [True, False])


if __name__ == "__main__":
    unittest.main()
