"""Zero-config discovery and on-demand pairing for local LAN web apps."""

from __future__ import annotations

import html
import http.client
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import psutil

from backend import system_info

IGNORED_PROCESSES = {
    "system",
    "system idle process",
    "registry",
    "svchost.exe",
    "lsass.exe",
    "services.exe",
    "wininit.exe",
    "spoolsv.exe",
    "searchindexer.exe",
    "sshd.exe",
    "syncthing.exe",
    "spotify.exe",
    "onedrive.sync.service.exe",
    "hserver.exe",
    "sesinetd.exe",
    "applemobiledeviceprocess.exe",
    "applemobiledevicelauncher.exe",
    "adobecollabsync.exe",
    "armourycrate.service.exe",
    "armourycrateservice.exe",
    "armouryhtmldebugserver.exe",
    "armourysocketserver.exe",
    "rogliveservice.exe",
    "asus_framework.exe",
    "asussoftwaremanager.exe",
    "agy.exe",
    "codex.exe",
    "claude.exe",
    "overseer-desktop.exe",
}

IGNORED_PORTS = {
    22,
    80,
    135,
    139,
    445,
    1433,
    3306,
    5040,
    5353,
    5357,
    5432,
    6379,
    7680,
    8384,
    22000,
    27017,
}

GENERIC_TITLES = {
    "reader",
    "app",
    "home",
    "index",
    "document",
    "vite",
    "vite + react",
    "react app",
    "localhost",
}

INTERPRETER_EXES = {
    "python.exe",
    "pythonw.exe",
    "node.exe",
    "ruby.exe",
    "bun.exe",
    "deno.exe",
}

TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_PAIR_TTL_SECONDS = 7.5 * 3600

_pair_lock = threading.Lock()
_paired_cache: dict[str, dict[str, Any]] = {}


def _pick_lan_ip(preferred_ip: str | None = None) -> str:
    """Pick the best LAN IPv4 address for phone access."""
    ips = system_info.get_lan_ips()
    if preferred_ip and preferred_ip in ips:
        return preferred_ip
    for prefix in ("192.168.", "10."):
        for ip in ips:
            if ip.startswith(prefix):
                return ip
    for ip in ips:
        parts = ip.split(".")
        if len(parts) == 4 and parts[0] == "172":
            try:
                second = int(parts[1])
                if 16 <= second <= 31:
                    return ip
            except ValueError:
                pass
    if ips:
        return ips[0]
    return "127.0.0.1"


