"""Windows audio volume, output device switching, app mixer, and media controls."""

from __future__ import annotations

import ctypes
from contextlib import contextmanager
from ctypes import HRESULT, POINTER, cast
from ctypes.wintypes import LPCWSTR, UINT
from typing import Any, Iterator, Literal

import comtypes
from comtypes import CLSCTX_ALL, COMMETHOD, GUID, IUnknown
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

MediaAction = Literal["play_pause", "next", "prev"]

MEDIA_VIRTUAL_KEYS: dict[MediaAction, int] = {
    "play_pause": 0xB3,  # VK_MEDIA_PLAY_PAUSE
    "next": 0xB0,        # VK_MEDIA_NEXT_TRACK
    "prev": 0xB1,        # VK_MEDIA_PREV_TRACK
}

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

CLSID_POLICY_CONFIG_CLIENT = GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}")


class IPolicyConfig(IUnknown):
    """Undocumented Windows Core Audio COM interface for switching default device."""

    _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetMixFormat", (["in"], LPCWSTR, "pwstrId")),
        COMMETHOD([], HRESULT, "GetDeviceFormat", (["in"], LPCWSTR, "pwstrId")),
        COMMETHOD([], HRESULT, "ResetDeviceFormat", (["in"], LPCWSTR, "pwstrId")),
        COMMETHOD([], HRESULT, "SetDeviceFormat", (["in"], LPCWSTR, "pwstrId")),
        COMMETHOD([], HRESULT, "GetProcessingPeriod", (["in"], LPCWSTR, "pwstrId")),
        COMMETHOD([], HRESULT, "SetProcessingPeriod", (["in"], LPCWSTR, "pwstrId")),
        COMMETHOD([], HRESULT, "GetShareMode", (["in"], LPCWSTR, "pwstrId")),
        COMMETHOD([], HRESULT, "SetShareMode", (["in"], LPCWSTR, "pwstrId")),
        COMMETHOD([], HRESULT, "GetPropertyValue", (["in"], LPCWSTR, "pwstrId")),
        COMMETHOD([], HRESULT, "SetPropertyValue", (["in"], LPCWSTR, "pwstrId")),
        COMMETHOD(
            [],
            HRESULT,
            "SetDefaultEndpoint",
            (["in"], LPCWSTR, "wszDeviceId"),
            (["in"], UINT, "eRole"),
        ),
    ]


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


def _get_default_speaker_id() -> str | None:
    try:
        sp = AudioUtilities.GetSpeakers()
        return str(getattr(sp, "id", "") or "") or None
    except Exception:
        return None


def _session_name(session: Any) -> str:
    if session.Process is not None:
        try:
            return str(session.Process.name())
        except Exception:
            pass
    return "System Sounds"


def _list_output_devices_in_com() -> list[dict[str, Any]]:
    default_id = _get_default_speaker_id()
    devices: list[dict[str, Any]] = []
    try:
        all_devs = AudioUtilities.GetAllDevices()
    except Exception:
        return devices

    for dev in all_devs:
        dev_id = str(getattr(dev, "id", "") or "")
        # Windows MMDevice render (playback) endpoint IDs begin with {0.0.0.
        if not dev_id.startswith("{0.0.0."):
            continue
        state = str(getattr(dev, "state", ""))
        if "Active" not in state:
            continue
        name = str(getattr(dev, "FriendlyName", "") or "Audio Output")
        devices.append(
            {
                "id": dev_id,
                "name": name,
                "default": dev_id == default_id,
            }
        )
    devices.sort(key=lambda d: (not d["default"], d["name"].lower()))
    return devices


def get_audio_state() -> dict[str, Any]:
    """Return master volume, mute state, output devices, and active per-app sessions."""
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
                grouped_sessions[key]["muted"] = grouped_sessions[key]["muted"] and muted

        sessions = sorted(
            grouped_sessions.values(),
            key=lambda s: (s["name"] == "System Sounds", s["name"].lower()),
        )
        devices = _list_output_devices_in_com()

        return {
            "master": {
                "volume": max(0, min(100, master_vol)),
                "muted": master_muted,
            },
            "devices": devices,
            "sessions": sessions,
        }


def set_default_output_device(device_id: str) -> dict[str, Any]:
    """Switch the Windows default playback device (Console, Multimedia, Communications)."""
    clean_id = device_id.strip()
    if not clean_id:
        raise ValueError("Device ID is required.")

    with _com_context():
        devices = _list_output_devices_in_com()
        if not any(d["id"] == clean_id for d in devices):
            raise LookupError(f"Active playback device '{clean_id}' not found.")

        policy = comtypes.CoCreateInstance(
            CLSID_POLICY_CONFIG_CLIENT,
            interface=IPolicyConfig,
        )
        for role in (0, 1, 2):
            policy.SetDefaultEndpoint(clean_id, role)

    return get_audio_state()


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
