"""Entry script for the Finance Suite GUI (both screeners as tabs).

Used by PyInstaller and for local runs. Packaged modules use relative
imports, so this thin launcher imports them as part of the package.
"""
import multiprocessing
import sys
from pathlib import Path

if __name__ == "__main__":
    multiprocessing.freeze_support()
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # repo root
    if "--self-check" in sys.argv[1:]:
        from finance_suite.selfcheck import main as selfcheck
        sys.exit(selfcheck(show_dialog=True))
    from finance_suite.shell import main
    main()
