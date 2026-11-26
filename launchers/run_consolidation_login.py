"""Entry script for Consolidation KiteLogin CLI (used by PyInstaller and for local runs).

Packaged modules use relative imports, so they cannot be run as top-level
scripts; this thin launcher imports them as part of the package instead.
"""
import multiprocessing
import sys
from pathlib import Path

if __name__ == "__main__":
    multiprocessing.freeze_support()
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # repo root
    from finance_suite.consolidation.kite_login import login
    login()
