"""FastAPI server for Remote PC Control."""

from __future__ import annotations

import hmac
import io
import os
import socket
import sys
import traceback
from pathlib import Path
from typing import TextIO

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
INDEX_HTML = BASE_DIR / "static" / "index.html"
_STDIO_LOG_STREAM: TextIO | None = None
_STDIO_LOG_PATH: Path | None = None


def _ensure_stdio_for_pythonw() -> Path | None:
    """Redirect None stdout/stderr (pythonw.exe) to a persistent log file."""
    global _STDIO_LOG_STREAM, _STDIO_LOG_PATH
    if _STDIO_LOG_PATH is not None:
        return _STDIO_LOG_PATH
    if sys.stdout is not None and sys.stderr is not None:
        return None
    log_dir = Path(os.environ.get("LOCALAPPDATA", str(BASE_DIR))) / "RemotePCControl"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "server.log"
    stream = open(log_path, "a", encoding="utf-8", buffering=1)
    _STDIO_LOG_STREAM = stream
    _STDIO_LOG_PATH = log_path
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream
    return log_path


_ensure_stdio_for_pythonw()

import segno
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from backend import (
    apps,
    audio,
    clipboard,
    discovery,
    outside,
    power,
    scenes,
    screen,
    services,
    spotify,
    system_info,
    terminal,
    timer,
)
from backend.agent_bridge import AgentBridgeStore, get_store
from backend.agent_routes import create_agent_router
from backend.agent_sync import start_mailbox_watcher
from backend.config import AppConfig, load_config, save_pin


class MasterAudioRequest(BaseModel):
    volume: int | None = Field(default=None, ge=0, le=100)
    muted: bool | None = None


class AudioDeviceRequest(BaseModel):
    device_id: str = Field(min_length=1, max_length=300)


class AppAudioRequest(BaseModel):
    name: str = Field(min_length=1)
    volume: int | None = Field(default=None, ge=0, le=100)
    muted: bool | None = None


class MediaRequest(BaseModel):
    action: audio.MediaAction


class TimerRequest(BaseModel):
    action: timer.TimerAction
    minutes: int = Field(ge=1, le=720)


class BrightnessRequest(BaseModel):
    brightness: int = Field(ge=0, le=100)


class PowerRequest(BaseModel):
    action: power.PowerAction


class PinAppRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    target: str = Field(min_length=1, max_length=500)


class LaunchAppRequest(BaseModel):
    id: str | None = None
    target: str | None = None


class OpenUrlRequest(BaseModel):
    url: str = Field(min_length=4, max_length=2000)


class PairServiceRequest(BaseModel):
    id: str = Field(min_length=1, max_length=64)


class ClipboardRequest(BaseModel):
    text: str = Field(max_length=20000)


class TerminalCreateRequest(BaseModel):
    preset: str = Field(default="powershell")
    cwd: str | None = None


class TerminalInputRequest(BaseModel):
    text: str = Field(default="", max_length=4000)
    key: str | None = None
    enter: bool = False


class TerminalReadOnlyRequest(BaseModel):
    read_only: bool


class UpdatePinRequest(BaseModel):
    pin: str = Field(max_length=32)


class SpotifyOfflineRequest(BaseModel):
    enabled: bool


class SpotifyPlayRequest(BaseModel):
    id: str | None = None
    uri: str | None = None


class SpotifyLibraryRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    uri: str = Field(min_length=5, max_length=500)


def _execute_timer_action(action: timer.TimerAction) -> None:
    if action == "mute":
        audio.set_master_audio(muted=True)
    elif action == "pause":
        audio.send_media_key("play_pause")
    elif action == "screen_off":
        power.execute_power_action("screen_off")
    elif action == "sleep":
        power.execute_power_action("sleep")


