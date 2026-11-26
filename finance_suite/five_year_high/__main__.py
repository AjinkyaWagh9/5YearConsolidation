"""Launch 5YearHigh Pro standalone.

    python -m finance_suite.five_year_high                         (from the repo root)
    python finance_suite/five_year_high/__main__.py                (also works, e.g. IDE "Run")
"""
import multiprocessing
import sys
from pathlib import Path

if __name__ == "__main__":
    multiprocessing.freeze_support()
    if not __package__:   # run as a file path: make the package importable
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))   # repo root
    from finance_suite.five_year_high.main import main
    main()
