"""
Make a lean zip of the project to copy to a Windows PC and build there.

    python3 tools/make_windows_zip.py            -> ~/Desktop/FinanceSuite-project.zip

On Windows: unzip it, open the folder, double-click build.bat.

Left out (not needed to build): git history, caches, virtual envs, previous
builds, live databases/logs/tokens, the parquet price cache, backtest output.
Kept: all source, build scripts, icons, and Consolidation's small seed data
(consolidation.db, nse_equities.json) that the build bundles.

The zip DOES include finance_suite/core/kite_secrets.py (your Kite API key and
secret) so build.bat doesn't have to ask for them. Keep the zip private.
"""

import fnmatch
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
EXCLUDE = [
    ".git", ".git/*", "*/__pycache__/*", "__pycache__/*", "*.pyc", "*.DS_Store", ".DS_Store",
    ".venv*", "*/.venv*", ".pytest_cache/*", "*/.pytest_cache/*", ".idea/*", ".vscode/*",
    "packaging/dist/*", "packaging/build/*", "build/*", "dist/*", "*.zip",
    "data/*",                                        # suite token / locks
    "5YearHigh/data/*", "5YearHigh/cache.db", "5YearHigh/db.sqlite3",
    "5YearHigh/Backtest/output/*", "5YearHigh/Backtest/output_smoke/*",
    "Consolidation/data/Daily/*", "Consolidation/data/*.log*", "Consolidation/data/*backup*",
    "*access_token.json", "*.log", "*.log.[0-9]",
    "graphify-out/*",
]
ROOT_NAME = "FinanceSuite"


def excluded(rel: str) -> bool:
    return any(fnmatch.fnmatch(rel, pat) for pat in EXCLUDE)


def main():
    out = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else Path.home() / "Desktop" / "FinanceSuite-project.zip"
    must_have = [REPO / "build.bat", REPO / "packaging" / "build_app.bat", REPO / "packaging" / "finance_suite.spec"]
    missing = [str(p.relative_to(REPO)) for p in must_have if not p.exists()]
    if missing:
        sys.exit(f"Missing {missing}: check out the branch with the one-click build first.")
    secrets = REPO / "finance_suite" / "core" / "kite_secrets.py"

    n, size = 0, 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(REPO.rglob("*")):
            rel = p.relative_to(REPO).as_posix()
            if p.is_dir() or excluded(rel):
                continue
            z.write(p, f"{ROOT_NAME}/{rel}")
            n += 1
            size += p.stat().st_size
    print(f"Wrote {out}  ({n} files, {size / 1e6:.1f} MB before compression, "
          f"{out.stat().st_size / 1e6:.1f} MB zipped)")
    print("Includes kite_secrets.py (API key + secret): keep this zip private." if secrets.exists()
          else "No kite_secrets.py found: build.bat will ask for the API key and secret.")
    print("On Windows: unzip, open the FinanceSuite folder, double-click build.bat.")


if __name__ == "__main__":
    main()
