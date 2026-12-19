"""Windows application discovery, pinning, and safe launching."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any

LOCAL_DATA_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "RemotePCControl"
APPS_FILE = LOCAL_DATA_DIR / "apps.json"

NOISE_KEYWORDS = (
    "uninstall",
    "readme",
    "release notes",
    "documentation",
    "manual",
    "license",
    "changelog",
    "update",
    "website",
)

AUTO_SEED_KEYWORDS = (
    "google chrome",
    "microsoft edge",
    "firefox",
    "spotify",
    "discord",
    "steam",
    "visual studio code",
    "terminal",
    "vlc",
    "obs studio",
    "notepad",
)


def _start_menu_roots() -> list[Path]:
    roots: list[Path] = []
    for env_var in ("APPDATA", "ProgramData"):
        base = os.environ.get(env_var)
        if base:
            p = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            if p.exists():
                roots.append(p)
    return roots


def _make_id(value: str) -> str:
    return hashlib.sha1(value.lower().encode("utf-8")).hexdigest()[:12]


def _is_under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def discover_start_menu_apps(query: str = "", limit: int = 120) -> list[dict[str, str]]:
    """Scan Windows Start Menu folders for launchable application shortcuts."""
    q = query.strip().lower()
    seen: dict[str, dict[str, str]] = {}

    for root in _start_menu_roots():
        for entry in root.rglob("*"):
            if not entry.is_file():
                continue
            if entry.suffix.lower() not in (".lnk", ".url"):
                continue
            name = entry.stem.strip()
            lower_name = name.lower()
            if not name or any(k in lower_name for k in NOISE_KEYWORDS):
                continue
            if q and q not in lower_name:
                continue
            if lower_name not in seen:
                seen[lower_name] = {
                    "id": _make_id(str(entry)),
                    "name": name,
                    "target": str(entry),
                    "kind": "shortcut",
                }

    items = sorted(seen.values(), key=lambda x: x["name"].lower())
    return items[: max(1, min(limit, 300))]


def _load_pinned_raw(apps_file: Path | None = None) -> list[dict[str, str]] | None:
    path = apps_file or APPS_FILE
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict) and x.get("name") and x.get("target")]
    except (OSError, json.JSONDecodeError):
        pass
    return []


def _save_pinned(items: list[dict[str, str]], apps_file: Path | None = None) -> None:
    path = apps_file or APPS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")


def _seed_default_apps(apps_file: Path | None = None) -> list[dict[str, str]]:
    discovered = discover_start_menu_apps(limit=300)
    seeded: list[dict[str, str]] = []
    used_names: set[str] = set()

    for kw in AUTO_SEED_KEYWORDS:
        for item in discovered:
            lname = item["name"].lower()
            if kw in lname and lname not in used_names:
                used_names.add(lname)
                seeded.append(
                    {
                        "id": _make_id(item["target"]),
                        "name": item["name"],
                        "target": item["target"],
                        "kind": "shortcut",
                    }
                )
                break
        if len(seeded) >= 8:
            break

    _save_pinned(seeded, apps_file=apps_file)
    return seeded


def list_apps(query: str = "", apps_file: Path | None = None) -> dict[str, Any]:
    """Return pinned quick-launch apps and discovered Start Menu apps."""
    pinned = _load_pinned_raw(apps_file=apps_file)
    if pinned is None:
        pinned = _seed_default_apps(apps_file=apps_file)

    pinned_targets = {p["target"].lower() for p in pinned}
    discovered = discover_start_menu_apps(query=query, limit=120)
    for item in discovered:
        item["pinned"] = item["target"].lower() in pinned_targets

    return {
        "pinned": pinned,
        "discovered": discovered,
    }


def pin_app(name: str, target: str, apps_file: Path | None = None) -> list[dict[str, str]]:
    """Pin an application shortcut, executable, or URL to quick launch."""
    clean_name = name.strip()
    clean_target = target.strip()
    if not clean_name or not clean_target:
        raise ValueError("App name and target are required.")

    is_url = clean_target.lower().startswith(("http://", "https://"))
    if not is_url:
        p = Path(clean_target)
        if not p.exists():
            raise FileNotFoundError(f"Target path not found: {clean_target}")
        if p.suffix.lower() not in (".lnk", ".url", ".exe", ".bat", ".cmd"):
            raise ValueError("Only .exe, .lnk, .url, .bat, .cmd targets or URLs are allowed.")
        kind = "shortcut" if p.suffix.lower() in (".lnk", ".url") else "executable"
    else:
        kind = "url"

    pinned = _load_pinned_raw(apps_file=apps_file)
    if pinned is None:
        pinned = []

    app_id = _make_id(clean_target)
    if not any(item.get("id") == app_id for item in pinned):
        pinned.append(
            {
                "id": app_id,
                "name": clean_name,
                "target": clean_target,
                "kind": kind,
            }
        )
        _save_pinned(pinned, apps_file=apps_file)
    return pinned


def unpin_app(app_id: str, apps_file: Path | None = None) -> list[dict[str, str]]:
    """Remove an app from quick launch by ID."""
    pinned = _load_pinned_raw(apps_file=apps_file) or []
    next_pinned = [item for item in pinned if item.get("id") != app_id]
    if len(next_pinned) == len(pinned):
        raise LookupError(f"Pinned app '{app_id}' not found.")
    _save_pinned(next_pinned, apps_file=apps_file)
    return next_pinned


def _launch_windows_target(target: str) -> None:
    """Launch a local target via the desktop Explorer shell so it inherits the normal Start Menu environment."""
    normalized = os.path.normpath(target)
    explorer = shutil.which("explorer.exe") or os.path.join(
        os.environ.get("WINDIR", r"C:\Windows"), "explorer.exe"
    )
    if os.path.exists(explorer):
        subprocess.Popen([explorer, normalized], close_fds=True)
    else:
        os.startfile(normalized)  # noqa: S606


def launch_target(
    app_id: str | None = None,
    target: str | None = None,
    apps_file: Path | None = None,
) -> dict[str, str]:
    """Launch a pinned app or validated Start Menu shortcut."""
    pinned = _load_pinned_raw(apps_file=apps_file) or []
    chosen_name = ""
    chosen_target = ""

    if app_id:
        for item in pinned:
            if item.get("id") == app_id:
                chosen_name = item["name"]
                chosen_target = item["target"]
                break
        if not chosen_target:
            raise LookupError(f"Pinned app '{app_id}' not found.")
    elif target:
        p = Path(target)
        allowed_roots = _start_menu_roots()
        in_start_menu = any(_is_under(p, r) for r in allowed_roots)
        in_pinned = any(item["target"].lower() == target.lower() for item in pinned)
        if not (in_start_menu or in_pinned):
            raise PermissionError("Target must be a Start Menu shortcut or a pinned app.")
        if not p.exists():
            raise FileNotFoundError(f"Shortcut not found: {target}")
        chosen_name = p.stem
        chosen_target = str(p)
    else:
        raise ValueError("Provide either app_id or target.")

    if chosen_target.lower().startswith(("http://", "https://")):
        webbrowser.open(chosen_target)
        return {"status": "ok", "message": f"Opened URL: {chosen_name}"}

    if sys.platform != "win32":
        raise RuntimeError("Launching Windows apps is only supported on Windows.")

    _launch_windows_target(chosen_target)
    return {"status": "ok", "message": f"Launched {chosen_name}"}


def open_url(url: str) -> dict[str, str]:
    """Open an http/https URL in the PC default browser."""
    clean = url.strip()
    if not clean.lower().startswith(("http://", "https://")):
        raise ValueError("URL must start with http:// or https://")
    webbrowser.open(clean)
    return {"status": "ok", "message": f"Opened {clean}"}
