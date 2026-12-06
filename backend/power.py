"""Windows power and display actions."""

from __future__ import annotations

import ctypes
import subprocess
import sys
from typing import Literal

PowerAction = Literal[
    "shutdown",
    "restart",
    "cancel_shutdown",
    "sleep",
    "lock",
    "screen_off",
]

HWND_BROADCAST = 0xFFFF
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170
MONITOR_OFF = 2


def execute_power_action(action: PowerAction, allow_shutdown: bool = True) -> dict[str, str]:
    """Execute a Windows power or display control action."""
    if sys.platform != "win32":
        raise RuntimeError("Power actions are only supported on Windows.")

    if action in ("shutdown", "restart") and not allow_shutdown:
        raise PermissionError("Shutdown and restart are disabled in config.json.")

    if action == "shutdown":
        subprocess.run(["shutdown", "/s", "/t", "3"], check=True)
        return {"status": "ok", "message": "PC will shut down in 3 seconds."}

    if action == "restart":
        subprocess.run(["shutdown", "/r", "/t", "3"], check=True)
        return {"status": "ok", "message": "PC will restart in 3 seconds."}

    if action == "cancel_shutdown":
        result = subprocess.run(["shutdown", "/a"], capture_output=True, text=True)
        if result.returncode != 0:
            return {"status": "ok", "message": "No pending shutdown to cancel."}
        return {"status": "ok", "message": "Pending shutdown/restart cancelled."}

    if action == "sleep":
        # SetSuspendState(Hibernate=False, ForceCritical=False, DisableWakeEvent=False)
        ctypes.windll.powrprof.SetSuspendState(0, 0, 0)
        return {"status": "ok", "message": "Sleep command sent."}

    if action == "lock":
        ok = ctypes.windll.user32.LockWorkStation()
        if not ok:
            raise RuntimeError("Failed to lock workstation.")
        return {"status": "ok", "message": "Workstation locked."}

    if action == "screen_off":
        ctypes.windll.user32.PostMessageW(
            HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, MONITOR_OFF
        )
        return {"status": "ok", "message": "Monitor turned off."}

    raise ValueError(f"Unsupported power action: {action}")
