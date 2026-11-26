"""
Keep two copies of the same screener from running at once.

Two copies would mean two writers on the same database, a second Kite
WebSocket for the same API key, and (on Windows) failed log rotation because
the other process holds the log file open. Each screener takes a named lock
in the suite data folder:

    standalone 5YearHigh      -> "5yearhigh"
    standalone Consolidation  -> "consolidation"
    Finance Suite             -> both (for the tabs it opens)

so the suite and a standalone copy of either app exclude each other, while
the two standalone apps (separate databases) can still run side by side.

QLockFile records the owner's PID; a lock left behind by a crashed process
is detected as stale and taken over, so a crash never locks the user out.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, Iterable, Optional

from PySide6.QtCore import QLockFile

logger = logging.getLogger("finance_suite.core.single_instance")

_held: Dict[str, QLockFile] = {}      # kept for the process lifetime


class AlreadyRunning(RuntimeError):
    def __init__(self, name: str):
        super().__init__(name)
        self.name = name


def _lock_dir() -> Path:
    from .kite_auth import SUITE_DATA_DIR
    d = Path(SUITE_DATA_DIR) / "locks"
    d.mkdir(parents=True, exist_ok=True)
    return d


def acquire(names: Iterable[str], lock_dir: Optional[Path] = None) -> None:
    """Take every named lock or none. Raises AlreadyRunning(name) if one is held."""
    d = Path(lock_dir) if lock_dir else _lock_dir()
    taken = []
    for name in names:
        if name in _held:
            continue
        lock = QLockFile(str(d / f"{name}.lock"))
        lock.setStaleLockTime(0)          # never stale by age; only if the owner died
        if not lock.tryLock(0):
            for n in taken:                # all or nothing
                _held.pop(n).unlock()
            raise AlreadyRunning(name)
        _held[name] = lock
        taken.append(name)
    if taken:
        logger.info(f"Single-instance locks held: {', '.join(taken)}")


def release_all() -> None:
    for name in list(_held):
        _held.pop(name).unlock()


DISPLAY_NAMES = {"5yearhigh": "5YearHigh Pro", "consolidation": "Consolidation"}


def acquire_or_explain(names: Iterable[str], app_title: str) -> bool:
    """For GUI entry points: take the locks, or tell the user why not.
    Requires a QApplication to exist. Returns False if the app must exit."""
    try:
        acquire(names)
        return True
    except AlreadyRunning as e:
        from PySide6.QtWidgets import QMessageBox
        other = DISPLAY_NAMES.get(e.name, e.name)
        logger.warning(f"{app_title} not started: {other} is already running")
        QMessageBox.warning(
            None, f"{app_title} — already running",
            f"{other} is already open (on its own or inside the Finance Suite).\n\n"
            f"Running two copies at once would make both write to the same "
            f"database and open a second Kite connection.\n\n"
            f"Close the other window first, then start {app_title} again.")
        return False
