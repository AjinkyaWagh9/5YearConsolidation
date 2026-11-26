import argparse
import shutil
import zipfile
from pathlib import Path

from Backtest import config
from Backtest.universe import list_equity_symbols


def build_subset(src_dir: Path, dst_dir: Path) -> list[str]:
    src_dir = Path(src_dir)
    dst_dir = Path(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    symbols = list_equity_symbols(src_dir)
    for sym in symbols:
        shutil.copy2(src_dir / f"{sym}_daily.parquet", dst_dir / f"{sym}_daily.parquet")
    return symbols


def zip_subset(dst_dir: Path, zip_path: Path) -> Path:
    dst_dir = Path(dst_dir)
    zip_path = Path(zip_path)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(dst_dir.glob("*_daily.parquet")):
            z.write(f, arcname=f.name)
    return zip_path


def main():
    p = argparse.ArgumentParser(description="Build Kaggle daily equity subset")
    p.add_argument("--src", default=str(config.HISTORICAL_DIR))
    p.add_argument("--out", default="Backtest/kaggle_daily")
    p.add_argument("--zip", default="Backtest/kaggle_daily.zip")
    args = p.parse_args()
    copied = build_subset(Path(args.src), Path(args.out))
    zp = zip_subset(Path(args.out), Path(args.zip))
    print(f"Copied {len(copied)} equity symbols -> {args.out}")
    print(f"Zipped -> {zp}")


if __name__ == "__main__":
    main()