def _humanize_name(raw: str) -> str:
    """Convert CamelCase/kebab/snake names into readable titles."""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    cleaned = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", cleaned)
    cleaned = re.sub(r"[_\-]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _process_info(pid: int | None) -> tuple[str, str]:
    """Return (process_name, folder_hint) for a listening socket PID."""
    if not pid:
        return "", ""
    try:
        proc = psutil.Process(pid)
        proc_name = proc.name() or ""
    except Exception:
        return "", ""

    folder_hint = ""
    if proc_name.lower() in INTERPRETER_EXES:
        try:
            cmdline = proc.cmdline() or []
            for arg in cmdline[1:]:
                if not arg or arg.startswith("-"):
                    continue
                if any(arg.lower().endswith(ext) for ext in (".py", ".mjs", ".js", ".cjs", ".ts", ".rb")):
                    p = Path(arg)
                    if p.is_absolute() and p.parent.name:
                        folder_hint = p.parent.name
                    else:
                        cwd = proc.cwd()
                        if cwd:
                            folder_hint = Path(cwd).name
                    break
            if not folder_hint:
                cwd = proc.cwd()
                if cwd:
                    folder_hint = Path(cwd).name
        except Exception:
            pass
    return proc_name, folder_hint


def _probe_http_root(port: int, timeout: float = 0.45) -> dict[str, Any] | None:
    """Send a short GET / probe to 127.0.0.1:<port> and extract HTML title if web-like."""
    conn: http.client.HTTPConnection | None = None
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        conn.request("GET", "/", headers={"Host": f"127.0.0.1:{port}", "Connection": "close"})
        resp = conn.getresponse()
        status = resp.status
        ctype = (resp.getheader("Content-Type") or "").lower()
        body = resp.read(8192)
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    if status not in (200, 201, 204, 301, 302, 303, 307, 308, 401, 403):
        return None

    web_like = any(tok in ctype for tok in ("text/html", "application/xhtml", "application/json", "text/plain"))
    if not web_like and status not in (301, 302, 303, 307, 308, 401, 403):
        return None

    title = ""
    if "html" in ctype or b"<title" in body.lower():
        text = body.decode("utf-8", errors="ignore")
        match = TITLE_RE.search(text)
        if match:
            title = html.unescape(re.sub(r"\s+", " ", match.group(1)).strip())[:60]

    return {
        "status": status,
        "title": title,
        "content_type": ctype,
    }


def _probe_health_json(port: int, timeout: float = 0.35) -> dict[str, Any] | None:
    """Probe GET /api/health on 127.0.0.1:<port> and return JSON dict when HTTP 200."""
    conn: http.client.HTTPConnection | None = None
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        conn.request("GET", "/api/health", headers={"Host": f"127.0.0.1:{port}", "Connection": "close"})
        resp = conn.getresponse()
        if resp.status != 200:
            return None
        raw = resp.read(8192)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _detect_pairable(port: int) -> dict[str, str] | None:
    """Identify loopback web apps that expose a phone-pairing endpoint."""
    health = _probe_health_json(port)
    if not health:
        return None
    if health.get("app") == "chronicle-gallery":
        return {
            "name": "Chronicle Gallery",
            "pair_endpoint": "/api/phone/pair",
            "subtitle": "Phone Upload",
        }
    pair_endpoint = health.get("pair_endpoint")
    if isinstance(pair_endpoint, str) and pair_endpoint.startswith("/"):
        name = str(health.get("name") or health.get("app") or f"Local App :{port}")
        return {
            "name": name,
            "pair_endpoint": pair_endpoint,
            "subtitle": "Phone Link",
        }
    return None


def _is_loopback(ip: str) -> bool:
    return ip in ("127.0.0.1", "::1") or ip.startswith("127.")


def _collect_listeners(exclude_port: int | None = None) -> dict[int, dict[str, Any]]:
    """Collect candidate listening TCP ports grouped by port number."""
    by_port: dict[int, dict[str, Any]] = {}
    for conn in psutil.net_connections(kind="inet"):
        if conn.status != psutil.CONN_LISTEN or not conn.laddr:
            continue
        port = int(conn.laddr.port)
        ip = str(conn.laddr.ip or "")
        if port == exclude_port or port < 1024 or port in IGNORED_PORTS:
            continue
        entry = by_port.get(port)
        if entry is None:
            entry = {
                "port": port,
                "pid": conn.pid,
                "ips": set(),
            }
            by_port[port] = entry
        elif entry["pid"] is None and conn.pid is not None:
            entry["pid"] = conn.pid
        entry["ips"].add(ip)

    filtered: dict[int, dict[str, Any]] = {}
    for port, entry in by_port.items():
        proc_name, folder_hint = _process_info(entry["pid"])
        if proc_name.lower() in IGNORED_PROCESSES:
            continue
        ips = entry["ips"]
        lan_ips = sorted(ip for ip in ips if not _is_loopback(ip))
        loopback_only = len(lan_ips) == 0
        if loopback_only and port >= 49152 and proc_name.lower() not in INTERPRETER_EXES:
            continue
        bound_ip = ""
        for ip in lan_ips:
            if ip not in ("0.0.0.0", "::", ""):
                bound_ip = ip
                break
        filtered[port] = {
            "port": port,
            "pid": entry["pid"],
            "process": proc_name,
            "folder_hint": folder_hint,
            "loopback_only": loopback_only,
            "bound_ip": bound_ip,
        }
    return filtered


def list_local_services(
    exclude_port: int | None = None,
    preferred_ip: str | None = None,
) -> list[dict[str, Any]]:
    """Discover active LAN web apps and pairable localhost apps on this PC."""
    listeners = _collect_listeners(exclude_port=exclude_port)
    if not listeners:
        return []

    lan_ip = _pick_lan_ip(preferred_ip)
    loopback_candidates = [e for e in listeners.values() if e["loopback_only"]]
    lan_candidates = [e for e in listeners.values() if not e["loopback_only"]]

    results: list[dict[str, Any]] = []
    pairable_pids: set[int] = set()
    suppressed_ports: set[int] = set()
    now = time.time()

    if loopback_candidates:
        with ThreadPoolExecutor(max_workers=8) as pool:
            pair_map = dict(
                zip(
                    (e["port"] for e in loopback_candidates),
                    pool.map(lambda e: _detect_pairable(e["port"]), loopback_candidates),
                )
            )
    else:
        pair_map = {}

    for entry in loopback_candidates:
        port = entry["port"]
        pair_spec = pair_map.get(port)
        if not pair_spec:
            continue
        pid = entry["pid"]
        if pid is not None:
            pairable_pids.add(pid)
        service_id = f"pair-{port}"
        cached_url: str | None = None
        cached_port: int | None = None
        with _pair_lock:
            cached = _paired_cache.get(service_id)
            if cached:
                is_fresh = cached.get("expires_at", 0) > now
                same_pid = cached.get("pid") == pid
                p_port = cached.get("paired_port")
                port_alive = (p_port in listeners) if p_port else True
                if is_fresh and same_pid and port_alive:
                    cached_url = str(cached["url"])
                    cached_port = p_port
                else:
                    _paired_cache.pop(service_id, None)
        if cached_port is not None:
            suppressed_ports.add(cached_port)
        results.append(
            {
                "id": service_id,
                "name": pair_spec["name"],
                "subtitle": (
                    f"Port {cached_port} · {pair_spec['subtitle']}"
                    if cached_url and cached_port
                    else f"Port {port} · {pair_spec['subtitle']}"
                ),
                "port": port,
                "pid": pid,
                "kind": "pairable",
                "url": cached_url,
                "pair_ready": bool(cached_url),
                "process": entry["process"],
            }
        )

    probe_lan = [
        e
        for e in lan_candidates
        if e["port"] not in suppressed_ports and (e["pid"] is None or e["pid"] not in pairable_pids)
    ]
    if probe_lan:
        with ThreadPoolExecutor(max_workers=8) as pool:
            http_map = dict(
                zip(
                    (e["port"] for e in probe_lan),
                    pool.map(lambda e: _probe_http_root(e["port"]), probe_lan),
                )
            )
    else:
        http_map = {}

    for entry in probe_lan:
        port = entry["port"]
        probe = http_map.get(port)
        if not probe:
            continue
        title = str(probe.get("title") or "").strip()
        folder_hint = entry["folder_hint"]
        proc_name = entry["process"]
        if title and title.lower() not in GENERIC_TITLES:
            display_name = title
        elif folder_hint:
            display_name = _humanize_name(folder_hint)
        else:
            display_name = title or proc_name or f"Web App :{port}"
        host_ip = entry["bound_ip"] or lan_ip
        url = f"http://{host_ip}:{port}"
        results.append(
            {
                "id": f"lan-{port}",
                "name": display_name,
                "subtitle": f"Port {port} · LAN Web",
                "port": port,
                "pid": entry["pid"],
                "kind": "lan",
                "url": url,
                "pair_ready": True,
                "process": proc_name,
            }
        )

    results.sort(key=lambda x: (0 if x["kind"] == "lan" else 1, x["name"].lower(), x["port"]))
    return results


def pair_local_service(
    service_id: str,
    preferred_ip: str | None = None,
    exclude_port: int | None = None,
) -> dict[str, Any]:
    """Trigger phone pairing on an active loopback app and cache its URL."""
    if not service_id.startswith("pair-"):
        raise ValueError(f"Unsupported service id: {service_id}")
    port_str = service_id.removeprefix("pair-")
    try:
        port = int(port_str)
    except ValueError as exc:
        raise ValueError(f"Invalid service port: {service_id}") from exc

    listeners = _collect_listeners(exclude_port=exclude_port)
    entry = listeners.get(port)
    if entry is None:
        raise LookupError(f"Local service '{service_id}' is not currently running.")

    pair_spec = _detect_pairable(port)
    if not pair_spec:
        raise LookupError(f"Local service '{service_id}' does not support phone pairing.")

    lan_ip = _pick_lan_ip(preferred_ip)
    if lan_ip == "127.0.0.1":
        raise RuntimeError("No LAN IPv4 address available for phone pairing.")

    conn: http.client.HTTPConnection | None = None
    try:
        payload = json.dumps({"ip": lan_ip}).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        conn.request(
            "POST",
            pair_spec["pair_endpoint"],
            body=payload,
            headers={
                "Content-Type": "application/json",
                "Host": f"127.0.0.1:{port}",
                "Content-Length": str(len(payload)),
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        raw = resp.read(16384)
        if resp.status >= 400:
            raise RuntimeError(f"Pairing failed (HTTP {resp.status}): {raw.decode('utf-8', errors='ignore')[:200]}")
        data = json.loads(raw.decode("utf-8"))
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"Failed to pair with {pair_spec['name']}: {exc}") from exc
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    url = str(data.get("url") or "").strip() if isinstance(data, dict) else ""
    if not url.startswith(("http://", "https://")):
        raise RuntimeError(f"{pair_spec['name']} returned an invalid pairing URL.")

    parsed = urlparse(url)
    with _pair_lock:
        _paired_cache[service_id] = {
            "url": url,
            "expires_at": time.time() + _PAIR_TTL_SECONDS,
            "pid": entry["pid"],
            "paired_port": parsed.port,
        }

    return {
        "status": "ok",
        "id": service_id,
        "name": pair_spec["name"],
        "url": url,
    }
