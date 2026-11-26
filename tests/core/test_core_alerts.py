"""Shared alert stream: one alert plays at a time, process-wide."""

import threading

import pytest

from finance_suite.core import alerts


@pytest.fixture
def silent(monkeypatch):
    beeps = []
    monkeypatch.setattr(alerts, "_play_single_beep", lambda freq, ms=0: beeps.append(freq))
    yield beeps
    alerts.stop_parking_alert()


def _alert_threads():
    return [t for t in threading.enumerate() if getattr(t, "_target", None) is alerts._alert_loop]


def test_new_alert_replaces_the_playing_one(silent):
    alerts.start_parking_alert(0.5)
    first = alerts._alert_thread
    alerts.start_parking_alert(3.0)            # e.g. a second screener fires
    assert not first.is_alive()
    assert len([t for t in _alert_threads() if t.is_alive()]) == 1


def test_stop_silences_everything(silent):
    alerts.start_parking_alert(1.0)
    alerts.stop_parking_alert()
    assert alerts._alert_thread is None
    assert not [t for t in _alert_threads() if t.is_alive()]


def test_5yearhigh_uses_the_shared_module():
    from finance_suite.five_year_high import main
    assert main.start_parking_alert is alerts.start_parking_alert
    assert main.stop_parking_alert is alerts.stop_parking_alert


def test_beep_settings_unchanged():
    assert (alerts.BEEP_BASE_FREQ, alerts.BEEP_MAX_FREQ, alerts.BEEP_BASE_INTERVAL,
            alerts.BEEP_MIN_INTERVAL, alerts.BEEP_DURATION_MS) == (800, 2400, 1.0, 0.08, 120)
