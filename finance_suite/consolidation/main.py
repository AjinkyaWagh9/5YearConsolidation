"""
Consolidation — Application Entry Point (main.py)
=================================================
Launches the PySide6 Desktop Application.
"""

import sys
import logging
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt

# Launched directly as a file (e.g. an IDE "Run" button) instead of with
# `python -m`: re-run this module as part of the package so relative imports work.
if __name__ == "__main__" and not __package__:
    import runpy as _runpy, sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))   # repo root
    _runpy.run_module("finance_suite.consolidation.main", run_name="__main__", alter_sys=True)
    raise SystemExit(0)


from .config import LOG_FILE
from .ui_main import MainWindow

def setup_logging():
    """Capped rotating log (2 MB x 3 backups) via the shared suite setup.
    Skipped when the Finance Suite shell has already configured logging."""
    from ..core import logsetup
    if logsetup.is_configured():
        return
    logsetup.configure_app(LOG_FILE)


def main():
    import multiprocessing
    multiprocessing.freeze_support()

    setup_logging()
    logger = logging.getLogger("consolidation")
    logger.info("Launching Consolidation...")

    # Enable High-DPI scaling
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName("Consolidation")
    app.setOrganizationName("FinanceConsolidation")

    # One copy at a time (also excludes the Finance Suite's Consolidation tab)
    from ..core import single_instance
    if not single_instance.acquire_or_explain(["consolidation"], "Consolidation"):
        sys.exit(1)

    window = MainWindow()
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
