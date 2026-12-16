"""Zero-permission OS-native repeating alert chime for human-in-the-loop verification."""

from __future__ import annotations

import os
import subprocess
import sys
import threading


def _is_alarm_disabled() -> bool:
    if "PYTEST_CURRENT_TEST" in os.environ:
        return True
    return os.getenv("USAPI_ALARM_ENABLED", "true").strip().lower() in ("0", "false", "no", "off")


def _play_chime_once() -> None:
    """Play a gentle two-tone alert chime using OS built-in audio without browser permissions."""
    try:
        if sys.platform == "win32":
            import winsound

            winsound.Beep(880, 130)
            winsound.Beep(1046, 150)
        elif sys.platform == "darwin":
            subprocess.Popen(
                ["afplay", "/System/Library/Sounds/Ping.aiff"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            sys.stdout.write("\a")
            sys.stdout.flush()
    except Exception:
        pass


class AlarmManager:
    """Manages repeating verification alarms that stop immediately on user interaction."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stops: dict[str, threading.Event] = {}

    def start(self, token: str, interval_seconds: float = 2.5, max_duration_seconds: float = 60.0) -> None:
        """Start a repeating gentle chime for `token` until `stop(token)` or timeout."""
        if _is_alarm_disabled():
            return
        with self._lock:
            existing = self._stops.pop(token, None)
            if existing is not None:
                existing.set()
            stop_ev = threading.Event()
            self._stops[token] = stop_ev

        def _loop() -> None:
            elapsed = 0.0
            while not stop_ev.is_set() and elapsed < max_duration_seconds:
                _play_chime_once()
                if stop_ev.wait(interval_seconds):
                    break
                elapsed += interval_seconds
            with self._lock:
                if self._stops.get(token) is stop_ev:
                    self._stops.pop(token, None)

        t = threading.Thread(target=_loop, name=f"usapi-alarm-{token[:8]}", daemon=True)
        t.start()

    def stop(self, token: str) -> None:
        """Silence the alarm for `token` immediately (e.g., on first user click/type/Done)."""
        with self._lock:
            ev = self._stops.pop(token, None)
        if ev is not None:
            ev.set()

    def stop_all(self) -> None:
        """Silence all active verification alarms."""
        with self._lock:
            events = list(self._stops.values())
            self._stops.clear()
        for ev in events:
            ev.set()

    def is_active(self, token: str) -> bool:
        with self._lock:
            ev = self._stops.get(token)
            return ev is not None and not ev.is_set()


alarm_manager = AlarmManager()
