"""Shared Kite auth: one token file serving both apps, with legacy fallbacks."""

import json
import time

import pytest

from finance_suite.core import kite_auth

TODAY = time.strftime("%Y-%m-%d")


def _write(path, token, date=TODAY, ts=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"access_token": token, "date": date,
                                "timestamp": time.time() if ts is None else ts}))


@pytest.fixture
def files(tmp_path):
    return tmp_path / "suite" / "access_token.json", tmp_path / "fyh" / "access_token.json", \
        tmp_path / "con" / "access_token.json"


def test_no_files_means_no_token(files):
    shared, fyh, con = files
    assert kite_auth.load_access_token([fyh, con], token_file=shared) is None


def test_shared_token_today_is_used(files):
    shared, fyh, con = files
    _write(shared, "SHARED")
    assert kite_auth.load_access_token([fyh, con], token_file=shared) == "SHARED"


def test_stale_shared_falls_back_to_todays_legacy(files):
    shared, fyh, con = files
    _write(shared, "OLD", date="2000-01-01")
    _write(con, "LEGACY_TODAY")
    assert kite_auth.load_access_token([con], token_file=shared) == "LEGACY_TODAY"


@pytest.mark.parametrize("newer", ["shared", "legacy"])
def test_newest_todays_token_wins(files, newer):
    shared, fyh, _ = files
    _write(shared, "SHARED", ts=200 if newer == "shared" else 100)
    _write(fyh, "LEGACY", ts=200 if newer == "legacy" else 100)
    expected = "SHARED" if newer == "shared" else "LEGACY"
    assert kite_auth.load_access_token([fyh], token_file=shared) == expected


def test_only_stale_tokens_means_none(files):
    shared, fyh, _ = files
    _write(shared, "A", date="2000-01-01")
    _write(fyh, "B", date="2000-01-02")
    assert kite_auth.load_access_token([fyh], token_file=shared) is None


def test_corrupt_or_empty_files_are_ignored(files):
    shared, fyh, con = files
    shared.parent.mkdir(parents=True)
    shared.write_text("{not json")
    _write(fyh, "")                      # empty token
    _write(con, "GOOD")
    assert kite_auth.load_access_token([fyh, con], token_file=shared) == "GOOD"


def test_save_writes_shared_and_mirrors_identically(files):
    shared, fyh, con = files
    kite_auth.save_access_token("NEW", mirror_files=[fyh, con], token_file=shared)
    payloads = [json.loads(p.read_text()) for p in (shared, fyh, con)]
    assert payloads[0]["access_token"] == "NEW" and payloads[0]["date"] == TODAY
    assert payloads[0] == payloads[1] == payloads[2]
    assert not list(shared.parent.glob("*.tmp")), "atomic write left a temp file behind"
    # each app's own load path now sees it
    assert kite_auth.load_access_token([fyh], token_file=shared) == "NEW"


def test_login_in_one_app_is_seen_by_the_other(files):
    shared, fyh, con = files
    _write(con, "CONSOL_YESTERDAY", date="2000-01-01")
    kite_auth.save_access_token("FROM_5YH", mirror_files=[fyh], token_file=shared)
    # Consolidation's own legacy file is stale, but the shared file serves it
    assert kite_auth.load_access_token([con], token_file=shared) == "FROM_5YH"


def test_mirror_failure_does_not_lose_the_shared_save(files, tmp_path):
    shared, _, _ = files
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, so a mirror path beneath it cannot be created")
    kite_auth.save_access_token("SAFE", mirror_files=[blocker / "x" / "access_token.json"],
                                token_file=shared)
    assert kite_auth.load_access_token(token_file=shared) == "SAFE"


@pytest.mark.parametrize("key,secret,ok", [
    ("realkey", "realsecret", True),
    ("your_api_key_here", "realsecret", False),
    ("realkey", "your_api_secret_here", False),
    ("", "realsecret", False),
])
def test_is_configured(monkeypatch, key, secret, ok):
    monkeypatch.setattr(kite_auth, "KITE_API_KEY", key)
    monkeypatch.setattr(kite_auth, "KITE_API_SECRET", secret)
    assert kite_auth.is_configured() is ok


def test_apps_reexport_the_shared_credentials():
    from finance_suite.five_year_high import config as fyh
    from finance_suite.consolidation import config as con
    assert fyh.KITE_API_KEY == con.KITE_API_KEY == kite_auth.KITE_API_KEY
    assert fyh.is_configured is con.is_configured is kite_auth.is_configured
