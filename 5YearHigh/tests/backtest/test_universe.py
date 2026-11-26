import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from Backtest.universe import is_tradeable_equity


def test_accepts_plain_equity_symbols():
    for sym in ["SAIL", "RELIANCE", "INFY", "TCS", "COCHINSHIP"]:
        assert is_tradeable_equity(sym) is True


def test_rejects_indices():
    for sym in ["NIFTY MIDSML 400", "NIFTY CPSE", "NIFTY FINSRV25 50", "SENSEX", "INDIA VIX"]:
        assert is_tradeable_equity(sym) is False


def test_rejects_etfs():
    for sym in ["BANK10BETF", "GOLDBEES", "LIQUIDCASE"]:
        assert is_tradeable_equity(sym) is False


def test_rejects_bonds_and_numeric_codes():
    for sym in ["971SCL28I-BC", "IIFLZC26-NN", "531301", "504176"]:
        assert is_tradeable_equity(sym) is False
