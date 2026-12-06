"""Configuration loader and updater for Remote PC Control."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config.json"
LOCAL_CONFIG_PATH = (
    Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "RemotePCControl" / "local_config.json"
)


@dataclass
class AppConfig:
    """Application runtime configuration."""

    host: str = "0.0.0.0"
    port: int = 38417
    pin: str = "1234"
    allow_shutdown: bool = True
    enable_terminal: bool = True


def _read_json_dict(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_config(path: Path | None = None) -> AppConfig:
    """Load config.json, overlaying per-PC local_config.json when using default path."""
    if path is not None:
        raw = _read_json_dict(path)
    else:
        raw = _read_json_dict(CONFIG_PATH)
        local_raw = _read_json_dict(LOCAL_CONFIG_PATH)
        if local_raw:
            raw.update(local_raw)

    if not raw:
        return AppConfig()

    return AppConfig(
        host=str(raw.get("host", "0.0.0.0")),
        port=int(raw.get("port", 38417)),
        pin=str(raw.get("pin", "")),
        allow_shutdown=bool(raw.get("allow_shutdown", True)),
        enable_terminal=bool(raw.get("enable_terminal", True)),
    )


def save_pin(new_pin: str, path: Path | None = None) -> AppConfig:
    """Persist updated PIN locally (per-PC local_config.json by default so Syncthing cannot overwrite it)."""
    target = path if path is not None else LOCAL_CONFIG_PATH
    cfg = load_config(path)
    payload = {
        "host": cfg.host,
        "port": cfg.port,
        "pin": new_pin,
        "allow_shutdown": cfg.allow_shutdown,
        "enable_terminal": cfg.enable_terminal,
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return load_config(path)
