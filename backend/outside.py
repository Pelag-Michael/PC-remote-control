"""Outside-home remote access diagnostics (Tailscale / Cloudflare Tunnel)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any


def _find_tailscale() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    for candidate in (
        Path(r"C:\Program Files\Tailscale\tailscale.exe"),
        Path(r"C:\Program Files (x86)\Tailscale\tailscale.exe"),
    ):
        if candidate.exists():
            return str(candidate)
    return None


def get_outside_status(port: int, pin: str) -> dict[str, Any]:
    """Inspect Tailscale / cloudflared readiness and PIN hardening status."""
    ts_bin = _find_tailscale()
    ts_installed = ts_bin is not None
    ts_running = False
    ts_state = "not_installed"
    ts_ips: list[str] = []
    magic_dns_url: str | None = None
    tailscale_url: str | None = None

    if ts_bin:
        try:
            res = subprocess.run(
                [ts_bin, "status", "--json"],
                capture_output=True,
                text=True,
                timeout=2.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode == 0 and res.stdout.strip():
                data = json.loads(res.stdout)
                ts_state = str(data.get("BackendState", "unknown"))
                ts_running = ts_state == "Running"
                self_node = data.get("Self") or {}
                ts_ips = [str(ip) for ip in (self_node.get("TailscaleIPs") or []) if "." in str(ip)]
                dns_name = str(self_node.get("DNSName") or "").rstrip(".")
                if ts_ips:
                    tailscale_url = f"http://{ts_ips[0]}:{port}"
                if dns_name:
                    magic_dns_url = f"http://{dns_name}:{port}"
            else:
                ts_state = "stopped"
        except Exception:
            ts_state = "error"

    cloudflared_installed = shutil.which("cloudflared") is not None
    pin_weak = (not pin) or (pin in ("1234", "0000", "1111", "123456"))

    return {
        "tailscale": {
            "installed": ts_installed,
            "running": ts_running,
            "state": ts_state,
            "ips": ts_ips,
            "url": tailscale_url,
            "magic_dns_url": magic_dns_url,
        },
        "cloudflared_installed": cloudflared_installed,
        "security": {
            "pin_enabled": bool(pin),
            "pin_is_default_or_weak": pin_weak,
        },
    }
