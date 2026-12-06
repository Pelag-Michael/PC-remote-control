"""System performance metrics and process management."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
import time
from typing import Any

import psutil

PROTECTED_PROCESSES = {
    "system",
    "system idle process",
    "idle",
    "registry",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "svchost.exe",
    "winlogon.exe",
    "dwm.exe",
    "memory compression",
}

_lock = threading.Lock()
_proc_cache: dict[int, psutil.Process] = {}
_last_net: tuple[float, int, int] | None = None

# Prime psutil global CPU measurement on import.
psutil.cpu_percent(interval=None)


def get_lan_ips() -> list[str]:
    """Return non-loopback IPv4 addresses for accessing the dashboard on LAN."""
    ips: list[str] = []
    try:
        for addrs in psutil.net_if_addrs().values():
            for addr in addrs:
                if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                    if not addr.address.startswith("169.254."):
                        ips.append(addr.address)
    except Exception:
        pass
    return sorted(set(ips))


def _format_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    return " ".join(parts)


def _get_nvidia_gpu() -> dict[str, Any] | None:
    if not shutil.which("nvidia-smi"):
        return None
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=1.5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        line = res.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 5:
            return None
        return {
            "name": parts[0],
            "util_percent": float(parts[1]),
            "mem_used_mb": float(parts[2]),
            "mem_total_mb": float(parts[3]),
            "temp_c": float(parts[4]),
        }
    except Exception:
        return None


def get_performance() -> dict[str, Any]:
    """Collect CPU, RAM, Disk, Network, Uptime, and optional GPU stats."""
    global _last_net

    cpu_pct = round(psutil.cpu_percent(interval=None), 1)
    freq = psutil.cpu_freq()
    vm = psutil.virtual_memory()

    disks: list[dict[str, Any]] = []
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts.lower() or not part.fstype:
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        disks.append(
            {
                "mount": part.mountpoint,
                "used_gb": round(usage.used / (1024**3), 1),
                "total_gb": round(usage.total / (1024**3), 1),
                "percent": round(usage.percent, 1),
            }
        )

    now = time.monotonic()
    net_io = psutil.net_io_counters()
    rx_kbps = 0.0
    tx_kbps = 0.0
    with _lock:
        if _last_net is not None:
            prev_t, prev_rx, prev_tx = _last_net
            dt = now - prev_t
            if dt > 0.1:
                rx_kbps = round(max(0, net_io.bytes_recv - prev_rx) / dt / 1024, 1)
                tx_kbps = round(max(0, net_io.bytes_sent - prev_tx) / dt / 1024, 1)
        _last_net = (now, net_io.bytes_recv, net_io.bytes_sent)

    uptime_sec = time.time() - psutil.boot_time()

    return {
        "hostname": socket.gethostname(),
        "lan_ips": get_lan_ips(),
        "uptime": _format_uptime(uptime_sec),
        "cpu": {
            "percent": cpu_pct,
            "cores": psutil.cpu_count(logical=True) or 1,
            "freq_mhz": round(freq.current) if freq else None,
        },
        "ram": {
            "percent": round(vm.percent, 1),
            "used_gb": round(vm.used / (1024**3), 2),
            "total_gb": round(vm.total / (1024**3), 2),
        },
        "disks": disks,
        "network": {
            "rx_kbps": rx_kbps,
            "tx_kbps": tx_kbps,
        },
        "gpu": _get_nvidia_gpu(),
    }


def list_tasks(
    query: str = "",
    sort_by: str = "ram",
    limit: int = 80,
    group_by_app: bool = False,
) -> dict[str, Any]:
    """List running processes with cached CPU% and RAM usage."""
    cpu_count = psutil.cpu_count(logical=True) or 1
    own_pid = os.getpid()
    q = query.strip().lower()

    items: list[dict[str, Any]] = []
    seen_pids: set[int] = set()

    with _lock:
        for pid in psutil.pids():
            if pid == 0:
                continue
            seen_pids.add(pid)
            proc = _proc_cache.get(pid)
            if proc is None:
                try:
                    proc = psutil.Process(pid)
                    proc.cpu_percent(interval=None)
                    _proc_cache[pid] = proc
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue

            try:
                with proc.oneshot():
                    name = proc.name()
                    mem_bytes = proc.memory_info().rss
                    raw_cpu = proc.cpu_percent(interval=None)
                    status = proc.status()
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                _proc_cache.pop(pid, None)
                continue

            if q and q not in name.lower() and q != str(pid):
                continue

            cpu_norm = round(min(100.0, raw_cpu / cpu_count), 1)
            mem_mb = round(mem_bytes / (1024**2), 1)
            protected = pid == own_pid or name.lower() in PROTECTED_PROCESSES

            items.append(
                {
                    "pid": pid,
                    "name": name,
                    "cpu_percent": cpu_norm,
                    "memory_mb": mem_mb,
                    "status": status,
                    "protected": protected,
                }
            )

        for stale_pid in list(_proc_cache.keys()):
            if stale_pid not in seen_pids:
                _proc_cache.pop(stale_pid, None)

    if group_by_app:
        grouped: dict[str, dict[str, Any]] = {}
        for item in items:
            key = item["name"].lower()
            if key not in grouped:
                grouped[key] = {
                    "name": item["name"],
                    "pids": [item["pid"]],
                    "count": 1,
                    "cpu_percent": item["cpu_percent"],
                    "memory_mb": item["memory_mb"],
                    "protected": item["protected"],
                }
            else:
                g = grouped[key]
                g["pids"].append(item["pid"])
                g["count"] += 1
                g["cpu_percent"] = round(g["cpu_percent"] + item["cpu_percent"], 1)
                g["memory_mb"] = round(g["memory_mb"] + item["memory_mb"], 1)
                g["protected"] = g["protected"] or item["protected"]
        result_items = list(grouped.values())
    else:
        result_items = items

    if sort_by == "cpu":
        result_items.sort(key=lambda x: (x["cpu_percent"], x["memory_mb"]), reverse=True)
    elif sort_by == "name":
        result_items.sort(key=lambda x: x["name"].lower())
    else:
        result_items.sort(key=lambda x: (x["memory_mb"], x["cpu_percent"]), reverse=True)

    return {
        "total_matched": len(result_items),
        "grouped": group_by_app,
        "tasks": result_items[: max(1, min(limit, 200))],
    }


def kill_task(pid: int) -> dict[str, Any]:
    """Terminate a single process by PID unless protected."""
    if pid <= 4 or pid == os.getpid():
        raise PermissionError("Cannot terminate protected or server process.")

    try:
        proc = psutil.Process(pid)
        name = proc.name()
    except psutil.NoSuchProcess as exc:
        raise LookupError(f"Process {pid} not found.") from exc
    except psutil.AccessDenied as exc:
        raise PermissionError(f"Access denied to process {pid}.") from exc

    if name.lower() in PROTECTED_PROCESSES:
        raise PermissionError(f"'{name}' is a protected Windows system process.")

    try:
        proc.terminate()
        try:
            proc.wait(timeout=2.0)
        except psutil.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=1.5)
    except psutil.NoSuchProcess:
        pass
    except psutil.AccessDenied as exc:
        raise PermissionError(f"Access denied terminating '{name}' ({pid}). Run as Admin if needed.") from exc

    return {"status": "ok", "message": f"Terminated {name} (PID {pid})."}


def kill_app_by_name(name: str) -> dict[str, Any]:
    """Terminate all processes matching an executable name unless protected."""
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Process name is required.")
    if clean_name.lower() in PROTECTED_PROCESSES:
        raise PermissionError(f"'{clean_name}' is a protected Windows system process.")

    own_pid = os.getpid()
    killed = 0
    failed = 0
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            if proc.info["pid"] in (0, 4, own_pid):
                continue
            if (proc.info["name"] or "").lower() != clean_name.lower():
                continue
            proc.terminate()
            killed += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            failed += 1

    if killed == 0 and failed == 0:
        raise LookupError(f"No running processes named '{clean_name}'.")
    if killed == 0 and failed > 0:
        raise PermissionError(f"Access denied terminating '{clean_name}'.")

    return {
        "status": "ok",
        "killed": killed,
        "failed": failed,
        "message": f"Terminated {killed} process(es) of {clean_name}.",
    }
