"""
Finance Suite — Parking Sensor Alert System (shared)
=====================================================
One process-wide alert stream: start_parking_alert() always stops the alert
already playing first, so alerts from different screeners never overlap or
fight over the audio device. Any screener that adds audio must use this module.

Cross-platform audio alert with intensifying beeps.
macOS: generates a real tone using numpy + sounddevice (loud, frequency-accurate).
       Falls back to afplay system sound if numpy/sounddevice not available.
Windows: winsound.Beep (built-in, no deps needed).
Linux: beep command or paplay fallback.
"""

from __future__ import annotations

import math
import platform
import subprocess
import threading
import time
import logging
from typing import Optional

# ── Audio Alert Settings (moved from five_year_high/config.py) ──────────────
BEEP_BASE_FREQ       = 800                 # Hz — base frequency for beep
BEEP_MAX_FREQ        = 2400                # Hz — max frequency (intense alert)
BEEP_BASE_INTERVAL   = 1.0                 # Seconds between beeps at threshold
BEEP_MIN_INTERVAL    = 0.08                # Fastest beep interval (like parking)
BEEP_DURATION_MS     = 120                 # Duration of each beep in ms

logger = logging.getLogger("finance_suite.core.alerts")

_alert_thread: Optional[threading.Thread] = None
_alert_lock   = threading.Lock()
_alert_stop   = threading.Event()

# Try importing audio libs once at startup
_HAS_SOUNDDEVICE = False
try:
    import numpy as np

    # Suppress macOS CoreAudio / PortAudio stderr warnings
    # (PaMacCore AUHAL errors are harmless driver init noise on macOS Sonoma/Ventura)
    import os as _os, sys as _sys
    _stderr_lock = threading.Lock()
    with _stderr_lock:
        _devnull = _os.open(_os.devnull, _os.O_WRONLY)
        _old_stderr_fd = _os.dup(2)
        _os.dup2(_devnull, 2)
        try:
            import sounddevice as sd
            _HAS_SOUNDDEVICE = True
        finally:
            _os.dup2(_old_stderr_fd, 2)
            _os.close(_devnull)
            _os.close(_old_stderr_fd)

except ImportError:
    pass


# =============================================================================
# INTENSITY CURVE
# =============================================================================

def _intensity_from_excess(excess_pct: float) -> float:
    if excess_pct <= 0:
        return 0.0
    max_excess = 10.0
    return min(math.log(1 + excess_pct) / math.log(1 + max_excess), 1.0)


def _beep_params(excess_pct: float) -> tuple[int, float]:
    intensity = _intensity_from_excess(excess_pct)
    freq      = int(BEEP_BASE_FREQ + (BEEP_MAX_FREQ - BEEP_BASE_FREQ) * intensity)
    interval  = BEEP_BASE_INTERVAL * math.exp(
        -math.log(BEEP_BASE_INTERVAL / BEEP_MIN_INTERVAL) * intensity
    )
    return freq, interval


# =============================================================================
# SINGLE BEEP — platform-aware, loud
# =============================================================================

def _play_tone_numpy(freq: int, duration_ms: int, volume: float = 0.9):
    """
    Generate and play a pleasant 'chime' or 'sonar ping' using sounddevice.
    Uses harmonics and an exponential decay envelope so it doesn't sound
    like a harsh ICU machine beep.
    volume: 0.0 → 1.0
    """
    sr       = 44100
    samples  = int(sr * duration_ms / 1000)
    t        = np.linspace(0, duration_ms / 1000, samples, endpoint=False)
    
    # Mix fundamental + harmonics for a richer, bell-like tone
    wave = (
        1.00 * np.sin(2 * np.pi * freq * t) +
        0.50 * np.sin(2 * np.pi * (freq * 2) * t) +
        0.25 * np.sin(2 * np.pi * (freq * 3) * t) +
        0.12 * np.sin(2 * np.pi * (freq * 4.2) * t)
    )
    
    # Exponential decay envelope (sounds like a strike/chime fading out)
    # decay constant scales with the duration
    tau = max(0.01, (duration_ms / 1000) / 4)
    envelope = np.exp(-t / tau)
    
    # Short 10ms attack to eliminate speaker clicks/pops
    attack = int(sr * 0.01)
    if attack > 0 and len(envelope) > attack:
        envelope[:attack] *= np.linspace(0, 1, attack)
        
    wave = (wave * envelope).astype(np.float32)
    
    # Normalize and apply volume
    max_amp = np.max(np.abs(wave))
    if max_amp > 0:
        wave = wave / max_amp
    wave *= volume
    
    sd.play(wave, sr, blocking=True)


