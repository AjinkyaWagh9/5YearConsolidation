"""Single-instance locks: real cross-process behaviour, including crashed owners."""

import subprocess
import sys
import textwrap
import time

import pytest

from finance_suite.core import single_instance
from finance_suite.core.single_instance import AlreadyRunning, acquire

REPO = __import__("pathlib").Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _release():
    yield
    single_instance.release_all()


def _child(lock_dir, name, then):
    """Start a separate process that takes `name`, then sleeps or crashes."""
    code = textwrap.dedent(f"""
        import os, sys, time
        sys.path.insert(0, {str(REPO)!r})
        from finance_suite.core.single_instance import acquire
        acquire([{name!r}], lock_dir={str(lock_dir)!r})
        print("LOCKED", flush=True)
        if {then!r} == "crash":
            os._exit(9)              # no cleanup: the lock file stays behind
        time.sleep(30)
    """)
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "LOCKED"
    return p


def test_second_copy_is_refused_while_the_first_runs(tmp_path):
    p = _child(tmp_path, "5yearhigh", "sleep")
    try:
        with pytest.raises(AlreadyRunning) as e:
            acquire(["5yearhigh"], lock_dir=tmp_path)
        assert e.value.name == "5yearhigh"
    finally:
        p.kill(); p.wait()


def test_lock_from_a_crashed_process_is_taken_over(tmp_path):
    p = _child(tmp_path, "consolidation", "crash")
    p.wait()
    assert (tmp_path / "consolidation.lock").exists(), "crash left the lock file behind"
    acquire(["consolidation"], lock_dir=tmp_path)            # must not raise


def test_lock_is_freed_when_the_owner_exits_normally(tmp_path):
    p = _child(tmp_path, "5yearhigh", "sleep")
    p.kill(); p.wait()
    acquire(["5yearhigh"], lock_dir=tmp_path)


def test_suite_takes_all_or_nothing(tmp_path):
    p = _child(tmp_path, "consolidation", "sleep")           # standalone Consolidation open
    try:
        with pytest.raises(AlreadyRunning):
            acquire(["5yearhigh", "consolidation"], lock_dir=tmp_path)
        assert "5yearhigh" not in single_instance._held, "must not keep a partial lock"
    finally:
        p.kill(); p.wait()
    acquire(["5yearhigh", "consolidation"], lock_dir=tmp_path)


def test_the_two_standalone_apps_can_run_side_by_side(tmp_path):
    p = _child(tmp_path, "5yearhigh", "sleep")
    try:
        acquire(["consolidation"], lock_dir=tmp_path)        # different databases: allowed
    finally:
        p.kill(); p.wait()
