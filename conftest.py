"""Repo-wide pytest setup: tests never touch live data (see tools/isolate_data.py)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tools.isolate_data import isolate  # noqa: E402

isolate()
