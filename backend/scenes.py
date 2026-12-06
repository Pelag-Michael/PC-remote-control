"""One-tap automation scenes combining audio, display, power, and timers."""

from __future__ import annotations

from typing import Any

from backend import audio, power, timer

SCENES: list[dict[str, str]] = [
    {
        "id": "bedtime",
        "name": "Bedtime",
        "description": "Mute audio, turn display off, and schedule Sleep in 30 min.",
    },
    {
        "id": "focus",
        "name": "Focus Mode",
        "description": "Unmute audio at 25% and cancel pending sleep/mute timers.",
    },
    {
        "id": "chill",
        "name": "Media / Chill",
        "description": "Unmute audio at 60% for music or video playback.",
    },
    {
        "id": "leave_desk",
        "name": "Leave Desk",
        "description": "Pause active media and lock the Windows workstation.",
    },
]


def list_scenes() -> list[dict[str, str]]:
    """Return available one-tap scenes."""
    return list(SCENES)


def run_scene(scene_id: str) -> dict[str, Any]:
    """Execute a predefined one-tap scene."""
    if scene_id == "bedtime":
        audio.set_master_audio(muted=True)
        power.execute_power_action("screen_off")
        timer.schedule_timer(
            "sleep",
            30,
            lambda act: power.execute_power_action("sleep") if act == "sleep" else None,
        )
        return {"status": "ok", "message": "Bedtime scene active: muted, screen off, sleep in 30m."}

    if scene_id == "focus":
        timer.cancel_timer()
        audio.set_master_audio(volume=25, muted=False)
        return {"status": "ok", "message": "Focus scene active: volume 25%, timers cleared."}

    if scene_id == "chill":
        audio.set_master_audio(volume=60, muted=False)
        return {"status": "ok", "message": "Media / Chill scene active: volume 60%."}

    if scene_id == "leave_desk":
        audio.send_media_key("play_pause")
        power.execute_power_action("lock")
        return {"status": "ok", "message": "Leave Desk scene active: media toggled, PC locked."}

    raise LookupError(f"Scene '{scene_id}' not found.")
