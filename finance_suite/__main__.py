"""Launch the Finance Suite (both screeners in one window).

    python -m finance_suite                 (from the repo root)
    python finance_suite/__main__.py        (also works, e.g. IDE "Run")
"""
import multiprocessing
import sys
from pathlib import Path

if __name__ == "__main__":
    multiprocessing.freeze_support()
    if not __package__:   # run as a file path: make the package importable
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # repo root
    from finance_suite.shell import main
    main()
