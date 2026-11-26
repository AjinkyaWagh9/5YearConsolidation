import unittest
from datetime import datetime, time as dtime
from unittest.mock import MagicMock, patch

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root -> finance_suite

from finance_suite.five_year_high.volume_spike import PrevDayVolumeTracker


class TestVolumeSpikeTracker(unittest.TestCase):
    def setUp(self):
        self.tracker = PrevDayVolumeTracker(kite_session=None)
        # Directly populate test profile for a symbol
        # 09:15 -> 1,000 (cum: 1,000)
        # 09:16 -> 2,000 (cum: 3,000)
        # 09:17 -> 1,500 (cum: 4,500)
        # 11:30 -> 10,000 (cum: 50,000)
        # 15:29 -> 5,000 (cum: 200,000)
        times = [dtime(9, 15), dtime(9, 16), dtime(9, 17), dtime(11, 30), dtime(15, 29)]
        cum_vols = [1000.0, 3000.0, 4500.0, 50000.0, 200000.0]
        self.tracker._cache["RELIANCE"] = (times, cum_vols, "2026-09-23")

    def tearDown(self):
        self.tracker._running = False

    def test_get_prev_volume_at_time(self):
        # Before market open
        self.assertEqual(self.tracker.get_prev_volume_at_time("RELIANCE", dtime(9, 0)), 0.0)

        # Exactly at 09:15
        self.assertEqual(self.tracker.get_prev_volume_at_time("RELIANCE", dtime(9, 15)), 1000.0)

        # In between 09:16 and 09:17
        self.assertEqual(self.tracker.get_prev_volume_at_time("RELIANCE", dtime(9, 16, 30)), 3000.0)

        # At 11:30
        self.assertEqual(self.tracker.get_prev_volume_at_time("RELIANCE", dtime(11, 30)), 50000.0)

        # In between 11:30 and 15:29 (e.g. 13:00)
        self.assertEqual(self.tracker.get_prev_volume_at_time("RELIANCE", dtime(13, 0)), 50000.0)

        # After market close
        self.assertEqual(self.tracker.get_prev_volume_at_time("RELIANCE", dtime(15, 35)), 200000.0)

    def test_calculate_spike_pct_positive(self):
        # Today at 11:30: volume is 125,000 vs yesterday's 50,000
        # (125,000 - 50,000) / 50,000 = +150.0%
        spike_pct, prev_vol = self.tracker.calculate_spike_pct("RELIANCE", 125000.0, dtime(11, 30))
        self.assertEqual(prev_vol, 50000.0)
        self.assertAlmostEqual(spike_pct, 150.0, places=2)

    def test_calculate_spike_pct_negative(self):
        # Today at 11:30: volume is 25,000 vs yesterday's 50,000
        # (25,000 - 50,000) / 50,000 = -50.0%
        spike_pct, prev_vol = self.tracker.calculate_spike_pct("RELIANCE", 25000.0, dtime(11, 30))
        self.assertEqual(prev_vol, 50000.0)
        self.assertAlmostEqual(spike_pct, -50.0, places=2)

    def test_request_cached_symbol_does_not_deadlock(self):
        # Regression: request_symbol() for an ALREADY-cached symbol used to
        # self-deadlock — it held self._lock and then called calculate_spike_pct
        # -> get_prev_volume_at_time, which re-acquired the same non-reentrant
        # lock, freezing the calling (GUI) thread forever. RELIANCE is seeded in
        # setUp, so this path must return promptly.
        import threading

        done = threading.Event()

        def _call():
            self.tracker.request_symbol("RELIANCE", "NSE", today_volume=125000.0)
            done.set()

        t = threading.Thread(target=_call, daemon=True)
        t.start()
        t.join(timeout=5.0)
        self.assertTrue(done.is_set(), "request_symbol() deadlocked on a cached symbol")

    def test_mock_kite_fetch(self):
        mock_kite = MagicMock()
        mock_records = [
            # Day 1 (earlier day)
            {"date": datetime(2026, 9, 22, 15, 29), "volume": 1000},
            # Day 2 (most recent completed day: 2026-09-23)
            {"date": datetime(2026, 9, 23, 9, 15), "volume": 2000},
            {"date": datetime(2026, 9, 23, 9, 16), "volume": 3000},
            {"date": datetime(2026, 9, 23, 11, 30), "volume": 5000},
        ]
        mock_kite.historical_data.return_value = mock_records
        self.tracker.set_kite_session(mock_kite)

        with patch("finance_suite.five_year_high.volume_spike.get_instrument_token", return_value=12345):
            self.tracker._fetch_and_cache("TCS", "NSE", today_vol=15000.0)

        self.assertTrue(self.tracker.has_symbol("TCS"))
        # Check cumulative: 09:15 = 2000, 09:16 = 5000, 11:30 = 10000
        prev_vol = self.tracker.get_prev_volume_at_time("TCS", dtime(9, 16))
        self.assertEqual(prev_vol, 5000.0)

        # Check spike at 09:16 with today's vol 15000:
        # (15000 - 5000) / 5000 = +200%
        spike_pct, p_vol = self.tracker.calculate_spike_pct("TCS", 15000.0, dtime(9, 16))
        self.assertAlmostEqual(spike_pct, 200.0, places=2)


