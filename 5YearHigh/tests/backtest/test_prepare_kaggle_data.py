import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from Backtest.prepare_kaggle_data import build_subset, zip_subset


def _df():
    idx = pd.bdate_range("2016-01-04", periods=5, name="Date")
    return pd.DataFrame(
        {"open": np.ones(5), "high": np.ones(5), "low": np.ones(5),
         "close": np.ones(5), "volume": np.ones(5)},
        index=idx,
    )


def test_build_subset_filters_and_copies(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _df().to_parquet(src / "SAIL_daily.parquet")
    _df().to_parquet(src / "NIFTY CPSE_daily.parquet")   # index -> excluded
    _df().to_parquet(src / "SAIL_15minute.parquet")      # wrong interval -> excluded
    dst = tmp_path / "dst"
    copied = build_subset(src, dst)
    assert copied == ["SAIL"]
    assert (dst / "SAIL_daily.parquet").exists()
    assert not (dst / "NIFTY CPSE_daily.parquet").exists()


def test_zip_subset_creates_archive(tmp_path):
    dst = tmp_path / "dst"
    dst.mkdir()
    _df().to_parquet(dst / "SAIL_daily.parquet")
    zp = zip_subset(dst, tmp_path / "out.zip")
    assert zp.exists()
    with zipfile.ZipFile(zp) as z:
        assert any(name.endswith("SAIL_daily.parquet") for name in z.namelist())
