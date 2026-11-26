"""Tests never touch live data (see tools/isolate_data.py). Also loaded when
pytest is run from inside 5YearHigh/, where the repo-root conftest is not."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.isolate_data import isolate  # noqa: E402

isolate()