class TestStockTableModelVolumeSpike(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_model_columns_and_data(self):
        from finance_suite.five_year_high.main import StockTableModel, COLUMNS, VOL_SPIKE_COL
        from PySide6.QtCore import Qt

        self.assertIn("Vol Spike %", COLUMNS)
        self.assertEqual(VOL_SPIKE_COL, COLUMNS.index("Vol Spike %"))

        model = StockTableModel()
        self.assertEqual(model.columnCount(), len(COLUMNS))

        # Add dummy screened stock row
        row = {
            "symbol": "INFY",
            "company": "Infosys Ltd",
            "cmp": 1800.0,
            "high_5y": 1820.0,
            "diff_pct": -1.1,
            "turnover": 25000000.0,
            "tag": "near",
            "proximity_tag": "within_2",
            "proximity_label": "WITHIN 2%",
            "volume_passed": True,
            "volume_label": "₹2.5 Cr ✓",
            "latest_volume": 14000.0,
        }
        model.append_row(row)
        self.assertEqual(model.rowCount(), 1)

        # Before spike update -> displays "—"
        idx = model.index(0, VOL_SPIKE_COL)
        self.assertEqual(model.data(idx, Qt.DisplayRole), "—")

        # Update volume spike -> +75.5%
        model.update_volume_spike("INFY", 75.5, 8000.0)
        self.assertEqual(model.data(idx, Qt.DisplayRole), "+75.5%")

        # Test tooltip
        tooltip = model.data(idx, Qt.ToolTipRole)
        self.assertIn("+75.5%", tooltip)
        self.assertIn("Volume Spike vs Yesterday", tooltip)

        # Update to negative spike -> -15.2%
        model.update_volume_spike("INFY", -15.2, 16500.0)
        self.assertEqual(model.data(idx, Qt.DisplayRole), "-15.2%")


class TestVolumeSpikeFilter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _make_row(self, symbol, spike=None, turnover=25_000_000.0):
        return {
            "symbol": symbol, "company": symbol, "cmp": 100.0, "high_5y": 105.0,
            "diff_pct": -1.0, "turnover": turnover, "tag": "near",
            "proximity_tag": "within_2", "proximity_label": "WITHIN 2%",
            "volume_passed": True, "volume_label": "ok", "latest_volume": 1000.0,
            "vol_spike_pct": spike,
        }

    def setUp(self):
        from finance_suite.five_year_high import config
        config.set_vol_spike_filter_enabled(False)
        config.set_min_vol_spike_pct(30.0)

    def tearDown(self):
        from finance_suite.five_year_high import config
        config.set_vol_spike_filter_enabled(False)

    def test_filter_off_shows_all(self):
        from finance_suite.five_year_high.main import StockTableModel
        m = StockTableModel()
        m.append_row(self._make_row("A", spike=None))
        m.append_row(self._make_row("B", spike=5.0))
        self.assertEqual(m.rowCount(), 2)  # spike ignored when filter off

    def test_filter_on_hides_pending_and_below(self):
        from finance_suite.five_year_high import config
        from finance_suite.five_year_high.main import StockTableModel
        config.set_vol_spike_filter_enabled(True)
        m = StockTableModel()
        m.append_row(self._make_row("PENDING", spike=None))  # unknown -> hidden
        m.append_row(self._make_row("LOW", spike=10.0))       # below 30 -> hidden
        m.append_row(self._make_row("HIGH", spike=45.0))      # >= 30 -> shown
        self.assertEqual(m.rowCount(), 1)
        self.assertEqual(m.all_rows().__len__(), 3)           # all tracked in backing list

    def test_async_spike_arrival_reveals_row(self):
        from finance_suite.five_year_high import config
        from finance_suite.five_year_high.main import StockTableModel
        config.set_vol_spike_filter_enabled(True)
        m = StockTableModel()
        m.append_row(self._make_row("X", spike=None))
        self.assertEqual(m.rowCount(), 0)                     # hidden while pending
        m.update_volume_spike("X", 55.0, 1000.0)             # spike arrives >= 30
        self.assertEqual(m.rowCount(), 1)                     # now visible

    def test_spike_drop_hides_row(self):
        from finance_suite.five_year_high import config
        from finance_suite.five_year_high.main import StockTableModel
        config.set_vol_spike_filter_enabled(True)
        m = StockTableModel()
        m.append_row(self._make_row("Y", spike=80.0))
        self.assertEqual(m.rowCount(), 1)
        m.update_volume_spike("Y", 12.0, 1000.0)             # falls below threshold
        self.assertEqual(m.rowCount(), 0)                     # hidden


if __name__ == "__main__":
    unittest.main()

