"""LAN peer auto-discovery for Remote PC Control instances on local Wi-Fi."""

from __future__ import annotations

import ipaddress
import socket
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from backend import system_info


def _candidate_subnet_ips(local_ips: list[str], max_subnets: int = 2) -> list[str]:
    """Return all host IPv4 addresses across unique private /24 subnets."""
    seen_nets: set[ipaddress.IPv4Network] = set()
    candidates: list[str] = []

    for raw in local_ips:
        try:
            addr = ipaddress.IPv4Address(raw)
        except ValueError:
            continue
        if addr.is_loopback or addr.is_link_local or not addr.is_private:
            continue
        net = ipaddress.ip_network(f"{addr}/24", strict=False)
        if net in seen_nets:
            continue
        seen_nets.add(net)
        for host in net.hosts():
            candidates.append(str(host))
        if len(seen_nets) >= max_subnets:
            break

    return candidates


def _probe_host(
    ip: str,
    port: int,
    self_ips: set[str],
    timeout: float = 0.35,
) -> dict[str, Any] | None:
    """Check if TCP port is open and responds with Remote PC Control connect-info."""
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            pass
    except OSError:
        return None

    try:
        res = httpx.get(f"http://{ip}:{port}/api/connect-info", timeout=1.2)
        if res.status_code != 200:
            return None
        data = res.json()
        if not isinstance(data, dict) or "hostname" not in data or "primary_url" not in data:
            return None
        return {
            "hostname": str(data["hostname"]),
            "ip": ip,
            "url": f"http://{ip}:{port}",
            "mdns_url": str(data.get("mdns_url", "")),
            "is_self": ip in self_ips,
        }
    except Exception:
        return None


def discover_lan_pcs(port: int, timeout: float = 0.35) -> list[dict[str, Any]]:
    """Scan local private /24 subnets concurrently for Remote PC Control hosts."""
    local_ips = system_info.get_lan_ips()
    self_ips = set(local_ips)
    targets = list(dict.fromkeys(local_ips + _candidate_subnet_ips(local_ips)))
    if not targets:
        return []

    found: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()

    with ThreadPoolExecutor(max_workers=64) as pool:
        results = pool.map(lambda ip: _probe_host(ip, port, self_ips, timeout), targets)
        for item in results:
            if item is None:
                continue
            key = (item["hostname"].lower(), item["url"])
            if key not in seen_keys:
                seen_keys.add(key)
                found.append(item)

    found.sort(key=lambda h: (not h["is_self"], h["hostname"].lower(), h["ip"]))
    return found
