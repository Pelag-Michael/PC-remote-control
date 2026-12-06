"""Windows audio volume, app mixer, and media key controls."""

from __future__ import annotations

import ctypes
from contextlib import contextmanager
from ctypes import POINTER, cast
from typing import Any, Iterator, Literal

import comtypes
from comtypes import CLSCTX_ALL
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

MediaAction = Literal["play_pause", "next", "prev"]

MEDIA_VIRTUAL_KEYS: dict[MediaAction, int] = {
    "play_pause": 0xB3,  # VK_MEDIA_PLAY_PAUSE
    "next": 0xB0,        # VK_MEDIA_NEXT_TRACK
    "prev": 0xB1,        # VK_MEDIA_PREV_TRACK
}

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002


@contextmanager
def _com_context() -> Iterator[None]:
    """Initialize COM for the current worker thread and always uninitialize."""
    comtypes.CoInitialize()
    try:
        yield
    finally:
        comtypes.CoUninitialize()


def _get_endpoint_volume():
    device = AudioUtilities.GetSpeakers()
    if hasattr(device, "EndpointVolume"):
        return device.EndpointVolume
    interface = device.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(interface, POINTER(IAudioEndpointVolume))


def _session_name(session: Any) -> str:
    if session.Process is not None:
        try:
            return str(session.Process.name())
        except Exception:
            pass
    return "System Sounds"


def get_audio_state() -> dict[str, Any]:
    """Return master volume, mute state, and active per-app audio sessions."""
    with _com_context():
        ev = _get_endpoint_volume()
        master_vol = round(float(ev.GetMasterVolumeLevelScalar()) * 100)
        master_muted = bool(ev.GetMute())

        grouped_sessions: dict[str, dict[str, Any]] = {}
        for session in AudioUtilities.GetAllSessions():
            name = _session_name(session)
            sav = session.SimpleAudioVolume
            vol = round(float(sav.GetMasterVolume()) * 100)
            muted = bool(sav.GetMute())
            key = name.lower()
            if key not in grouped_sessions:
                grouped_sessions[key] = {
                    "name": name,
                    "volume": vol,
                    "muted": muted,
                }
            else:
                # Reflect unmuted if any session of the app is unmuted.
                grouped_sessions[key]["muted"] = grouped_sessions[key]["muted"] and muted

        sessions = sorted(
            grouped_sessions.values(),
            key=lambda s: (s["name"] == "System Sounds", s["name"].lower()),
        )

        return {
            "master": {
                "volume": max(0, min(100, master_vol)),
                "muted": master_muted,
            },
            "sessions": sessions,
        }


def set_master_audio(volume: int | None = None, muted: bool | None = None) -> dict[str, Any]:
    """Set master volume (0-100) and/or mute state."""
    with _com_context():
        ev = _get_endpoint_volume()
        if volume is not None:
            clamped = max(0, min(100, int(volume)))
            ev.SetMasterVolumeLevelScalar(clamped / 100.0, None)
        if muted is not None:
            ev.SetMute(1 if muted else 0, None)
    return get_audio_state()


def set_app_audio(name: str, volume: int | None = None, muted: bool | None = None) -> dict[str, Any]:
    """Set volume (0-100) and/or mute state for all audio sessions matching app name."""
    target = name.strip().lower()
    if not target:
        raise ValueError("App name is required.")

    matched = 0
    with _com_context():
        for session in AudioUtilities.GetAllSessions():
            if _session_name(session).lower() != target:
                continue
            matched += 1
            sav = session.SimpleAudioVolume
            if volume is not None:
                clamped = max(0, min(100, int(volume)))
                sav.SetMasterVolume(clamped / 100.0, None)
            if muted is not None:
                sav.SetMute(1 if muted else 0, None)

    if matched == 0:
        raise LookupError(f"Audio session '{name}' not found.")

    return get_audio_state()


def send_media_key(action: MediaAction) -> dict[str, str]:
    """Simulate a Windows media hardware key press."""
    vk = MEDIA_VIRTUAL_KEYS.get(action)
    if vk is None:
        raise ValueError(f"Unsupported media action: {action}")

    user32 = ctypes.windll.user32
    user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY, 0)
    user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
    return {"status": "ok", "message": f"Sent media key: {action}"}
