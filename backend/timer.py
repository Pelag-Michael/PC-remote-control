"""Thread-safe countdown timer for audio and power actions."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Literal

TimerAction = Literal["mute", "pause", "screen_off", "sleep"]

_lock = threading.Lock()
_active_timer: threading.Timer | None = None
_active_meta: dict[str, Any] | None = None


def schedule_timer(
    action: TimerAction,
    minutes: int,
    executor: Callable[[TimerAction], None],
) -> dict[str, Any]:
    """Schedule or replace the single active countdown timer."""
    global _active_timer, _active_meta
    if minutes < 1 or minutes > 720:
        raise ValueError("Timer duration must be between 1 and 720 minutes.")

    delay_sec = minutes * 60
    fire_at = time.time() + delay_sec

    def _run() -> None:
        global _active_timer, _active_meta
        with _lock:
            _active_timer = None
            _active_meta = None
        try:
            executor(action)
        except Exception:
            pass

    with _lock:
        if _active_timer is not None:
            _active_timer.cancel()
        t = threading.Timer(delay_sec, _run)
        t.daemon = True
        t.start()
        _active_timer = t
        _active_meta = {
            "active": True,
            "action": action,
            "minutes": minutes,
            "fire_at": fire_at,
        }

    return get_timer_status()


def get_timer_status() -> dict[str, Any]:
    """Return active timer status and remaining seconds."""
    with _lock:
        if _active_meta is None:
            return {"active": False, "action": None, "remaining_seconds": 0}
        rem = max(0, int(round(_active_meta["fire_at"] - time.time())))
        if rem == 0 and _active_timer is None:
            return {"active": False, "action": None, "remaining_seconds": 0}
        return {
            "active": True,
            "action": _active_meta["action"],
            "minutes": _active_meta["minutes"],
            "remaining_seconds": rem,
        }


def cancel_timer() -> dict[str, Any]:
    """Cancel any active countdown timer."""
    global _active_timer, _active_meta
    with _lock:
        if _active_timer is not None:
            _active_timer.cancel()
        _active_timer = None
        _active_meta = None
    return {"active": False, "action": None, "remaining_seconds": 0}
