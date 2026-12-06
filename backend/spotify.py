"""Zero-setup local Spotify controller (process detection, Now Playing, offline prefs, URI library)."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

import psutil

LOCAL_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "RemotePCControl"
SPOTIFY_LIB_FILE = LOCAL_DIR / "spotify.json"

BUILTIN_LIBRARY: list[dict[str, Any]] = [
    {"id": "builtin_liked", "name": "Liked Songs", "uri": "spotify:collection:tracks", "builtin": True},
    {"id": "builtin_home", "name": "Home", "uri": "spotify:home", "builtin": True},
    {"id": "builtin_search", "name": "Search", "uri": "spotify:search", "builtin": True},
]

_IDLE_TITLES = {"spotify", "spotify free", "spotify premium", "anglehiddenwindow", "gdi+ window"}
_SPOTIFY_URL_RE = re.compile(
    r"^https?://open\.spotify\.com/(?:intl-[a-z-]+/)?(playlist|album|track|artist|show|episode)/([A-Za-z0-9]+)",
    re.IGNORECASE,
)
_SPOTIFY_URI_RE = re.compile(
    r"^spotify:(playlist|album|track|artist|show|episode):([A-Za-z0-9]+)$",
    re.IGNORECASE,
)
_BUILTIN_URIS = {"spotify:collection:tracks", "spotify:home", "spotify:search"}


def _spotify_pids() -> set[int]:
    pids: set[int] = set()
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            if (proc.info.get("name") or "").lower() == "spotify.exe":
                pids.add(int(proc.info["pid"]))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return pids


def is_spotify_running() -> bool:
    """Return True if any spotify.exe process is currently active."""
    return len(_spotify_pids()) > 0


def get_now_playing() -> str | None:
    """Read current 'Artist - Track' from visible Spotify desktop window title."""
    if sys.platform != "win32":
        return None
    pids = _spotify_pids()
    if not pids:
        return None

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found_titles: list[str] = []

    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in pids:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title and title.lower() not in _IDLE_TITLES:
            found_titles.append(title)
        return True

    user32.EnumWindows(enum_proc_type(_callback), 0)
    for t in found_titles:
        if " - " in t:
            return t
    return found_titles[0] if found_titles else None


def _spotify_base_dirs() -> list[Path]:
    dirs: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        classic = Path(appdata) / "Spotify"
        if classic.exists():
            dirs.append(classic)
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        pkg_root = Path(local_app) / "Packages"
        if pkg_root.exists():
            for pkg in pkg_root.glob("SpotifyAB.SpotifyMusic_*"):
                candidate = pkg / "LocalState" / "Spotify"
                if candidate.exists():
                    dirs.append(candidate)
    return dirs


def find_user_prefs_file(base_dirs: list[Path] | None = None) -> Path | None:
    """Locate the active Spotify user profile prefs file (classic or MS Store)."""
    bases = base_dirs if base_dirs is not None else _spotify_base_dirs()
    candidates: list[Path] = []

    for base in bases:
        top_prefs = base / "prefs"
        if top_prefs.exists():
            try:
                for line in top_prefs.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.startswith("autologin.canonical_username="):
                        uname = line.split("=", 1)[1].strip().strip('"')
                        if uname:
                            preferred = base / "Users" / f"{uname}-user" / "prefs"
                            if preferred.exists():
                                return preferred
            except OSError:
                pass
        users_dir = base / "Users"
        if users_dir.exists():
            for p in users_dir.glob("*-user/prefs"):
                if p.is_file():
                    candidates.append(p)

    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _top_prefs_for(prefs_path: Path | None) -> Path | None:
    """Return top-level Spotify/prefs sibling when prefs_path is under Users/<id>-user/prefs."""
    if prefs_path is None:
        return None
    try:
        if prefs_path.parent.parent.name.lower() == "users":
            top = prefs_path.parent.parent.parent / "prefs"
            if top.exists() and top.is_file():
                return top
    except OSError:
        pass
    return None


def _read_pref_bool(prefs_path: Path, keys: tuple[str, ...]) -> bool | None:
    if not prefs_path.exists():
        return None
    try:
        for line in prefs_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            for key in keys:
                prefix = f"{key}="
                if stripped.startswith(prefix):
                    return stripped.split("=", 1)[1].strip().lower() == "true"
    except OSError:
        pass
    return None


def _write_pref_bool(prefs_path: Path, key: str, enabled: bool) -> None:
    target_line = f"{key}={'true' if enabled else 'false'}"
    existing = ""
    if prefs_path.exists():
        existing = prefs_path.read_text(encoding="utf-8", errors="ignore")
    lines = existing.splitlines()
    replaced = False
    out_lines: list[str] = []
    prefix = f"{key}="
    for line in lines:
        if line.strip().startswith(prefix):
            out_lines.append(target_line)
            replaced = True
        else:
            out_lines.append(line)
    if not replaced:
        out_lines.append(target_line)

    tmp = prefs_path.with_suffix(".tmp")
    tmp.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    tmp.replace(prefs_path)


def read_offline_mode(prefs_path: Path | None) -> bool:
    """Read offline state from Spotify top-level (app.force-offline-mode) and user prefs (offline.mode)."""
    if prefs_path is None or not prefs_path.exists():
        return False
    top = _top_prefs_for(prefs_path)
    if top is not None:
        top_val = _read_pref_bool(top, ("app.force-offline-mode",))
        if top_val is not None:
            return top_val
    user_val = _read_pref_bool(prefs_path, ("app.force-offline-mode", "offline.mode"))
    return bool(user_val)


def write_offline_mode(prefs_path: Path, enabled: bool) -> None:
    """Update offline mode atomically in user prefs (and top-level Spotify/prefs if present)."""
    _write_pref_bool(prefs_path, "offline.mode", enabled)
    top = _top_prefs_for(prefs_path)
    if top is not None:
        _write_pref_bool(top, "app.force-offline-mode", enabled)


def _stop_spotify_processes() -> None:
    procs: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            if (proc.info.get("name") or "").lower() == "spotify.exe":
                proc.terminate()
                procs.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    if not procs:
        return
    _, alive = psutil.wait_procs(procs, timeout=3.0)
    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass


def set_offline_mode(
    enabled: bool,
    prefs_path: Path | None = None,
    restart: bool = True,
    library_file: Path | None = None,
) -> dict[str, Any]:
    """Toggle Spotify offline mode in prefs, stopping/restarting Spotify only when state changes."""
    target_prefs = prefs_path or find_user_prefs_file()
    if target_prefs is None:
        raise FileNotFoundError("Spotify user profile prefs file was not found on this PC.")

    already_matches = read_offline_mode(target_prefs) == enabled
    if already_matches and restart and is_spotify_running():
        return get_spotify_status(library_file=library_file, prefs_path=target_prefs)

    if restart:
        _stop_spotify_processes()
        time.sleep(0.3)

    write_offline_mode(target_prefs, enabled)

    if restart and sys.platform == "win32":
        os.startfile("spotify:")  # noqa: S606
        time.sleep(0.5)

    return get_spotify_status(library_file=library_file, prefs_path=target_prefs)


def normalize_spotify_uri(raw: str) -> str:
    """Convert open.spotify.com URLs or spotify: URIs into canonical spotify: URIs."""
    clean = raw.strip()
    if clean.lower() in _BUILTIN_URIS:
        return clean.lower()
    m_uri = _SPOTIFY_URI_RE.match(clean)
    if m_uri:
        return f"spotify:{m_uri.group(1).lower()}:{m_uri.group(2)}"
    m_url = _SPOTIFY_URL_RE.match(clean)
    if m_url:
        return f"spotify:{m_url.group(1).lower()}:{m_url.group(2)}"
    raise ValueError("Enter a valid Spotify link (open.spotify.com/...) or spotify: URI.")


def _load_custom_library(library_file: Path | None = None) -> list[dict[str, Any]]:
    path = library_file or SPOTIFY_LIB_FILE
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict) and x.get("name") and x.get("uri")]
    except (OSError, json.JSONDecodeError):
        pass
    return []


def _save_custom_library(items: list[dict[str, Any]], library_file: Path | None = None) -> None:
    path = library_file or SPOTIFY_LIB_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")


def list_library(library_file: Path | None = None) -> list[dict[str, Any]]:
    """Return universal built-in Spotify targets plus user-saved playlists/tracks."""
    custom = _load_custom_library(library_file)
    return list(BUILTIN_LIBRARY) + custom


def add_library_item(name: str, raw_uri: str, library_file: Path | None = None) -> list[dict[str, Any]]:
    """Save a Spotify playlist, album, track, or artist to the per-PC library."""
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Item name is required.")
    uri = normalize_spotify_uri(raw_uri)
    item_id = hashlib.sha1(uri.encode("utf-8")).hexdigest()[:12]

    custom = _load_custom_library(library_file)
    if not any(x.get("id") == item_id or x.get("uri") == uri for x in custom):
        custom.append({"id": item_id, "name": clean_name, "uri": uri, "builtin": False})
        _save_custom_library(custom, library_file)
    return list_library(library_file)


def remove_library_item(item_id: str, library_file: Path | None = None) -> list[dict[str, Any]]:
    """Remove a user-saved Spotify library item (built-ins cannot be deleted)."""
    if any(b["id"] == item_id for b in BUILTIN_LIBRARY):
        raise ValueError("Built-in Spotify shortcuts cannot be removed.")
    custom = _load_custom_library(library_file)
    next_custom = [x for x in custom if x.get("id") != item_id]
    if len(next_custom) == len(custom):
        raise LookupError(f"Spotify library item '{item_id}' not found.")
    _save_custom_library(next_custom, library_file)
    return list_library(library_file)


def play_spotify(
    item_id: str | None = None,
    uri: str | None = None,
    library_file: Path | None = None,
) -> dict[str, str]:
    """Open/play a Spotify library item or canonical URI on Windows."""
    chosen_name = "Spotify"
    chosen_uri = ""
    if item_id:
        for item in list_library(library_file):
            if item.get("id") == item_id:
                chosen_name = str(item["name"])
                chosen_uri = str(item["uri"])
                break
        if not chosen_uri:
            raise LookupError(f"Spotify library item '{item_id}' not found.")
    elif uri:
        chosen_uri = normalize_spotify_uri(uri)
        chosen_name = chosen_uri
    else:
        raise ValueError("Provide either item_id or uri.")

    if sys.platform != "win32":
        raise RuntimeError("Spotify URI playback is only supported on Windows.")

    os.startfile(chosen_uri)  # noqa: S606
    return {"status": "ok", "message": f"Opened {chosen_name} in Spotify", "uri": chosen_uri}


def get_spotify_status(
    library_file: Path | None = None,
    prefs_path: Path | None = None,
) -> dict[str, Any]:
    """Return running state, Now Playing title, offline mode flag, and library items."""
    running = is_spotify_running()
    resolved_prefs = prefs_path or find_user_prefs_file()
    return {
        "running": running,
        "now_playing": get_now_playing() if running else None,
        "offline_mode": read_offline_mode(resolved_prefs),
        "offline_supported": resolved_prefs is not None,
        "library": list_library(library_file),
    }
