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

from .config import LOG_FILE
from .ui_main import MainWindow

def setup_logging():
    handlers = [logging.FileHandler(LOG_FILE, encoding="utf-8")]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] (%(name)s) %(message)s",
        handlers=handlers,
    )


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

    window = MainWindow()
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
