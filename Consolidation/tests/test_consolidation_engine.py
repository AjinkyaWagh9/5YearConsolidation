"""
Unit Tests for Consolidation Quantitative Engine (test_engine.py)
"""

import unittest
import numpy as np
import pandas as pd
from datetime import datetime, timedelta

from finance_suite.consolidation.engine import evaluate_base_candidate, update_candidate_live


class TestConsolidationEngine(unittest.TestCase):
    def setUp(self):
        # Create a synthetic dataset of 800 daily bars (~3+ years)
        dates = [datetime(2023, 1, 1) + timedelta(days=i) for i in range(800)]
        
        # Scenario 1: A stock that peaks at 1000, crashes to 400 (60% drop),
        # and has been consolidating around 450 (within 400-500) for the last 90 days.
        np.random.seed(42)
        n = 800
        prices = np.zeros(n)
        
        # Rising to peak at bar 200
        prices[:200] = np.linspace(500, 1000, 200)
        # Crashing to trough at bar 400
        prices[200:400] = np.linspace(1000, 400, 200)
        # Slowly oscillating around 450 up to bar 800
        # The base window is the last 60 bars: keep tightly between 430 and 470 (Mean ~450, ±20% corridor is 360 - 540)
        prices[400:740] = 450 + np.random.normal(0, 10, 340)
        prices[740:] = 450 + np.random.uniform(-15, 15, 60) # Last 60 bars tightly inside corridor
        
        highs = prices + np.random.uniform(1, 5, n)
        lows = prices - np.random.uniform(1, 5, n)
        closes = prices
        volumes = np.full(n, 200_000) # Volume comfortably above 100k
        
        self.qualifying_df = pd.DataFrame({
            "High": highs,
            "Low": lows,
            "Close": closes,
            "Volume": volumes,
        }, index=dates)

    def test_qualifying_candidate(self):
        res = evaluate_base_candidate(
            self.qualifying_df,
            symbol="TEST_STOCK.NS",
            lookback_days=756,
            min_drop_pct=0.50,
            base_window_days=60,
            band_pct=0.20,
            tolerance_pct=0.95,
            min_avg_volume=100_000,
        )
        self.assertIsNotNone(res)
        self.assertEqual(res["Symbol"], "TEST_STOCK")
        self.assertAlmostEqual(res["Peak High"], 1005.0, delta=10.0)
        self.assertGreaterEqual(res["Max Drop %"], 55.0)
        self.assertGreaterEqual(res["In-Range %"], 95.0)
        self.assertEqual(res["Stage"], "Consolidating")
        self.assertIn("Base Low", res)
        self.assertIn("Base High", res)
        self.assertTrue(res["Base Low"] <= res["CMP"] <= res["Base High"])
        self.assertIn("Min Close", res)
        self.assertIn("Max Close", res)
        self.assertLessEqual(res["Min Close"], res["Max Close"])
        expected_min_c = round(float(self.qualifying_df["Close"].iloc[-60:].min()), 2)
        expected_max_c = round(float(self.qualifying_df["Close"].iloc[-60:].max()), 2)
        self.assertEqual(res["Min Close"], expected_min_c)
        self.assertEqual(res["Max Close"], expected_max_c)
        self.assertIn("To Max C %", res)
        self.assertIn("To Peak %", res)
        expected_to_max_c = round(((res["Max Close"] - res["CMP"]) / res["CMP"]) * 100.0, 1)
        self.assertEqual(res["To Max C %"], expected_to_max_c)
        self.assertEqual(res["To Peak %"], expected_to_max_c)

    def test_fails_if_volume_low(self):
        df_low_vol = self.qualifying_df.copy()
        df_low_vol["Volume"] = 10_000  # < 100k
        res = evaluate_base_candidate(
            df_low_vol,
            symbol="LOW_VOL.NS",
            min_avg_volume=100_000,
        )
        self.assertIsNone(res)

    def test_fails_if_recovered(self):
        # Stock crashed earlier, but CMP recovered back to 950 (near 1000 peak)
        df_rec = self.qualifying_df.copy()
        df_rec.iloc[-60:, df_rec.columns.get_loc("Close")] = 950.0
        df_rec.iloc[-60:, df_rec.columns.get_loc("High")] = 960.0
        df_rec.iloc[-60:, df_rec.columns.get_loc("Low")] = 940.0
        res = evaluate_base_candidate(
            df_rec,
            symbol="RECOVERED.NS",
            min_drop_pct=0.50,
        )
        self.assertIsNone(res)

    def test_fails_if_volatility_exceeds_tolerance(self):
        # Stock in base window wildy swings beyond ±20% corridor
        df_wild = self.qualifying_df.copy()
        # Make 20 out of 60 days (33%) swing to 200 or 800 (outside ±20% corridor)
        for idx in range(-20, 0):
            df_wild.iloc[idx, df_wild.columns.get_loc("Close")] = 200.0
        res = evaluate_base_candidate(
            df_wild,
            symbol="WILD.NS",
            base_window_days=60,
            tolerance_pct=0.95,
        )
        self.assertIsNone(res)

    def test_fails_if_price_below_floor(self):
        # Stock meets base criteria, but CMP is ₹35.0 (below ₹50 price floor)
        df_cheap = self.qualifying_df.copy()
        df_cheap = df_cheap * 0.05  # Scale down: peak becomes ~50, CMP becomes ~22.5
        res = evaluate_base_candidate(
            df_cheap,
            symbol="PENNY.NS",
            min_price=50.0,
        )
        self.assertIsNone(res)

    def test_fails_if_current_drop_below_threshold(self):
        # Stock crashed 60% historically, but base / CMP is down only 40% (bounced back).
        # When min_drop_pct=0.50 (50%), it must be rejected!
        df_bounced = self.qualifying_df.copy()
        # Set base window prices to 600 (40% drop from 1000 peak)
        df_bounced.iloc[-60:, df_bounced.columns.get_loc("Close")] = 600.0
        df_bounced.iloc[-60:, df_bounced.columns.get_loc("High")] = 605.0
        df_bounced.iloc[-60:, df_bounced.columns.get_loc("Low")] = 595.0
        res = evaluate_base_candidate(
            df_bounced,
            symbol="BOUNCED.NS",
            min_drop_pct=0.50, # Requires >= 50% drop
            base_window_days=60,
        )
        self.assertIsNone(res)

    def test_live_update_breakout_and_proximity(self):
        candidate = {
            "Symbol": "ABC",
            "Peak High": 1000.0,
            "CMP": 450.0,
            "Base Low": 360.0,
            "Base High": 540.0,
            "Max Close": 480.0,
            "Drop %": 55.0,
            "To Breakout %": 20.0,
            "To Max C %": 6.7,
            "Stage": "Consolidating",
        }
        # 1. Normal live price inside corridor below Max Close
        up1, alert1 = update_candidate_live(candidate, 460.0)
        self.assertEqual(up1["CMP"], 460.0)
        self.assertEqual(up1["Stage"], "Consolidating")
        self.assertIn("To Max C %", up1)
        expected_live_to_max_c = round(((480.0 - 460.0) / 460.0) * 100.0, 1)
        self.assertEqual(up1["To Max C %"], expected_live_to_max_c)
        self.assertEqual(up1["To Peak %"], expected_live_to_max_c)
        self.assertIsNone(alert1)

        # 2. Live price reaches/exceeds Max Close (480) -> BUY TRIGGER
        up2, alert2 = update_candidate_live(candidate, 485.0)
        self.assertEqual(up2["CMP"], 485.0)
        self.assertEqual(up2["Stage"], "Buy Trigger 🟢")
        self.assertIsNotNone(alert2)
        self.assertEqual(alert2["type"], "BUY_TRIGGER")

        # 3. Approaching breakout within 2% (e.g. at 535, Base High is 540 -> distance is ~0.9%)
        up3, alert3 = update_candidate_live(candidate, 535.0, proximity_alert_pct=2.0)
        self.assertEqual(up3["CMP"], 535.0)
        # At 535 it's >= 480 (Max Close) so it remains in Buy Trigger
        self.assertEqual(up3["Stage"], "Buy Trigger 🟢")

        # 4. Full breakout (CMP > 540)
        up4, alert4 = update_candidate_live(candidate, 545.0)
        self.assertEqual(up4["CMP"], 545.0)
        self.assertEqual(up4["Stage"], "Breakout! 🚀")
        self.assertIsNotNone(alert4)
        self.assertEqual(alert4["type"], "BREAKOUT")

    def test_turnover_filtering(self):
        # qualifying_df has CMP ~450 and Volume = 200,000 -> Daily Turnover ~ 90,000,000 (₹9 Cr)
        res = evaluate_base_candidate(
            self.qualifying_df,
            symbol="TURNOVER_PASS.NS",
            min_avg_turnover=50_000_000.0, # ₹5 Cr threshold -> should PASS
        )
        self.assertIsNotNone(res)
        self.assertIn("30D Avg Turnover", res)
        self.assertGreaterEqual(res["30D Avg Turnover"], 80_000_000.0)

        # High turnover threshold -> should FAIL
        res_fail = evaluate_base_candidate(
            self.qualifying_df,
            symbol="TURNOVER_FAIL.NS",
            min_avg_turnover=150_000_000.0, # ₹15 Cr threshold -> should FAIL
        )
        self.assertIsNone(res_fail)

    def test_turnover_parser(self):
        from finance_suite.consolidation.ui_main import parse_turnover_input
        self.assertEqual(parse_turnover_input("1 Cr"), 10_000_000.0)
        self.assertEqual(parse_turnover_input("2.5 cr"), 25_000_000.0)
        self.assertEqual(parse_turnover_input("50L"), 5_000_000.0)
        self.assertEqual(parse_turnover_input("50 Lakh"), 5_000_000.0)
        self.assertEqual(parse_turnover_input("50,00,000"), 5_000_000.0)
        self.assertEqual(parse_turnover_input("10000000"), 10_000_000.0)
        self.assertEqual(parse_turnover_input("₹1.2 Cr"), 12_000_000.0)
        self.assertEqual(parse_turnover_input("500k"), 500_000.0)
        self.assertEqual(parse_turnover_input(""), 0.0)
        self.assertEqual(parse_turnover_input("0"), 0.0)
        self.assertEqual(parse_turnover_input("invalid"), 0.0)


if __name__ == "__main__":
    unittest.main()