def _play_single_beep(freq: int = 1000, duration_ms: int = BEEP_DURATION_MS):
    """Play one beep. Uses sounddevice if available, with safe OS fallbacks."""
    sys_name = platform.system()
    try:
        if _HAS_SOUNDDEVICE:
            # Best quality — real tone at the right frequency, smooth decay
            _play_tone_numpy(freq, duration_ms, volume=0.92)
        elif sys_name == "Windows":
            import winsound
            f = max(37, min(32767, int(freq)))
            d = max(10, min(2000, int(duration_ms)))
            try:
                winsound.Beep(f, d)
            except Exception:
                try:
                    winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                except Exception:
                    pass
        elif sys_name == "Darwin":
            # Fallback: repeat afplay to make it audible
            for _ in range(3):
                subprocess.run(
                    ["afplay", "-v", "3",
                     "/System/Library/Sounds/Sosumi.aiff"],
                    stderr=subprocess.DEVNULL, timeout=2,
                )
        else:
            try:
                subprocess.run(
                    ["beep", "-f", str(freq), "-l", str(duration_ms)],
                    stderr=subprocess.DEVNULL, timeout=2,
                )
            except FileNotFoundError:
                subprocess.run(
                    ["paplay", "/usr/share/sounds/freedesktop/stereo/complete.oga"],
                    stderr=subprocess.DEVNULL, timeout=2,
                )
    except Exception as e:
        logger.debug(f"Beep failed: {e}")


# =============================================================================
# ALERT LOOP
# =============================================================================

def _alert_loop(excess_pct: float, stop_event: threading.Event):
    while not stop_event.is_set():
        freq, interval = _beep_params(excess_pct)
        _play_single_beep(freq, BEEP_DURATION_MS)
        stop_event.wait(interval)


def start_parking_alert(excess_pct: float):
    global _alert_thread
    stop_parking_alert()
    with _alert_lock:
        _alert_stop.clear()
        _alert_thread = threading.Thread(
            target=_alert_loop,
            args=(max(0, excess_pct), _alert_stop),
            daemon=True,
        )
        _alert_thread.start()
    logger.info(f"Parking alert started: excess={excess_pct:.2f}%")


def stop_parking_alert():
    global _alert_thread
    with _alert_lock:
        _alert_stop.set()
        if _alert_thread and _alert_thread.is_alive():
            _alert_thread.join(timeout=2)
        _alert_thread = None


def play_simple_beep(count: int = 3):
    def _do():
        for _ in range(count):
            _play_single_beep(1000, 200)
            time.sleep(0.1)
    threading.Thread(target=_do, daemon=True).start()


def intensity_description(excess_pct: float) -> str:
    intensity = _intensity_from_excess(excess_pct)
    freq, interval = _beep_params(excess_pct)
    if intensity <= 0:
        return f"AT HIGH — {interval:.1f}s @ {freq}Hz"
    elif intensity < 0.3:
        return f"MILD — {interval:.2f}s @ {freq}Hz"
    elif intensity < 0.6:
        return f"MODERATE — {interval:.2f}s @ {freq}Hz"
    elif intensity < 0.85:
        return f"HIGH — {interval:.2f}s @ {freq}Hz"
    else:
        return f"MAXIMUM — {interval:.2f}s @ {freq}Hz"