def create_app(
    cfg: AppConfig | None = None,
    agent_store: AgentBridgeStore | None = None,
) -> FastAPI:
    """Create configured FastAPI application."""
    runtime_cfg = cfg or load_config()
    application = FastAPI(title="Remote PC Control", version="2.0.0")
    application.state.config = runtime_cfg
    store = agent_store or get_store()

    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def verify_pin(x_pin: str = Header(default="")) -> None:
        expected = application.state.config.pin
        if not expected:
            return
        if not hmac.compare_digest(x_pin, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing PIN.")

    async def verify_cli_access(
        request: Request,
        x_pin: str = Header(default=""),
        x_agent_host: str = Header(default=""),
        x_agent_timestamp: str = Header(default=""),
        x_agent_nonce: str = Header(default=""),
        x_agent_signature: str = Header(default=""),
    ) -> None:
        expected = application.state.config.pin
        if not expected or (x_pin and hmac.compare_digest(x_pin, expected)):
            return
        body = await request.body()
        if store.verify_hmac(x_agent_host, x_agent_timestamp, x_agent_nonce, x_agent_signature, body):
            return
        raise HTTPException(status_code=401, detail="Invalid or missing PIN.")

    def require_terminal_enabled() -> None:
        if not application.state.config.enable_terminal:
            raise HTTPException(status_code=403, detail="Terminal console is disabled in config.json.")

    application.include_router(
        create_agent_router(
            get_expected_pin=lambda: application.state.config.pin,
            store_provider=lambda: store,
        )
    )

    @application.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        if not INDEX_HTML.exists():
            raise HTTPException(status_code=404, detail="Dashboard UI not found.")
        return FileResponse(
            INDEX_HTML,
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
            },
        )

    @application.get("/api/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "pin_required": bool(application.state.config.pin),
            "terminal_enabled": bool(application.state.config.enable_terminal),
        }

    @application.get("/api/connect-info")
    def connect_info() -> dict[str, object]:
        port = application.state.config.port
        hostname = socket.gethostname()
        ips = system_info.get_lan_ips()
        lan_urls = [f"http://{ip}:{port}" for ip in ips]
        mdns_url = f"http://{hostname}.local:{port}"
        primary_url = lan_urls[0] if lan_urls else f"http://127.0.0.1:{port}"
        return {
            "hostname": hostname,
            "port": port,
            "primary_url": primary_url,
            "lan_urls": lan_urls,
            "mdns_url": mdns_url,
        }

    @application.get("/api/qr.svg", include_in_schema=False)
    def connect_qr(url: str = Query(default="")) -> Response:
        if not url:
            info = connect_info()
            url = str(info["primary_url"])
        buf = io.BytesIO()
        qr = segno.make(url)
        qr.save(buf, kind="svg", scale=5, border=2, dark="#1d2324", light="#f8f6f1")
        return Response(content=buf.getvalue(), media_type="image/svg+xml")

    @application.get("/api/peers/discover", dependencies=[Depends(verify_pin)])
    def discover_peers() -> dict[str, object]:
        return {"hosts": discovery.discover_lan_pcs(port=application.state.config.port)}

    # --- M1 & M2: AUDIO + TIMER ---
    @application.get("/api/audio", dependencies=[Depends(verify_pin)])
    def get_audio() -> dict[str, object]:
        try:
            state = audio.get_audio_state()
            state["timer"] = timer.get_timer_status()
            return state
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.post("/api/audio/master", dependencies=[Depends(verify_pin)])
    def update_master_audio(body: MasterAudioRequest) -> dict[str, object]:
        try:
            state = audio.set_master_audio(volume=body.volume, muted=body.muted)
            state["timer"] = timer.get_timer_status()
            return state
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.post("/api/audio/device", dependencies=[Depends(verify_pin)])
    def switch_audio_device(body: AudioDeviceRequest) -> dict[str, object]:
        try:
            state = audio.set_default_output_device(body.device_id)
            state["timer"] = timer.get_timer_status()
            return state
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.post("/api/audio/app", dependencies=[Depends(verify_pin)])
    def update_app_audio(body: AppAudioRequest) -> dict[str, object]:
        try:
            state = audio.set_app_audio(name=body.name, volume=body.volume, muted=body.muted)
            state["timer"] = timer.get_timer_status()
            return state
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.post("/api/audio/media", dependencies=[Depends(verify_pin)])
    def trigger_media(body: MediaRequest) -> dict[str, str]:
        try:
            return audio.send_media_key(body.action)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.get("/api/timer", dependencies=[Depends(verify_pin)])
    def read_timer() -> dict[str, object]:
        return timer.get_timer_status()

    @application.post("/api/timer", dependencies=[Depends(verify_pin)])
    def set_timer(body: TimerRequest) -> dict[str, object]:
        try:
            return timer.schedule_timer(body.action, body.minutes, _execute_timer_action)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.delete("/api/timer", dependencies=[Depends(verify_pin)])
    def clear_timer() -> dict[str, object]:
        return timer.cancel_timer()

    # --- M2: SCREENSHOT & BRIGHTNESS ---
    @application.get("/api/screen/screenshot", dependencies=[Depends(verify_pin)])
    def get_screenshot(
        max_width: int = Query(default=1280, ge=480, le=2560),
        quality: int = Query(default=72, ge=30, le=95),
    ) -> Response:
        try:
            jpeg_bytes = screen.capture_screenshot_jpeg(max_width=max_width, quality=quality)
            return Response(content=jpeg_bytes, media_type="image/jpeg")
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.get("/api/screen/brightness", dependencies=[Depends(verify_pin)])
    def read_brightness() -> dict[str, object]:
        return screen.get_brightness_state()

    @application.post("/api/screen/brightness", dependencies=[Depends(verify_pin)])
    def update_brightness(body: BrightnessRequest) -> dict[str, object]:
        try:
            return screen.set_brightness(body.brightness)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    # --- M1: PERFORMANCE & TASKS ---
    @application.get("/api/performance", dependencies=[Depends(verify_pin)])
    def get_performance() -> dict[str, object]:
        return system_info.get_performance()

    @application.get("/api/tasks", dependencies=[Depends(verify_pin)])
    def get_tasks(
        q: str = Query(default=""),
        sort: str = Query(default="ram"),
        limit: int = Query(default=80, ge=1, le=200),
        grouped: bool = Query(default=False),
    ) -> dict[str, object]:
        return system_info.list_tasks(query=q, sort_by=sort, limit=limit, group_by_app=grouped)

    @application.delete("/api/tasks/by-name/{name}", dependencies=[Depends(verify_pin)])
    def delete_task_by_name(name: str) -> dict[str, object]:
        try:
            return system_info.kill_app_by_name(name)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.delete("/api/tasks/{pid}", dependencies=[Depends(verify_pin)])
    def delete_task(pid: int) -> dict[str, object]:
        try:
            return system_info.kill_task(pid)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    # --- M1 & M3: POWER, APPS, CLIPBOARD, SCENES ---
    @application.post("/api/power", dependencies=[Depends(verify_pin)])
    def trigger_power(body: PowerRequest) -> dict[str, str]:
        try:
            return power.execute_power_action(
                body.action,
                allow_shutdown=application.state.config.allow_shutdown,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.get("/api/apps", dependencies=[Depends(verify_pin)])
    def get_apps(q: str = Query(default="")) -> dict[str, object]:
        return apps.list_apps(query=q)

    @application.post("/api/apps/pin", dependencies=[Depends(verify_pin)])
    def pin_app_endpoint(body: PinAppRequest) -> dict[str, object]:
        try:
            pinned = apps.pin_app(name=body.name, target=body.target)
            return {"status": "ok", "pinned": pinned}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.delete("/api/apps/{app_id}", dependencies=[Depends(verify_pin)])
    def unpin_app_endpoint(app_id: str) -> dict[str, object]:
        try:
            pinned = apps.unpin_app(app_id=app_id)
            return {"status": "ok", "pinned": pinned}
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @application.post("/api/apps/launch", dependencies=[Depends(verify_pin)])
    def launch_app_endpoint(body: LaunchAppRequest) -> dict[str, str]:
        try:
            return apps.launch_target(app_id=body.id, target=body.target)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.post("/api/apps/open-url", dependencies=[Depends(verify_pin)])
    def open_url_endpoint(body: OpenUrlRequest) -> dict[str, str]:
        try:
            return apps.open_url(body.url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.get("/api/services", dependencies=[Depends(verify_pin)])
    def get_local_services(request: Request) -> dict[str, object]:
        return {
            "services": services.list_local_services(
                exclude_port=application.state.config.port,
                preferred_ip=request.url.hostname,
            )
        }

    @application.post("/api/services/pair", dependencies=[Depends(verify_pin)])
    def pair_service_endpoint(body: PairServiceRequest, request: Request) -> dict[str, object]:
        try:
            return services.pair_local_service(
                service_id=body.id,
                preferred_ip=request.url.hostname,
                exclude_port=application.state.config.port,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.get("/api/clipboard", dependencies=[Depends(verify_pin)])
    def read_clipboard() -> dict[str, str]:
        try:
            return {"text": clipboard.get_clipboard_text()}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.post("/api/clipboard", dependencies=[Depends(verify_pin)])
    def write_clipboard(body: ClipboardRequest) -> dict[str, str]:
        try:
            clipboard.set_clipboard_text(body.text)
            return {"status": "ok", "message": "Copied text to PC clipboard."}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.get("/api/scenes", dependencies=[Depends(verify_pin)])
    def get_scenes() -> dict[str, object]:
        return {"scenes": scenes.list_scenes()}

    @application.post("/api/scenes/{scene_id}/run", dependencies=[Depends(verify_pin)])
    def trigger_scene(scene_id: str) -> dict[str, object]:
        try:
            return scenes.run_scene(scene_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    # --- M3: LIVE CONPTY TERMINAL & AI CLI CONSOLE ---
    @application.get("/api/cli/presets", dependencies=[Depends(verify_cli_access), Depends(require_terminal_enabled)])
    def get_cli_presets() -> dict[str, object]:
        return {"presets": terminal.list_presets()}

    @application.get("/api/cli/sessions", dependencies=[Depends(verify_cli_access), Depends(require_terminal_enabled)])
    def get_cli_sessions() -> dict[str, object]:
        return {"sessions": terminal.list_sessions()}

    @application.post("/api/cli/sessions", dependencies=[Depends(verify_cli_access), Depends(require_terminal_enabled)])
    def create_cli_session(body: TerminalCreateRequest) -> dict[str, object]:
        try:
            return terminal.create_session(preset=body.preset, cwd=body.cwd)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc

    @application.get("/api/cli/sessions/{session_id}/output", dependencies=[Depends(verify_cli_access), Depends(require_terminal_enabled)])
    def read_cli_output(
        session_id: str,
        since: int = Query(default=0, ge=0),
        clean: bool = Query(default=True),
    ) -> dict[str, object]:
        try:
            return terminal.get_session_output(session_id, since=since, clean=clean)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @application.post("/api/cli/sessions/{session_id}/input", dependencies=[Depends(verify_cli_access), Depends(require_terminal_enabled)])
    def write_cli_input(session_id: str, body: TerminalInputRequest) -> dict[str, object]:
        try:
            return terminal.send_session_input(session_id, text=body.text, key=body.key, enter=body.enter)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.post("/api/cli/sessions/{session_id}/read-only", dependencies=[Depends(verify_cli_access), Depends(require_terminal_enabled)])
    def toggle_cli_readonly(session_id: str, body: TerminalReadOnlyRequest) -> dict[str, object]:
        try:
            return terminal.set_session_read_only(session_id, body.read_only)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @application.delete("/api/cli/sessions/{session_id}", dependencies=[Depends(verify_cli_access), Depends(require_terminal_enabled)])
    def delete_cli_session(session_id: str) -> dict[str, str]:
        try:
            return terminal.close_session(session_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # --- M4: OUTSIDE ACCESS ONLY ---
    @application.get("/api/outside/status", dependencies=[Depends(verify_pin)])
    def outside_status() -> dict[str, object]:
        cfg_now = application.state.config
        return outside.get_outside_status(port=cfg_now.port, pin=cfg_now.pin)

    @application.post("/api/config/pin", dependencies=[Depends(verify_pin)])
    def update_config_pin(body: UpdatePinRequest) -> dict[str, object]:
        new_pin = body.pin.strip()
        if len(new_pin) > 0 and len(new_pin) < 4:
            raise HTTPException(status_code=400, detail="PIN must be at least 4 characters (or empty to disable).")
        updated = save_pin(new_pin)
        application.state.config = updated
        return {"status": "ok", "pin_required": bool(updated.pin)}

    # --- ZERO-SETUP LOCAL SPOTIFY CONTROLLER ---
    @application.get("/api/spotify", dependencies=[Depends(verify_pin)])
    def read_spotify_status() -> dict[str, object]:
        return spotify.get_spotify_status()

    @application.post("/api/spotify/offline", dependencies=[Depends(verify_pin)])
    def toggle_spotify_offline(body: SpotifyOfflineRequest) -> dict[str, object]:
        try:
            return spotify.set_offline_mode(body.enabled)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.post("/api/spotify/play", dependencies=[Depends(verify_pin)])
    def play_spotify_item(body: SpotifyPlayRequest) -> dict[str, str]:
        try:
            return spotify.play_spotify(item_id=body.id, uri=body.uri)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.post("/api/spotify/library", dependencies=[Depends(verify_pin)])
    def add_spotify_item(body: SpotifyLibraryRequest) -> dict[str, object]:
        try:
            return {"status": "ok", "library": spotify.add_library_item(body.name, body.uri)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.delete("/api/spotify/library/{item_id}", dependencies=[Depends(verify_pin)])
    def remove_spotify_item(item_id: str) -> dict[str, object]:
        try:
            return {"status": "ok", "library": spotify.remove_library_item(item_id)}
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return application


app = create_app()


if __name__ == "__main__":
    log_path = _ensure_stdio_for_pythonw()
    try:
        cfg = load_config()
        start_mailbox_watcher(get_store())
        ips = system_info.get_lan_ips()
        print("=" * 56)
        print("  Remote PC Control is running!")
        for ip in ips:
            print(f"  iPhone / LAN URL : http://{ip}:{cfg.port}")
        print(f"  Local URL        : http://127.0.0.1:{cfg.port}")
        print(f"  PIN protection   : {'ENABLED' if cfg.pin else 'DISABLED'}")
        print("=" * 56)
        uvicorn.run(
            app,
            host=cfg.host,
            port=cfg.port,
            log_level="warning",
            use_colors=False,
            log_config=None,
        )
    except KeyboardInterrupt:
        pass
    except BaseException:
        traceback.print_exc()
        if log_path is not None:
            print(f"Error logged to: {log_path}")
        raise SystemExit(1)
