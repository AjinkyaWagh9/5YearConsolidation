import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from Backtest.models import Trade
from Backtest.metrics import summarize, build_summary_table


def _trade(net, reason, days=5):
    return Trade("S", "2020-01-02", 100.0, "2020-01-09", 100 + net, days,
                 net, net, max(net, 0), min(net, 0), reason)


def test_summarize_basic():
    trades = [_trade(10, "target"), _trade(-5, "stop_loss"), _trade(2, "time")]
    s = summarize(trades)
    assert s["n_trades"] == 3
    assert round(s["win_rate"], 4) == round(2 / 3, 4)
    assert round(s["avg_pnl"], 4) == round((10 - 5 + 2) / 3, 4)
    assert round(s["profit_factor"], 4) == round(12 / 5, 4)
    assert round(s["pct_stop_loss"], 4) == round(1 / 3, 4)


def test_summarize_empty():
    s = summarize([])
    assert s["n_trades"] == 0
    assert s["profit_factor"] == 0.0


def test_build_summary_table_one_row_per_combo():
    results = {
        (10, 0.10): [_trade(10, "target")],
        (30, 0.12): [_trade(-5, "stop_loss")],
    }
    df = build_summary_table(results)
    assert len(df) == 2
    assert list(df.columns[:2]) == ["holding_days", "target_pct"]
    assert set(zip(df["holding_days"], df["target_pct"])) == {(10, 0.10), (30, 0.12)}


def test_build_summary_table_with_sl_pct():
    results = {
        (10, 0.10, 0.04): [_trade(10, "target")],
        (30, 0.12, 0.08): [_trade(-5, "stop_loss")],
    }
    df = build_summary_table(results)
    assert len(df) == 2
    assert list(df.columns[:3]) == ["sl_pct", "holding_days", "target_pct"]
    assert set(zip(df["sl_pct"], df["holding_days"], df["target_pct"])) == {
        (0.04, 10, 0.10),
        (0.08, 30, 0.12),
    }

