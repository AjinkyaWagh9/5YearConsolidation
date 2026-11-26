"""
One logging setup for the whole suite: every file capped, noise trimmed,
repeated errors collapsed, and each app's lines kept in its own log.

Caps (worst case on disk):
* app logs (5yearhigh.log, screener.log): MAX_BYTES x (1 + BACKUPS) = 8 MB each,
  rotated while running (5yearhigh.log -> .1 -> .2 -> .3, oldest deleted).
* crash.txt / faulthandler.log: these are appended to directly (they must
  work even when logging is dead), so cap_file() trims them at startup:
  over CRASH_CAP_BYTES the file moves to <name>.1 (one old copy kept).

Standalone app      -> configure_app(log_file): everything to that file.
Finance Suite shell -> configure_suite(fyh_log, con_log):
    5yearhigh.log : everything except consolidation.*
    screener.log  : consolidation.* plus finance_suite.* (shared core/shell)
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

FORMAT = "%(asctime)s [%(name)s] %(levelname)s: %(message)s"
MAX_BYTES = 2_000_000
BACKUPS = 3
CRASH_CAP_BYTES = 1_000_000
REPEAT_WINDOW_S = 300

# Third-party loggers that are chatty at INFO (httpx logs every HTTP request).
QUIET_LOGGERS = {
    "httpx": logging.WARNING,
    "httpcore": logging.WARNING,
    "urllib3": logging.WARNING,
    "peewee": logging.WARNING,
    "matplotlib": logging.WARNING,
    "PIL": logging.WARNING,
    "asyncio": logging.WARNING,
    "yfinance": logging.CRITICAL,
}

_MARK = "_finance_suite_logging"   # set on the root logger once configured


class NameFilter(logging.Filter):
    """Pass records whose logger name is (or is under) one of `include`, and
    not under any of `exclude`. Empty include = everything."""

    def __init__(self, include: Sequence[str] = (), exclude: Sequence[str] = ()):
        super().__init__()
        self.include, self.exclude = tuple(include), tuple(exclude)

    @staticmethod
    def _under(name: str, prefixes) -> bool:
        return any(name == p or name.startswith(p + ".") for p in prefixes)

    def filter(self, record):
        if self.exclude and self._under(record.name, self.exclude):
            return False
        return not self.include or self._under(record.name, self.include)


class RepeatFilter(logging.Filter):
    """
    Collapse identical WARNING+ messages from the same logger within `window`
    seconds: the first is logged, later ones are counted, and the next one
    after the window carries "(+N identical suppressed ...)".

    One instance is shared by all handlers; the decision is cached on the
    record so every handler agrees and the note is appended only once.
    """

    def __init__(self, window: float = REPEAT_WINDOW_S, min_level: int = logging.WARNING,
                 clock=time.monotonic):
        super().__init__()
        self.window, self.min_level, self._clock = window, min_level, clock
        self._lock = threading.Lock()
        self._seen = {}          # key -> [first_logged_at, suppressed_count]

    def filter(self, record):
        cached = getattr(record, "_suite_repeat_ok", None)
        if cached is not None:
            return cached
        ok = self._decide(record)
        record._suite_repeat_ok = ok
        return ok

    def _decide(self, record) -> bool:
        if record.levelno < self.min_level:
            return True
        try:
            text = record.getMessage()
        except Exception:
            return True
        key = (record.name, record.levelno, text)
        now = self._clock()
        with self._lock:
            entry = self._seen.get(key)
            if entry is not None and now - entry[0] < self.window:
                entry[1] += 1
                return False
            suppressed = entry[1] if entry else 0
            self._seen[key] = [now, 0]
            if len(self._seen) > 2000:     # bound memory: drop stale keys
                cutoff = now - self.window
                self._seen = {k: v for k, v in self._seen.items() if v[0] >= cutoff}
        if suppressed:
            note = (f"  (+{suppressed} identical message{'s' if suppressed != 1 else ''} "
                    f"suppressed in the previous {int(self.window // 60)} min)")
            record.msg = f"{record.msg}{note}" if not record.args else record.msg + note.replace("%", "%%")
        return True


def cap_file(path, max_bytes: int = CRASH_CAP_BYTES) -> bool:
    """If `path` is over max_bytes, move it to <path>.1 (replacing any older
    copy). Returns True if it was rotated. Never raises."""
    try:
        p = Path(path)
        if p.exists() and p.stat().st_size > max_bytes:
            os.replace(p, p.with_name(p.name + ".1"))
            return True
    except OSError:
        pass
    return False


def is_configured() -> bool:
    return getattr(logging.getLogger(), _MARK, None) is not None


def _file_handler(path, fmt, filters, max_bytes, backups) -> logging.Handler:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    h = RotatingFileHandler(str(path), maxBytes=max_bytes, backupCount=backups,
                            encoding="utf-8", delay=True)
    h.setFormatter(fmt)
    for f in filters:
        h.addFilter(f)
    return h


def _configure(targets: Iterable[Tuple[object, Sequence[logging.Filter]]], mode: str,
               console: Optional[bool], max_bytes: int, backups: int) -> List[Tuple[object, Exception]]:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter(FORMAT)
    repeat = RepeatFilter()
    failures = []
    for path, filters in targets:
        try:
            root.addHandler(_file_handler(path, fmt, [*filters, repeat], max_bytes, backups))
        except Exception as e:   # never let logging setup crash startup
            failures.append((path, e))
    # Console only when a real stream exists (a windowed .exe has none).
    if console is None:
        console = sys.stderr is not None
    if console and sys.stderr is not None:
        ch = logging.StreamHandler()
        ch.setFormatter(fmt)
        ch.addFilter(repeat)
        root.addHandler(ch)
    for name, level in QUIET_LOGGERS.items():
        logging.getLogger(name).setLevel(level)
    setattr(root, _MARK, mode)
    return failures


def configure_app(log_file, console: Optional[bool] = None,
                  max_bytes: int = MAX_BYTES, backups: int = BACKUPS):
    """Standalone app: everything to one capped file. Returns [(path, error)]."""
    return _configure([(log_file, [])], "app", console, max_bytes, backups)


def configure_suite(fyh_log, con_log, console: Optional[bool] = None,
                    max_bytes: int = MAX_BYTES, backups: int = BACKUPS):
    """Finance Suite: route each app's lines to its own capped file."""
    return _configure([
        (fyh_log, [NameFilter(exclude=("consolidation",))]),
        (con_log, [NameFilter(include=("consolidation", "finance_suite"))]),
    ], "suite", console, max_bytes, backups)
