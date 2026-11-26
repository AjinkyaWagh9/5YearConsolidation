import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root -> finance_suite

from finance_suite.five_year_high.config import is_liquidcase
from finance_suite.five_year_high.engine import screen_stock
from finance_suite.five_year_high.main import screen_from_cache, StockTableModel


def test_is_liquidcase_detection():
    # Direct symbol match
    assert is_liquidcase("LIQUIDCASE") is True
    assert is_liquidcase("liquidcase") is True
    assert is_liquidcase("LIQUIDCASE.NS") is True
    assert is_liquidcase("LIQUIDCASE-EQ") is True

    # BSE scrip code & company name
    assert is_liquidcase("544089") is True
    assert is_liquidcase("544089", "ZERODHA NIFTY 1D RATE LIQUID ETF") is True
    assert is_liquidcase("SOME_CODE", "ZERODHA NIFTY 1D RATE LIQUID ETF") is True
    assert is_liquidcase("SOME_CODE", tradingsymbol="LIQUIDCASE") is True

    # Liquid / BEES / ETF funds from user screenshot
    assert is_liquidcase("LIQGRWBEES") is True
    assert is_liquidcase("LIQUID") is True
    assert is_liquidcase("LIQUID1") is True
    assert is_liquidcase("LIQUIDADD") is True
    assert is_liquidcase("LIQUIDBEES") is True
    assert is_liquidcase("LIQUIDETF") is True
    assert is_liquidcase("LIQUIDIETF") is True
    assert is_liquidcase("LTGILTBEES") is True
    assert is_liquidcase("SBILIQETF") is True
    assert is_liquidcase("GOLDBEES") is True
    assert is_liquidcase("NIFTYBEES") is True
    assert is_liquidcase("BANKBEES") is True
    assert is_liquidcase("CPSEETF") is True
    assert is_liquidcase("BBETF0432") is True
    assert is_liquidcase("SOME_SYM", "MIRAE ASSET NIFTY 50 ETF") is True

    # Regular stocks should NOT match
    assert is_liquidcase("RELIANCE") is False
    assert is_liquidcase("TCS", "TATA CONSULTANCY SERVICES") is False
    assert is_liquidcase("INFY", "INFOSYS LIMITED") is False
    assert is_liquidcase("HDFCBANK", "HDFC BANK LIMITED") is False
    assert is_liquidcase("LLOYDSENGG", "LLOYDS ENGINEERING WORKS LIMITED") is False
    assert is_liquidcase("JETFREIGHT", "JET FREIGHT LOGISTICS") is False
    assert is_liquidcase("", "") is False


def test_screen_from_cache_filters_liquidcase():
    cached_data = {
        "high_5y": 115.0,
        "high_date": "2026-09-01",
        "vol_avg_10d": 100000.0,
        "last_close": 115.0,
        "std_20d_pct": 0.01,
        "std_20d_pts": 0.01,
    }
    
    # Regular stock at new high -> passes screening
    res_normal = screen_from_cache(
        symbol="ABC",
        company="ABC Corp",
        exchange="NSE",
        cached=cached_data,
        cmp=116.0,
        volume=1000000.0,
    )
    assert res_normal is not None
    assert res_normal["symbol"] == "ABC"

    # LIQUIDCASE at new high -> filtered out (returns None)
    res_liquidcase = screen_from_cache(
        symbol="LIQUIDCASE",
        company="ZERODHA NIFTY 1D RATE LIQUID ETF",
        exchange="NSE",
        cached=cached_data,
        cmp=116.0,
        volume=1000000.0,
    )
    assert res_liquidcase is None

    # BSE 544089 -> filtered out
    res_bse_liquidcase = screen_from_cache(
        symbol="544089",
        company="ZERODHA NIFTY 1D RATE LIQUID ETF",
        exchange="BSE",
        cached=cached_data,
        cmp=116.0,
        volume=1000000.0,
    )
    assert res_bse_liquidcase is None


def test_screen_stock_filters_liquidcase():
    class DummyProvider:
        pass

    res = screen_stock(
        symbol="LIQUIDCASE",
        company="ZERODHA NIFTY 1D RATE LIQUID ETF",
        exchange="NSE",
        provider=DummyProvider(),
        live_price=116.0,
        live_volume=100000.0,
    )
    assert res is None


def test_stock_table_model_filters_liquidcase(qtbot=None):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])

    model = StockTableModel()
    
    row_liquidcase = {
        "symbol": "LIQUIDCASE",
        "company": "ZERODHA NIFTY 1D RATE LIQUID ETF",
        "cmp": 116.0,
        "high_5y": 115.0,
        "diff_pct": 0.87,
        "distance_pct": 0.8,
        "turnover": 50000000.0,
        "tag": "alert",
        "volume_passed": True,
    }

    row_normal = {
        "symbol": "TATAMOTORS",
        "company": "TATA MOTORS LTD",
        "cmp": 1000.0,
        "high_5y": 990.0,
        "diff_pct": 1.01,
        "distance_pct": 1.0,
        "turnover": 50000000.0,
        "tag": "alert",
        "volume_passed": True,
    }

    # Append both
    model.append_row(row_liquidcase)
    model.append_row(row_normal)

    # LIQUIDCASE should not be added to model data or backing list
    symbols_in_data = [model.data(model.index(i, 0)) for i in range(model.rowCount())]
    assert "LIQUIDCASE" not in symbols_in_data
    assert "TATAMOTORS" in symbols_in_data
    assert len(model.all_rows()) == 1
    assert model.all_rows()[0]["symbol"] == "TATAMOTORS"
