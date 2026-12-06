"""Screen capture preview and display brightness control."""

from __future__ import annotations

import io
from typing import Any

from PIL import Image, ImageGrab
import screen_brightness_control as sbc


def capture_screenshot_jpeg(max_width: int = 1280, quality: int = 75) -> bytes:
    """Capture primary desktop screenshot and encode as compressed JPEG."""
    img = ImageGrab.grab(all_screens=False)
    if img.mode != "RGB":
        img = img.convert("RGB")
    if max_width > 0 and img.width > max_width:
        ratio = max_width / float(img.width)
        new_h = max(1, int(img.height * ratio))
        img = img.resize((max_width, new_h), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=max(25, min(95, quality)), optimize=True)
    return buf.getvalue()


def get_brightness_state() -> dict[str, Any]:
    """Query current display brightness; gracefully report if unsupported."""
    try:
        monitors = sbc.list_monitors()
        values = sbc.get_brightness()
        if not values:
            return {"supported": False, "brightness": None, "monitors": monitors}
        return {
            "supported": True,
            "brightness": int(values[0]),
            "monitors": monitors,
        }
    except Exception as exc:
        return {
            "supported": False,
            "brightness": None,
            "monitors": [],
            "reason": str(exc),
        }


def set_brightness(level: int) -> dict[str, Any]:
    """Set display brightness (0-100)."""
    clamped = max(0, min(100, int(level)))
    sbc.set_brightness(clamped)
    return get_brightness_state()
