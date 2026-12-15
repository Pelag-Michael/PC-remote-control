"""ConPTY interactive terminal & AI CLI session manager using pywinpty."""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import winpty

ANSI_RE = re.compile(
    r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~]|\][^\x07\x1B]*(?:\x07|\x1B\\))"
)

PRESET_COMMANDS: dict[str, dict[str, str]] = {
    "powershell": {"label": "PowerShell", "cmd": "powershell.exe -NoLogo"},
    "cmd": {"label": "Command Prompt", "cmd": "cmd.exe"},
    "agy": {"label": "Antigravity CLI (agy)", "cmd": "agy --dangerously-skip-permissions"},
    "claude": {"label": "Claude Code CLI", "cmd": "claude"},
    "codex": {"label": "Codex CLI", "cmd": "codex"},
}

MAX_BUFFER_CHARS = 120_000


def strip_ansi(text: str) -> str:
    """Remove ANSI/VT escape sequences for clean reading."""
    cleaned = ANSI_RE.sub("", text)
    return cleaned.replace("\r\n", "\n").replace("\r", "\n")


def _resolve_preset_command(preset: str) -> str:
    spec = PRESET_COMMANDS.get(preset)
    if spec is None:
        raise ValueError(f"Unsupported terminal preset: {preset}")
    raw_cmd = spec["cmd"]
    parts = raw_cmd.split(None, 1)
    exe_token = parts[0]
    extra_args = parts[1] if len(parts) > 1 else ""
    if exe_token.lower().endswith(".exe"):
        return raw_cmd
    resolved = shutil.which(exe_token)
    if not resolved:
        # Check common npm global shims and user-local bin on Windows
        search_dirs: list[Path] = []
        appdata = os.environ.get("APPDATA")
        if appdata:
            search_dirs.append(Path(appdata) / "npm")
        search_dirs.append(Path.home() / ".local" / "bin")
        for base_dir in search_dirs:
            for ext in (".cmd", ".exe", ".bat"):
                candidate = base_dir / f"{exe_token}{ext}"
                if candidate.exists():
                    resolved = str(candidate)
                    break
            if resolved:
                break
    if not resolved:
        raise FileNotFoundError(f"CLI executable '{exe_token}' was not found in PATH.")
    cmd_call = f'call "{resolved}"'
    if extra_args:
        cmd_call = f"{cmd_call} {extra_args}"
    return f"cmd.exe /k {cmd_call}"


class TerminalSession:
    """Thread-safe wrapper around a single Windows ConPTY session."""

    def __init__(self, session_id: str, preset: str, command: str, cwd: str) -> None:
        self.id = session_id
        self.preset = preset
        self.label = PRESET_COMMANDS[preset]["label"]
        self.command = command
        self.cwd = cwd
        self.created_at = time.time()
        self.read_only = False
        self._lock = threading.Lock()
        self._buffer = ""
        self._seq = 0
        self._base_seq = 0
        self._closed = False
        self._pty = winpty.PtyProcess.spawn(command, cwd=cwd, dimensions=(28, 100))
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        while not self._closed:
            try:
                chunk = self._pty.read(4096)
                if not chunk:
                    if not self._pty.isalive():
                        break
                    time.sleep(0.05)
                    continue
                with self._lock:
                    self._buffer += chunk
                    self._seq += len(chunk)
                    if len(self._buffer) > MAX_BUFFER_CHARS:
                        drop = len(self._buffer) - MAX_BUFFER_CHARS
                        self._buffer = self._buffer[drop:]
                        self._base_seq += drop
            except EOFError:
                break
            except Exception:
                if not self.is_alive():
                    break
                time.sleep(0.08)

    def is_alive(self) -> bool:
        try:
            return not self._closed and bool(self._pty.isalive())
        except Exception:
            return False

    def write(self, text: str) -> None:
        if self.read_only:
            raise PermissionError("This terminal session is currently in Read-Only mode.")
        if not self.is_alive():
            raise RuntimeError("Terminal session has already exited.")
        self._pty.write(text)

    def set_read_only(self, read_only: bool) -> None:
        with self._lock:
            self.read_only = bool(read_only)

    def get_output(self, since: int = 0, clean: bool = True, tail_chars: int = 24000) -> dict[str, Any]:
        with self._lock:
            if since <= self._base_seq:
                chunk = self._buffer[-tail_chars:]
            else:
                offset = since - self._base_seq
                chunk = self._buffer[offset:]
            cur_seq = self._seq
            alive = self.is_alive()
            ro = self.read_only

        text = strip_ansi(chunk) if clean else chunk
        return {
            "id": self.id,
            "preset": self.preset,
            "label": self.label,
            "alive": alive,
            "read_only": ro,
            "seq": cur_seq,
            "text": text,
        }

    def close(self) -> None:
        self._closed = True
        try:
            self._pty.close(force=True)
        except Exception:
            pass

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "preset": self.preset,
            "label": self.label,
            "cwd": self.cwd,
            "alive": self.is_alive(),
            "read_only": self.read_only,
            "created_at": self.created_at,
        }


