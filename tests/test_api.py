"""Tests for Remote PC Control API and safety guards."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app import create_app
from backend.config import AppConfig


def _client(pin: str = "1234", allow_shutdown: bool = True) -> TestClient:
    cfg = AppConfig(host="127.0.0.1", port=38417, pin=pin, allow_shutdown=allow_shutdown)
    return TestClient(create_app(cfg))


def test_health_and_dashboard_html() -> None:
    client = _client(pin="1234")
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "pin_required": True}

    page = client.get("/")
    assert page.status_code == 200
    assert "Remote PC Control" in page.text
    assert "Milestone 2" in page.text

    info = client.get("/api/connect-info")
    assert info.status_code == 200
    idata = info.json()
    assert idata["primary_url"].startswith("http://")
    assert isinstance(idata["lan_urls"], list)

    qr = client.get("/api/qr.svg")
    assert qr.status_code == 200
    assert "<svg" in qr.text


def test_pin_enforcement() -> None:
    client = _client(pin="9999")
    assert client.get("/api/performance").status_code == 401
    assert client.get("/api/performance", headers={"X-Pin": "0000"}).status_code == 401
    assert client.get("/api/performance", headers={"X-Pin": "9999"}).status_code == 200

    open_client = _client(pin="")
    assert open_client.get("/api/performance").status_code == 200


def test_audio_read_and_validation() -> None:
    client = _client(pin="1234")
    r = client.get("/api/audio", headers={"X-Pin": "1234"})
    assert r.status_code == 200
    data = r.json()
    assert 0 <= data["master"]["volume"] <= 100
    assert isinstance(data["master"]["muted"], bool)
    assert isinstance(data["sessions"], list)

    bad = client.post(
        "/api/audio/master",
        headers={"X-Pin": "1234"},
        json={"volume": 150},
    )
    assert bad.status_code == 422


def test_performance_and_tasks_listing() -> None:
    client = _client(pin="1234")
    perf = client.get("/api/performance", headers={"X-Pin": "1234"})
    assert perf.status_code == 200
    pdata = perf.json()
    assert "cpu" in pdata and "ram" in pdata and "disks" in pdata

    tasks = client.get("/api/tasks?sort=ram&limit=10", headers={"X-Pin": "1234"})
    assert tasks.status_code == 200
    tdata = tasks.json()
    assert len(tdata["tasks"]) > 0
    assert tdata["grouped"] is False

    grouped = client.get("/api/tasks?grouped=true&limit=10", headers={"X-Pin": "1234"})
    assert grouped.status_code == 200
    assert grouped.json()["grouped"] is True


def test_protected_processes_cannot_be_killed() -> None:
    client = _client(pin="1234")
    own_pid = os.getpid()
    r_own = client.delete(f"/api/tasks/{own_pid}", headers={"X-Pin": "1234"})
    assert r_own.status_code == 403

    r_sys = client.delete("/api/tasks/by-name/csrss.exe", headers={"X-Pin": "1234"})
    assert r_sys.status_code == 403

    r_missing = client.delete("/api/tasks/9999999", headers={"X-Pin": "1234"})
    assert r_missing.status_code == 404


def test_kill_throwaway_subprocess() -> None:
    client = _client(pin="1234")
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        res = client.delete(f"/api/tasks/{proc.pid}", headers={"X-Pin": "1234"})
        assert res.status_code == 200
        assert "Terminated" in res.json()["message"]
        proc.wait(timeout=3)
    finally:
        if proc.poll() is None:
            proc.kill()


def test_power_actions_mocked_and_guard() -> None:
    locked_client = _client(pin="1234", allow_shutdown=False)
    blocked = locked_client.post(
        "/api/power",
        headers={"X-Pin": "1234"},
        json={"action": "shutdown"},
    )
    assert blocked.status_code == 403

    client = _client(pin="1234", allow_shutdown=True)
    with patch("backend.power.subprocess.run") as mock_run:
        res = client.post(
            "/api/power",
            headers={"X-Pin": "1234"},
            json={"action": "restart"},
        )
        assert res.status_code == 200
        mock_run.assert_called_once_with(["shutdown", "/r", "/t", "3"], check=True)


def test_apps_discover_pin_launch_and_url(tmp_path: Path) -> None:
    from backend import apps as apps_mod

    temp_apps_file = tmp_path / "apps.json"
    client = _client(pin="1234")

    with patch.object(apps_mod, "APPS_FILE", temp_apps_file), patch(
        "backend.apps.os.startfile"
    ) as mock_start, patch("backend.apps.webbrowser.open") as mock_browser:
        res = client.get("/api/apps", headers={"X-Pin": "1234"})
        assert res.status_code == 200
        data = res.json()
        assert isinstance(data["pinned"], list)
        assert isinstance(data["discovered"], list)

        # Pin a custom URL and launch it
        pinned_res = client.post(
            "/api/apps/pin",
            headers={"X-Pin": "1234"},
            json={"name": "Docs", "target": "https://example.com"},
        )
        assert pinned_res.status_code == 200
        pinned_items = pinned_res.json()["pinned"]
        docs_item = next(x for x in pinned_items if x["name"] == "Docs")

        launch_url = client.post(
            "/api/apps/launch",
            headers={"X-Pin": "1234"},
            json={"id": docs_item["id"]},
        )
        assert launch_url.status_code == 200
        mock_browser.assert_called_once_with("https://example.com")

        # Reject launching arbitrary path outside Start Menu / pinned
        blocked = client.post(
            "/api/apps/launch",
            headers={"X-Pin": "1234"},
            json={"target": r"C:\Windows\System32\cmd.exe"},
        )
        assert blocked.status_code == 403
        mock_start.assert_not_called()

        # Unpin
        del_res = client.delete(f"/api/apps/{docs_item['id']}", headers={"X-Pin": "1234"})
        assert del_res.status_code == 200
        assert all(x["id"] != docs_item["id"] for x in del_res.json()["pinned"])

        # Open URL endpoint validation
        bad_url = client.post(
            "/api/apps/open-url",
            headers={"X-Pin": "1234"},
            json={"url": "ftp://invalid"},
        )
        assert bad_url.status_code == 400
