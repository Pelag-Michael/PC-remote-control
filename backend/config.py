"""Configuration loader and updater for Remote PC Control."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config.json"


@dataclass
class AppConfig:
    """Application runtime configuration."""

    host: str = "0.0.0.0"
    port: int = 38417
    pin: str = "1234"
    allow_shutdown: bool = True
    enable_terminal: bool = True


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    """Load config.json if present, falling back to safe defaults."""
    if not path.exists():
        return AppConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return AppConfig()

    return AppConfig(
        host=str(raw.get("host", "0.0.0.0")),
        port=int(raw.get("port", 38417)),
        pin=str(raw.get("pin", "")),
        allow_shutdown=bool(raw.get("allow_shutdown", True)),
        enable_terminal=bool(raw.get("enable_terminal", True)),
    )


def save_pin(new_pin: str, path: Path = CONFIG_PATH) -> AppConfig:
    """Persist updated PIN into config.json."""
    cfg = load_config(path)
    payload = {
        "host": cfg.host,
        "port": cfg.port,
        "pin": new_pin,
        "allow_shutdown": cfg.allow_shutdown,
        "enable_terminal": cfg.enable_terminal,
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return load_config(path)
