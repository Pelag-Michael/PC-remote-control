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


# Redirect stdio before third-party imports so import-time failures under
# pythonw.exe are still captured in server.log instead of silently dropped.
_ensure_stdio_for_pythonw()

import segno
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from backend import apps, audio, power, system_info
from backend.config import AppConfig, load_config


class MasterAudioRequest(BaseModel):
    volume: int | None = Field(default=None, ge=0, le=100)
    muted: bool | None = None


class AppAudioRequest(BaseModel):
    name: str = Field(min_length=1)
    volume: int | None = Field(default=None, ge=0, le=100)
    muted: bool | None = None


class MediaRequest(BaseModel):
    action: audio.MediaAction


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


def create_app(cfg: AppConfig | None = None) -> FastAPI:
    """Create configured FastAPI application."""
    runtime_cfg = cfg or load_config()
    application = FastAPI(title="Remote PC Control", version="1.0.0")
    application.state.config = runtime_cfg

    def verify_pin(x_pin: str = Header(default="")) -> None:
        expected = application.state.config.pin
        if not expected:
            return
        if not hmac.compare_digest(x_pin, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing PIN.")

    @application.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        if not INDEX_HTML.exists():
            raise HTTPException(status_code=404, detail="Dashboard UI not found.")
        return FileResponse(INDEX_HTML)

    @application.get("/api/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "pin_required": bool(application.state.config.pin),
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

    @application.get("/api/audio", dependencies=[Depends(verify_pin)])
    def get_audio() -> dict[str, object]:
        try:
            return audio.get_audio_state()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.post("/api/audio/master", dependencies=[Depends(verify_pin)])
    def update_master_audio(body: MasterAudioRequest) -> dict[str, object]:
        try:
            return audio.set_master_audio(volume=body.volume, muted=body.muted)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @application.post("/api/audio/app", dependencies=[Depends(verify_pin)])
    def update_app_audio(body: AppAudioRequest) -> dict[str, object]:
        try:
            return audio.set_app_audio(name=body.name, volume=body.volume, muted=body.muted)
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

    return application


app = create_app()


if __name__ == "__main__":
    log_path = _ensure_stdio_for_pythonw()
    try:
        cfg = load_config()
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
