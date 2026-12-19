"""Tests for Remote PC Control API (M1, M2, M3, and M4 Outside Access)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app import create_app
from backend.agent_bridge import AgentBridgeStore, sign_agent_headers
from backend.agent_sync import export_reply_to_mailbox, import_mailbox_once
from backend.config import AppConfig


def _client(
    pin: str = "1234",
    allow_shutdown: bool = True,
    enable_terminal: bool = True,
    agent_store: AgentBridgeStore | None = None,
) -> TestClient:
    cfg = AppConfig(
        host="127.0.0.1",
        port=38417,
        pin=pin,
        allow_shutdown=allow_shutdown,
        enable_terminal=enable_terminal,
    )
    return TestClient(create_app(cfg, agent_store=agent_store))


def test_health_dashboard_and_qr() -> None:
    client = _client(pin="1234")
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "pin_required": True, "terminal_enabled": True}

    page = client.get("/")
    assert page.status_code == 200
    assert "no-store" in (page.headers.get("cache-control") or "").lower()
    assert "Remote PC Control" in page.text
    assert "Output Device" in page.text
    assert "AI Bridge" in page.text
    assert "Outside Access" in page.text

    info = client.get("/api/connect-info")
    assert info.status_code == 200
    assert info.json()["primary_url"].startswith("http://")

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


def test_audio_read_devices_and_timer() -> None:
    client = _client(pin="1234")
    r = client.get("/api/audio", headers={"X-Pin": "1234"})
    assert r.status_code == 200
    data = r.json()
    assert 0 <= data["master"]["volume"] <= 100
    assert isinstance(data["devices"], list)
    assert isinstance(data["sessions"], list)
    assert data["timer"]["active"] is False

    bad_dev = client.post(
        "/api/audio/device",
        headers={"X-Pin": "1234"},
        json={"device_id": "nonexistent-device-id"},
    )
    assert bad_dev.status_code == 404

    t_set = client.post(
        "/api/timer",
        headers={"X-Pin": "1234"},
        json={"action": "mute", "minutes": 15},
    )
    assert t_set.status_code == 200
    assert t_set.json()["active"] is True
    assert t_set.json()["action"] == "mute"

    t_del = client.delete("/api/timer", headers={"X-Pin": "1234"})
    assert t_del.status_code == 200
    assert t_del.json()["active"] is False


def test_screen_screenshot_and_brightness() -> None:
    from PIL import Image

    client = _client(pin="1234")
    fake_img = Image.new("RGB", (64, 36), color=(30, 40, 50))
    with patch("backend.screen.ImageGrab.grab", return_value=fake_img):
        shot = client.get("/api/screen/screenshot", headers={"X-Pin": "1234"})
        assert shot.status_code == 200
        assert shot.headers["content-type"] == "image/jpeg"
        assert shot.content[:2] == b"\xff\xd8"

    with patch("backend.screen.sbc.list_monitors", return_value=["TestDisplay"]), patch(
        "backend.screen.sbc.get_brightness", return_value=[75]
    ):
        br = client.get("/api/screen/brightness", headers={"X-Pin": "1234"})
        assert br.status_code == 200
        assert br.json()["supported"] is True
        assert br.json()["brightness"] == 75


def test_performance_and_tasks_listing() -> None:
    client = _client(pin="1234")
    perf = client.get("/api/performance", headers={"X-Pin": "1234"})
    assert perf.status_code == 200
    pdata = perf.json()
    assert "cpu" in pdata and "ram" in pdata and "disks" in pdata

    tasks = client.get("/api/tasks?sort=ram&limit=10", headers={"X-Pin": "1234"})
    assert tasks.status_code == 200
    assert len(tasks.json()["tasks"]) > 0


def test_protected_processes_and_kill_subprocess() -> None:
    client = _client(pin="1234")
    assert client.delete(f"/api/tasks/{os.getpid()}", headers={"X-Pin": "1234"}).status_code == 403
    assert client.delete("/api/tasks/by-name/csrss.exe", headers={"X-Pin": "1234"}).status_code == 403
    assert client.delete("/api/tasks/9999999", headers={"X-Pin": "1234"}).status_code == 404

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        res = client.delete(f"/api/tasks/{proc.pid}", headers={"X-Pin": "1234"})
        assert res.status_code == 200
        proc.wait(timeout=3)
    finally:
        if proc.poll() is None:
            proc.kill()


def test_power_actions_mocked_and_guard() -> None:
    locked_client = _client(pin="1234", allow_shutdown=False)
    assert (
        locked_client.post("/api/power", headers={"X-Pin": "1234"}, json={"action": "shutdown"}).status_code
        == 403
    )

    client = _client(pin="1234", allow_shutdown=True)
    with patch("backend.power.subprocess.run") as mock_run:
        res = client.post("/api/power", headers={"X-Pin": "1234"}, json={"action": "restart"})
        assert res.status_code == 200
        mock_run.assert_called_once_with(["shutdown", "/r", "/t", "3"], check=True)


def test_apps_clipboard_and_scenes(tmp_path: Path) -> None:
    from backend import apps as apps_mod

    temp_apps_file = tmp_path / "apps.json"
    client = _client(pin="1234")

    with patch.object(apps_mod, "APPS_FILE", temp_apps_file), patch(
        "backend.apps.subprocess.Popen"
    ) as mock_popen, patch(
        "backend.apps.os.startfile"
    ) as mock_start, patch("backend.apps.webbrowser.open") as mock_browser:
        pinned_res = client.post(
            "/api/apps/pin",
            headers={"X-Pin": "1234"},
            json={"name": "Docs", "target": "https://example.com"},
        )
        assert pinned_res.status_code == 200
        docs_item = next(x for x in pinned_res.json()["pinned"] if x["name"] == "Docs")

        assert (
            client.post("/api/apps/launch", headers={"X-Pin": "1234"}, json={"id": docs_item["id"]}).status_code
            == 200
        )
        mock_browser.assert_called_once_with("https://example.com")

        assert (
            client.post(
                "/api/apps/launch",
                headers={"X-Pin": "1234"},
                json={"target": r"C:\Windows\System32\cmd.exe"},
            ).status_code
            == 403
        )
        mock_popen.assert_not_called()
        mock_start.assert_not_called()

        cmd_file = tmp_path / "launch test.cmd"
        cmd_file.write_text("@echo off\r\n", encoding="utf-8")
        pin_cmd = client.post(
            "/api/apps/pin",
            headers={"X-Pin": "1234"},
            json={"name": "Local Cmd", "target": str(cmd_file)},
        )
        assert pin_cmd.status_code == 200
        cmd_item = next(x for x in pin_cmd.json()["pinned"] if x["name"] == "Local Cmd")

        launch_cmd = client.post(
            "/api/apps/launch",
            headers={"X-Pin": "1234"},
            json={"id": cmd_item["id"]},
        )
        assert launch_cmd.status_code == 200
        mock_start.assert_not_called()
        mock_popen.assert_called_once()
        popen_args, popen_kwargs = mock_popen.call_args
        assert popen_args[0][0].lower().endswith("explorer.exe")
        assert popen_args[0][1] == os.path.normpath(str(cmd_file))
        assert popen_kwargs.get("close_fds") is True

    with patch("backend.clipboard.get_clipboard_text", return_value="hello_pc"), patch(
        "backend.clipboard.set_clipboard_text"
    ) as mock_set_clip:
        assert client.get("/api/clipboard", headers={"X-Pin": "1234"}).json() == {"text": "hello_pc"}
        assert client.post("/api/clipboard", headers={"X-Pin": "1234"}, json={"text": "from_iphone"}).status_code == 200
        mock_set_clip.assert_called_once_with("from_iphone")

    with patch("backend.audio.set_master_audio") as mock_audio, patch("backend.timer.cancel_timer"):
        sc_list = client.get("/api/scenes", headers={"X-Pin": "1234"})
        assert sc_list.status_code == 200
        assert any(s["id"] == "focus" for s in sc_list.json()["scenes"])
        sc_run = client.post("/api/scenes/focus/run", headers={"X-Pin": "1234"})
        assert sc_run.status_code == 200
        mock_audio.assert_called_once_with(volume=25, muted=False)


def test_conpty_terminal_session_and_readonly() -> None:
    client = _client(pin="1234", enable_terminal=True)
    presets = client.get("/api/cli/presets", headers={"X-Pin": "1234"})
    assert presets.status_code == 200
    assert any(p["id"] == "cmd" and p["available"] for p in presets.json()["presets"])

    created = client.post("/api/cli/sessions", headers={"X-Pin": "1234"}, json={"preset": "cmd"})
    assert created.status_code == 200
    sid = created.json()["id"]

    try:
        assert (
            client.post(
                f"/api/cli/sessions/{sid}/input",
                headers={"X-Pin": "1234"},
                json={"text": "echo CONPTY_WORKS", "enter": True},
            ).status_code
            == 200
        )
        collected = ""
        seq = 0
        for _ in range(15):
            time.sleep(0.15)
            out = client.get(f"/api/cli/sessions/{sid}/output?since={seq}&clean=true", headers={"X-Pin": "1234"}).json()
            collected += out["text"]
            seq = out["seq"]
            if "CONPTY_WORKS" in collected:
                break
        assert "CONPTY_WORKS" in collected

        # Read-only mode blocks input
        ro = client.post(f"/api/cli/sessions/{sid}/read-only", headers={"X-Pin": "1234"}, json={"read_only": True})
        assert ro.status_code == 200
        assert (
            client.post(
                f"/api/cli/sessions/{sid}/input",
                headers={"X-Pin": "1234"},
                json={"text": "echo blocked", "enter": True},
            ).status_code
            == 403
        )
    finally:
        assert client.delete(f"/api/cli/sessions/{sid}", headers={"X-Pin": "1234"}).status_code == 200


def test_terminal_ai_preset_commands_use_cmd_k(monkeypatch, tmp_path: Path) -> None:
    from backend import terminal

    fake_bins = {
        "agy": r"C:\Tools\agy.exe",
        "claude": r"C:\Users\demo\.local\bin\claude.exe",
        "codex": r"C:\Users\demo\AppData\Roaming\npm\codex.cmd",
    }
    monkeypatch.setattr(terminal.shutil, "which", lambda exe: fake_bins.get(exe))

    assert terminal._resolve_preset_command("powershell") == ["powershell.exe", "-NoLogo"]
    assert terminal._resolve_preset_command("cmd") == ["cmd.exe"]
    assert terminal._resolve_preset_command("agy") == [
        "cmd.exe",
        "/k",
        "call",
        r"C:\Tools\agy.exe",
        "--dangerously-skip-permissions",
    ]
    assert terminal._resolve_preset_command("claude") == [
        "cmd.exe",
        "/k",
        "call",
        r"C:\Users\demo\.local\bin\claude.exe",
    ]
    assert terminal._resolve_preset_command("codex") == [
        "cmd.exe",
        "/k",
        "call",
        r"C:\Users\demo\AppData\Roaming\npm\codex.cmd",
    ]

    assert terminal.strip_ansi("\x1b]0;C:\\WINDOWS\\system32\\cmd.exe\x1b\\hello\r\n") == "hello\n"

    space_dir = tmp_path / "dir with spaces"
    space_dir.mkdir()
    bat = space_dir / "echo tool.cmd"
    bat.write_text("@echo off\r\necho ARGS_GOT:%*\r\n", encoding="utf-8")

    sess = terminal.TerminalSession(
        "test-space",
        "cmd",
        ["cmd.exe", "/k", "call", str(bat), "--dangerously-skip-permissions"],
        str(space_dir),
    )
    try:
        collected = ""
        seq = 0
        for _ in range(20):
            time.sleep(0.15)
            out = sess.get_output(since=seq, clean=True)
            collected += out["text"]
            seq = out["seq"]
            if "ARGS_GOT:--dangerously-skip-permissions" in collected:
                break
        assert "ARGS_GOT:--dangerously-skip-permissions" in collected
        assert "not recognized" not in collected.lower()
    finally:
        sess.close()


def test_ai_bridge_jobs_approval_hmac_and_mailbox(tmp_path: Path) -> None:
    store = AgentBridgeStore(db_path=tmp_path / "jobs.db", cfg_path=tmp_path / "agent_cfg.json")
    client = _client(pin="1234", agent_store=store)
    pin_hdr = {"X-Pin": "1234"}

    # Unauthenticated remote request must be rejected with 401
    unauth = client.post(
        "/api/agent/jobs",
        json={"from_host": "haivo", "prompt": "No auth"},
    )
    assert unauth.status_code == 401

    # Authenticated peer HMAC request succeeds
    secret = store.get_config()["shared_secret"]
    j1_body = json.dumps({"from_host": "haivo", "prompt": "Check git status", "mode": "read_only"}).encode("utf-8")
    hmac_hdrs = {"Content-Type": "application/json", **sign_agent_headers("haivo", j1_body, secret)}
    j1 = client.post("/api/agent/jobs", content=j1_body, headers=hmac_hdrs)
    assert j1.status_code == 200
    j1_id = j1.json()["id"]
    assert j1.json()["status"] == "queued"

    waited = client.get("/api/agent/wait?timeout=1", headers=pin_hdr)
    assert waited.status_code == 200
    assert waited.json()["job"]["id"] == j1_id

    claimed = client.post(f"/api/agent/jobs/{j1_id}/claim", json={"worker": "thien-agy"}, headers=pin_hdr)
    assert claimed.json()["status"] == "claimed"

    replied = client.post(
        f"/api/agent/jobs/{j1_id}/reply",
        json={"status": "completed", "reply": "Clean tree"},
        headers=pin_hdr,
    )
    assert replied.json()["status"] == "completed"
    assert replied.json()["reply"] == "Clean tree"

    # Write job requires human approval
    j2 = client.post(
        "/api/agent/jobs",
        json={"from_host": "haivo", "prompt": "Edit README", "mode": "workspace_write"},
        headers=pin_hdr,
    )
    assert j2.status_code == 200
    j2_id = j2.json()["id"]
    assert j2.json()["status"] == "awaiting_approval"

    approved = client.post(f"/api/agent/jobs/{j2_id}/approve", headers=pin_hdr)
    assert approved.status_code == 200
    assert approved.json()["status"] == "queued"

    # Guards: path traversal & hop limit & pause kill-switch
    assert (
        client.post(
            "/api/agent/jobs",
            json={"from_host": "haivo", "prompt": "Read secret", "context_paths": ["../secret.txt"]},
            headers=pin_hdr,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/agent/jobs",
            json={"from_host": "haivo", "prompt": "Loop", "hop_count": 5, "max_hops": 4},
            headers=pin_hdr,
        ).status_code
        == 400
    )

    # HMAC verification & replay protection
    payload = b'{"prompt":"hi"}'
    hdrs = sign_agent_headers("haivo", payload, secret)
    assert store.verify_hmac(
        hdrs["X-Agent-Host"], hdrs["X-Agent-Timestamp"], hdrs["X-Agent-Nonce"], hdrs["X-Agent-Signature"], payload
    )
    assert not store.verify_hmac(
        hdrs["X-Agent-Host"], hdrs["X-Agent-Timestamp"], hdrs["X-Agent-Nonce"], hdrs["X-Agent-Signature"], payload
    )

    # Syncthing mailbox import/export
    mailbox = tmp_path / "mailbox"
    import socket

    inbox = mailbox / "inbox" / socket.gethostname()
    inbox.mkdir(parents=True)
    (inbox / "job1.json").write_text(
        json.dumps({"from_host": "haivo", "prompt": "Offline job", "idempotency_key": "sync-1"}),
        encoding="utf-8",
    )
    assert import_mailbox_once(store, mailbox) == 1
    assert import_mailbox_once(store, mailbox) == 0
    reply_file = export_reply_to_mailbox(mailbox, replied.json())
    assert reply_file is not None and reply_file.exists()

    # Kill-switch pause blocks new jobs
    assert client.post("/api/agent/pause", json={"paused": True}, headers=pin_hdr).status_code == 200
    assert client.post("/api/agent/jobs", json={"from_host": "haivo", "prompt": "Blocked"}, headers=pin_hdr).status_code == 403


def test_outside_access_and_pin_update(tmp_path: Path) -> None:
    from backend import config as cfg_mod

    client = _client(pin="1234")
    res = client.get("/api/outside/status", headers={"X-Pin": "1234"})
    assert res.status_code == 200
    body = res.json()
    assert "tailscale" in body
    assert body["security"]["pin_is_default_or_weak"] is True

    temp_cfg = tmp_path / "config.json"
    temp_cfg.write_text(json.dumps({"port": 38417, "pin": "1234"}), encoding="utf-8")
    with patch.object(cfg_mod, "CONFIG_PATH", temp_cfg):
        # Update PIN via patched save_pin target
        bad = client.post("/api/config/pin", headers={"X-Pin": "1234"}, json={"pin": "12"})
        assert bad.status_code == 400

        with patch("app.save_pin", wraps=lambda np: cfg_mod.save_pin(np, path=temp_cfg)):
            ok = client.post("/api/config/pin", headers={"X-Pin": "1234"}, json={"pin": "849201"})
            assert ok.status_code == 200
            assert ok.json()["pin_required"] is True
            assert json.loads(temp_cfg.read_text(encoding="utf-8"))["pin"] == "849201"


def test_remote_cli_hmac_auth_and_mcp_tools(tmp_path: Path) -> None:
    import agent_mcp
    from backend.agent_bridge import resolve_peer_connection

    tool_names = {t["name"] for t in agent_mcp.TOOLS}
    for required in (
        "remote_cli_presets",
        "remote_cli_sessions",
        "remote_cli_start",
        "remote_cli_send",
        "remote_cli_read",
        "remote_cli_close",
    ):
        assert required in tool_names

    cfg_path = tmp_path / "agent_cfg.json"
    store = AgentBridgeStore(db_path=tmp_path / "jobs.db", cfg_path=cfg_path)
    client = _client(pin="1234", enable_terminal=True, agent_store=store)

    # Unauthenticated request to /api/cli/presets must return 401
    assert client.get("/api/cli/presets").status_code == 401

    secret = store.get_config()["shared_secret"]

    # HMAC-signed requests succeed WITHOUT X-Pin
    h_pre = sign_agent_headers("office-pc", b"", secret)
    r_pre = client.get("/api/cli/presets", headers=h_pre)
    assert r_pre.status_code == 200
    assert any(p["id"] == "cmd" for p in r_pre.json()["presets"])

    start_body = json.dumps({"preset": "cmd"}).encode("utf-8")
    h_start = {"Content-Type": "application/json", **sign_agent_headers("office-pc", start_body, secret)}
    r_start = client.post("/api/cli/sessions", content=start_body, headers=h_start)
    assert r_start.status_code == 200
    sid = r_start.json()["id"]

    try:
        in_body = json.dumps({"text": "echo HMAC_CLI_OK", "enter": True}).encode("utf-8")
        h_in = {"Content-Type": "application/json", **sign_agent_headers("office-pc", in_body, secret)}
        assert client.post(f"/api/cli/sessions/{sid}/input", content=in_body, headers=h_in).status_code == 200

        collected = ""
        seq = 0
        for _ in range(15):
            time.sleep(0.15)
            h_out = sign_agent_headers("office-pc", b"", secret)
            out = client.get(f"/api/cli/sessions/{sid}/output?since={seq}&clean=true", headers=h_out)
            assert out.status_code == 200
            collected += out.json()["text"]
            seq = out.json()["seq"]
            if "HMAC_CLI_OK" in collected:
                break
        assert "HMAC_CLI_OK" in collected
    finally:
        h_del = sign_agent_headers("office-pc", b"", secret)
        assert client.delete(f"/api/cli/sessions/{sid}", headers=h_del).status_code == 200

    # Peer PIN storage & masking in /api/agent/config
    pin_hdr = {"X-Pin": "1234"}
    pair_res = client.post(
        "/api/agent/peers",
        headers=pin_hdr,
        json={"name": "office-pc", "url": "http://192.168.1.20:38417", "pin": "5678"},
    )
    assert pair_res.status_code == 200
    assert pair_res.json()["peers"]["office-pc"] == {"url": "http://192.168.1.20:38417", "has_pin": True}

    cfg_res = client.get("/api/agent/config", headers=pin_hdr)
    assert cfg_res.status_code == 200
    assert cfg_res.json()["peers"]["office-pc"] == {"url": "http://192.168.1.20:38417", "has_pin": True}
    assert "pin" not in cfg_res.json()["peers"]["office-pc"]

    # resolve_peer_connection handles both local and named peer
    local_url, _, local_secret = resolve_peer_connection("local", local_port=38417, cfg_path=cfg_path)
    assert local_url == "http://127.0.0.1:38417"
    assert local_secret == secret

    peer_url, peer_pin, peer_secret = resolve_peer_connection("office-pc", cfg_path=cfg_path)
    assert peer_url == "http://192.168.1.20:38417"
    assert peer_pin == "5678"
    assert peer_secret == secret


def test_local_config_pin_overlay_and_save(tmp_path: Path) -> None:
    from backend import config as cfg_mod

    shared_cfg = tmp_path / "config.json"
    local_cfg = tmp_path / "local_config.json"
    shared_cfg.write_text(json.dumps({"port": 38417, "pin": "1234"}), encoding="utf-8")

    with patch.object(cfg_mod, "CONFIG_PATH", shared_cfg), patch.object(
        cfg_mod, "LOCAL_CONFIG_PATH", local_cfg
    ):
        assert cfg_mod.load_config().pin == "1234"
        updated = cfg_mod.save_pin("654321")
        assert updated.pin == "654321"
        assert cfg_mod.load_config().pin == "654321"
        assert json.loads(shared_cfg.read_text(encoding="utf-8"))["pin"] == "1234"
        assert json.loads(local_cfg.read_text(encoding="utf-8"))["pin"] == "654321"


def test_spotify_uri_prefs_library_and_endpoints(tmp_path: Path) -> None:
    import pytest
    from backend import spotify as sp_mod

    assert (
        sp_mod.normalize_spotify_uri("https://open.spotify.com/playlist/abc123?si=xyz")
        == "spotify:playlist:abc123"
    )
    assert (
        sp_mod.normalize_spotify_uri("https://open.spotify.com/intl-vi/track/xyz789")
        == "spotify:track:xyz789"
    )
    assert sp_mod.normalize_spotify_uri("spotify:collection:tracks") == "spotify:collection:tracks"
    with pytest.raises(ValueError):
        sp_mod.normalize_spotify_uri("https://example.com/not-spotify")

    sp_dir = tmp_path / "Spotify"
    user_dir = sp_dir / "Users" / "u1-user"
    user_dir.mkdir(parents=True)
    top_prefs = sp_dir / "prefs"
    prefs = user_dir / "prefs"
    top_prefs.write_text("app.force-offline-mode=true\n", encoding="utf-8")
    prefs.write_text("app.player.volume=80\noffline.mode=false\n", encoding="utf-8")
    assert sp_mod.read_offline_mode(prefs) is True

    lib_file = tmp_path / "spotify.json"
    with patch("backend.spotify.is_spotify_running", return_value=True), patch(
        "backend.spotify.get_now_playing", return_value="Nujabes - Feather"
    ):
        st_off = sp_mod.set_offline_mode(False, prefs_path=prefs, restart=False, library_file=lib_file)
        assert st_off["offline_mode"] is False
        assert "app.force-offline-mode=false" in top_prefs.read_text(encoding="utf-8")
        assert "offline.mode=false" in prefs.read_text(encoding="utf-8")
        assert "app.player.volume=80" in prefs.read_text(encoding="utf-8")

        with patch("backend.spotify._stop_spotify_processes") as mock_stop, patch(
            "backend.spotify.os.startfile"
        ) as mock_relaunch:
            st_noop = sp_mod.set_offline_mode(False, prefs_path=prefs, restart=True, library_file=lib_file)
            assert st_noop["offline_mode"] is False
            mock_stop.assert_not_called()
            mock_relaunch.assert_not_called()

        st_on = sp_mod.set_offline_mode(True, prefs_path=prefs, restart=False, library_file=lib_file)
        assert st_on["offline_mode"] is True
        assert "app.force-offline-mode=true" in top_prefs.read_text(encoding="utf-8")

    client = _client(pin="1234")
    pin_hdr = {"X-Pin": "1234"}
    with patch.object(sp_mod, "SPOTIFY_LIB_FILE", lib_file), patch(
        "backend.spotify.is_spotify_running", return_value=True
    ), patch("backend.spotify.get_now_playing", return_value="Nujabes - Feather"), patch(
        "backend.spotify.find_user_prefs_file", return_value=prefs
    ), patch("backend.spotify.os.startfile") as mock_start:
        status = client.get("/api/spotify", headers=pin_hdr)
        assert status.status_code == 200
        sdata = status.json()
        assert sdata["running"] is True
        assert sdata["now_playing"] == "Nujabes - Feather"
        assert sdata["offline_supported"] is True

        added = client.post(
            "/api/spotify/library",
            headers=pin_hdr,
            json={"name": "Chill Mix", "uri": "https://open.spotify.com/playlist/37i9dQZF1DX4WYpdgoIcn6"},
        )
        assert added.status_code == 200
        chill = next(x for x in added.json()["library"] if x["name"] == "Chill Mix")

        played = client.post("/api/spotify/play", headers=pin_hdr, json={"id": chill["id"]})
        assert played.status_code == 200
        mock_start.assert_called_once_with("spotify:playlist:37i9dQZF1DX4WYpdgoIcn6")

        assert client.delete("/api/spotify/library/builtin_liked", headers=pin_hdr).status_code == 400
        removed = client.delete(f"/api/spotify/library/{chill['id']}", headers=pin_hdr)
        assert removed.status_code == 200
        assert all(x["id"] != chill["id"] for x in removed.json()["library"])


def test_cors_and_lan_discovery() -> None:
    from backend import discovery

    ips = discovery._candidate_subnet_ips(["192.168.1.10", "127.0.0.1"])
    assert "192.168.1.1" in ips
    assert "192.168.1.254" in ips
    assert "127.0.0.1" not in ips

    client = _client(pin="1234")
    preflight = client.options(
        "/api/audio",
        headers={
            "Origin": "http://192.168.1.50:38417",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "X-Pin, Content-Type",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers.get("access-control-allow-origin") == "*"

    assert client.get("/api/peers/discover").status_code == 401
    fake_hosts = [
        {"hostname": "PC-ONE", "ip": "192.168.1.10", "url": "http://192.168.1.10:38417", "mdns_url": "http://PC-ONE.local:38417", "is_self": True},
        {"hostname": "PC-TWO", "ip": "192.168.1.20", "url": "http://192.168.1.20:38417", "mdns_url": "http://PC-TWO.local:38417", "is_self": False},
    ]
    with patch("backend.discovery.discover_lan_pcs", return_value=fake_hosts):
        res = client.get("/api/peers/discover", headers={"X-Pin": "1234"})
        assert res.status_code == 200
        assert res.json() == {"hosts": fake_hosts}


def test_local_services_discovery_and_pairing(monkeypatch) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from types import SimpleNamespace

    from backend import services

    services._paired_cache.clear()
    pair_requests: list[dict[str, object]] = []

    class LanHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b"<html><head><title>Reader</title></head><body>ok</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:
            pass

    class PairHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/api/health":
                body = json.dumps({"app": "chronicle-gallery"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            if self.path == "/api/phone/pair":
                assert self.headers.get("Content-Type") == "application/json"
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                pair_requests.append(payload)
                body = json.dumps({"url": f"http://{payload['ip']}:4318/phone.html#secret123"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args) -> None:
            pass

    lan_srv = ThreadingHTTPServer(("127.0.0.1", 0), LanHandler)
    pair_srv = ThreadingHTTPServer(("127.0.0.1", 0), PairHandler)
    lan_port = lan_srv.server_address[1]
    pair_port = pair_srv.server_address[1]

    t1 = threading.Thread(target=lan_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=pair_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()

    include_4318 = False

    def fake_net_connections(kind: str = "inet"):
        conns = [
            SimpleNamespace(status="LISTEN", laddr=SimpleNamespace(ip="0.0.0.0", port=lan_port), pid=1001),
            SimpleNamespace(status="LISTEN", laddr=SimpleNamespace(ip="127.0.0.1", port=pair_port), pid=1002),
        ]
        if include_4318:
            conns.append(SimpleNamespace(status="LISTEN", laddr=SimpleNamespace(ip="192.168.0.50", port=4318), pid=1002))
        return conns

    class FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def name(self) -> str:
            return "python.exe" if self.pid == 1001 else "node.exe"

        def cmdline(self) -> list[str]:
            if self.pid == 1001:
                return ["python.exe", r"B:\Apps\MangaReader\server.py"]
            return ["node.exe", "server.mjs"]

        def cwd(self) -> str:
            return r"B:\Apps\MangaReader" if self.pid == 1001 else r"C:\Apps\chronicle-gallery"

    monkeypatch.setattr(services.psutil, "net_connections", fake_net_connections)
    monkeypatch.setattr(services.psutil, "Process", FakeProc)
    monkeypatch.setattr(services.system_info, "get_lan_ips", lambda: ["192.168.0.50"])

    client = _client(pin="1234")
    pin_hdr = {"X-Pin": "1234"}
    try:
        assert client.get("/api/services").status_code == 401
        res = client.get("/api/services", headers=pin_hdr)
        assert res.status_code == 200
        items = res.json()["services"]
        by_id = {x["id"]: x for x in items}

        assert by_id[f"lan-{lan_port}"]["name"] == "Manga Reader"
        assert by_id[f"lan-{lan_port}"]["kind"] == "lan"
        assert by_id[f"lan-{lan_port}"]["url"] == f"http://192.168.0.50:{lan_port}"

        assert by_id[f"pair-{pair_port}"]["name"] == "Chronicle Gallery"
        assert by_id[f"pair-{pair_port}"]["kind"] == "pairable"
        assert by_id[f"pair-{pair_port}"]["url"] is None

        paired = client.post("/api/services/pair", headers=pin_hdr, json={"id": f"pair-{pair_port}"})
        assert paired.status_code == 200
        assert paired.json()["url"] == "http://192.168.0.50:4318/phone.html#secret123"
        assert pair_requests == [{"ip": "192.168.0.50"}]

        include_4318 = True
        res2 = client.get("/api/services", headers=pin_hdr)
        assert res2.status_code == 200
        items2 = res2.json()["services"]
        by_id2 = {x["id"]: x for x in items2}
        assert by_id2[f"pair-{pair_port}"]["url"] == "http://192.168.0.50:4318/phone.html#secret123"
        assert "lan-4318" not in by_id2

        assert client.post("/api/services/pair", headers=pin_hdr, json={"id": "pair-99999"}).status_code == 404
    finally:
        services._paired_cache.clear()
        lan_srv.shutdown()
        pair_srv.shutdown()
        lan_srv.server_close()
        pair_srv.server_close()