_sessions_lock = threading.Lock()
_sessions: dict[str, TerminalSession] = {}


def list_presets() -> list[dict[str, Any]]:
    """List available terminal presets and whether their binary is found."""
    result: list[dict[str, Any]] = []
    for key, spec in PRESET_COMMANDS.items():
        available = True
        try:
            _resolve_preset_command(key)
        except FileNotFoundError:
            available = False
        result.append({"id": key, "label": spec["label"], "available": available})
    return result


def create_session(preset: str = "powershell", cwd: str | None = None) -> dict[str, Any]:
    """Spawn a new ConPTY terminal session."""
    cmd = _resolve_preset_command(preset)
    work_dir = cwd or str(Path(__file__).resolve().parent.parent)
    if not Path(work_dir).exists():
        work_dir = str(Path.home())

    with _sessions_lock:
        if len(_sessions) >= 6:
            # Prune dead sessions first before enforcing limit
            dead_ids = [sid for sid, s in _sessions.items() if not s.is_alive()]
            for sid in dead_ids:
                _sessions.pop(sid, None)
        if len(_sessions) >= 6:
            raise RuntimeError("Maximum of 6 concurrent terminal sessions reached.")

        sid = uuid.uuid4().hex[:10]
        sess = TerminalSession(sid, preset, cmd, work_dir)
        _sessions[sid] = sess
        return sess.summary()


def list_sessions() -> list[dict[str, Any]]:
    """List all active or recently exited terminal sessions."""
    with _sessions_lock:
        return [s.summary() for s in _sessions.values()]


def _get_session(session_id: str) -> TerminalSession:
    with _sessions_lock:
        sess = _sessions.get(session_id)
    if sess is None:
        raise LookupError(f"Terminal session '{session_id}' not found.")
    return sess


def get_session_output(session_id: str, since: int = 0, clean: bool = True) -> dict[str, Any]:
    return _get_session(session_id).get_output(since=since, clean=clean)


def send_session_input(session_id: str, text: str = "", key: str | None = None, enter: bool = False) -> dict[str, Any]:
    sess = _get_session(session_id)
    key_map = {
        "enter": "\r",
        "ctrl_c": "\x03",
        "tab": "\t",
        "esc": "\x1b",
        "up": "\x1b[A",
        "down": "\x1b[B",
        "backspace": "\x7f",
    }
    payload = text
    if key:
        mapped = key_map.get(key)
        if mapped is None:
            raise ValueError(f"Unsupported special key: {key}")
        payload += mapped
    elif enter:
        payload += "\r"

    if not payload:
        raise ValueError("Input text or key is required.")
    sess.write(payload)
    return {"status": "ok"}


def set_session_read_only(session_id: str, read_only: bool) -> dict[str, Any]:
    sess = _get_session(session_id)
    sess.set_read_only(read_only)
    return sess.summary()


def close_session(session_id: str) -> dict[str, str]:
    with _sessions_lock:
        sess = _sessions.pop(session_id, None)
    if sess is None:
        raise LookupError(f"Terminal session '{session_id}' not found.")
    sess.close()
    return {"status": "ok", "message": f"Closed terminal session {session_id}."}
