"""AI-to-AI Bridge: SQLite job store, HMAC peer auth, IoC long-poll, and approval gates."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import socket
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from backend.config import load_config

LOCAL_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "RemotePCControl"
AGENT_DB_PATH = LOCAL_DIR / "agent_jobs.db"
AGENT_CFG_PATH = LOCAL_DIR / "agent_config.json"

VALID_MODES = ("read_only", "workspace_write", "exec_approved")
SENSITIVE_TOKENS = ("shutdown", "restart", "rm ", "del ", "remove-item", "format ", "git push")


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def load_agent_config(cfg_path: Path | None = None) -> dict[str, Any]:
    """Load or initialize per-machine agent bridge config & secret in %LOCALAPPDATA%."""
    path = cfg_path or AGENT_CFG_PATH
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if not data.get("shared_secret"):
                    data["shared_secret"] = secrets.token_hex(32)
                    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
                data.setdefault("peers", {})
                data.setdefault("workspace_aliases", {})
                data.setdefault("require_approval_for_writes", True)
                data.setdefault("paused", False)
                data.setdefault("sync_mailbox_dir", "")
                return data
        except (OSError, json.JSONDecodeError):
            pass

    default_cfg: dict[str, Any] = {
        "hostname": socket.gethostname(),
        "shared_secret": secrets.token_hex(32),
        "peers": {},
        "workspace_aliases": {
            "project": str(Path(__file__).resolve().parent.parent),
        },
        "require_approval_for_writes": True,
        "paused": False,
        "sync_mailbox_dir": "",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(default_cfg, indent=2), encoding="utf-8")
    return default_cfg


def save_agent_config(data: dict[str, Any], cfg_path: Path | None = None) -> dict[str, Any]:
    path = cfg_path or AGENT_CFG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def sign_agent_headers(
    host: str,
    body_bytes: bytes,
    shared_secret: str,
    timestamp: str | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    """Compute HMAC-SHA256 headers for peer-to-peer AI bridge calls."""
    ts = timestamp or str(int(time.time()))
    nc = nonce or uuid.uuid4().hex[:16]
    body_hash = hashlib.sha256(body_bytes).hexdigest()
    msg = f"{host}\n{ts}\n{nc}\n{body_hash}".encode("utf-8")
    sig = hmac.new(shared_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return {
        "X-Agent-Host": host,
        "X-Agent-Timestamp": ts,
        "X-Agent-Nonce": nc,
        "X-Agent-Signature": sig,
    }


class AgentBridgeStore:
    """Thread-safe local SQLite store + IoC wakeup condition for AI-to-AI jobs."""

    def __init__(self, db_path: Path | None = None, cfg_path: Path | None = None) -> None:
        self.db_path = db_path or AGENT_DB_PATH
        self.cfg_path = cfg_path or AGENT_CFG_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._seen_nonces: dict[str, float] = {}
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    from_host TEXT NOT NULL,
                    to_host TEXT NOT NULL,
                    from_agent TEXT NOT NULL,
                    target_agent TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    context_paths TEXT NOT NULL,
                    workspace_root_alias TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    hop_count INTEGER NOT NULL,
                    max_hops INTEGER NOT NULL,
                    requires_human_approval INTEGER NOT NULL,
                    idempotency_key TEXT UNIQUE,
                    status TEXT NOT NULL,
                    claimed_by TEXT,
                    reply TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    claimed_at TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def _row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["context_paths"] = json.loads(d["context_paths"])
        d["requires_human_approval"] = bool(d["requires_human_approval"])
        return d

    def verify_hmac(
        self,
        agent_host: str,
        timestamp: str,
        nonce: str,
        signature: str,
        body_bytes: bytes,
    ) -> bool:
        if not (agent_host and timestamp and nonce and signature):
            return False
        try:
            ts_int = int(timestamp)
        except ValueError:
            return False
        now = time.time()
        if abs(now - ts_int) > 60:
            return False

        cfg = load_agent_config(self.cfg_path)
        secret = str(cfg.get("shared_secret", ""))
        if not secret:
            return False

        expected = sign_agent_headers(agent_host, body_bytes, secret, timestamp, nonce)[
            "X-Agent-Signature"
        ]
        if not hmac.compare_digest(signature, expected):
            return False

        with self._lock:
            # Prune expired nonces older than 120s
            expired = [k for k, exp in self._seen_nonces.items() if exp < now]
            for k in expired:
                self._seen_nonces.pop(k, None)
            nonce_key = f"{agent_host}:{nonce}"
            if nonce_key in self._seen_nonces:
                return False
            self._seen_nonces[nonce_key] = now + 120
        return True

    def get_config(self) -> dict[str, Any]:
        return load_agent_config(self.cfg_path)

    def set_paused(self, paused: bool) -> dict[str, Any]:
        cfg = load_agent_config(self.cfg_path)
        cfg["paused"] = bool(paused)
        save_agent_config(cfg, self.cfg_path)
        return cfg

    def upsert_peer(self, name: str, url: str, pin: str | None = None) -> dict[str, Any]:
        clean_name = name.strip()
        clean_url = url.strip().rstrip("/")
        if not clean_name or not clean_url.startswith(("http://", "https://")):
            raise ValueError("Peer name and valid http/https URL are required.")
        cfg = load_agent_config(self.cfg_path)
        peers = cfg.setdefault("peers", {})
        existing = peers.get(clean_name) if isinstance(peers.get(clean_name), dict) else {}
        resolved_pin = existing.get("pin", "") if pin is None else pin.strip()
        entry: dict[str, str] = {"url": clean_url}
        if resolved_pin:
            entry["pin"] = resolved_pin
        peers[clean_name] = entry
        return save_agent_config(cfg, self.cfg_path)

    def create_job(
        self,
        *,
        from_host: str,
        to_host: str | None = None,
        from_agent: str = "agent",
        target_agent: str = "any",
        kind: str = "task",
        prompt: str,
        context_paths: list[str] | None = None,
        workspace_root_alias: str = "project",
        mode: str = "read_only",
        thread_id: str | None = None,
        hop_count: int = 1,
        max_hops: int = 4,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        cfg = load_agent_config(self.cfg_path)
        if cfg.get("paused"):
            raise PermissionError("AI Bridge is currently paused (Kill Switch active).")

        if mode not in VALID_MODES:
            raise ValueError(f"Unsupported mode: {mode}")
        if hop_count > max_hops:
            raise ValueError(f"Hop limit exceeded ({hop_count} > {max_hops}).")

        paths = context_paths or []
        for p in paths:
            if Path(p).is_absolute() or ".." in Path(p).parts:
                raise PermissionError(f"Context path must be workspace-relative: {p}")

        lower_prompt = prompt.lower()
        sensitive = any(tok in lower_prompt for tok in SENSITIVE_TOKENS)
        needs_approval = bool(
            (cfg.get("require_approval_for_writes", True) and mode != "read_only")
            or sensitive
        )
        status = "awaiting_approval" if needs_approval else "queued"
        now = _utc_now()
        job_id = uuid.uuid4().hex
        tid = thread_id or uuid.uuid4().hex
        dest_host = to_host or socket.gethostname()

        with self._cond:
            with self._connect() as conn:
                if idempotency_key:
                    existing = conn.execute(
                        "SELECT * FROM jobs WHERE idempotency_key = ?",
                        (idempotency_key,),
                    ).fetchone()
                    if existing is not None:
                        return self._row_to_dict(existing)

                conn.execute(
                    """
                    INSERT INTO jobs (
                        id, thread_id, from_host, to_host, from_agent, target_agent,
                        kind, prompt, context_paths, workspace_root_alias, mode,
                        hop_count, max_hops, requires_human_approval, idempotency_key,
                        status, claimed_by, reply, error, created_at, claimed_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?, NULL, ?)
                    """,
                    (
                        job_id,
                        tid,
                        from_host,
                        dest_host,
                        from_agent,
                        target_agent,
                        kind,
                        prompt,
                        json.dumps(paths),
                        workspace_root_alias,
                        mode,
                        hop_count,
                        max_hops,
                        1 if needs_approval else 0,
                        idempotency_key,
                        status,
                        now,
                        now,
                    ),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if status == "queued":
                self._cond.notify_all()
            return self._row_to_dict(row)

    def list_jobs(self, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_job(self, job_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise LookupError(f"Job '{job_id}' not found.")
        return self._row_to_dict(row)

    def wait_for_job(self, timeout_sec: float = 30.0, target_agent: str = "any") -> dict[str, Any] | None:
        """IoC long-poll: blocks until a queued job is available or timeout expires."""
        deadline = time.monotonic() + max(0.2, min(timeout_sec, 300.0))
        with self._cond:
            while True:
                with self._connect() as conn:
                    row = conn.execute(
                        """
                        SELECT * FROM jobs
                        WHERE status = 'queued'
                          AND (target_agent = 'any' OR target_agent = ?)
                        ORDER BY created_at ASC LIMIT 1
                        """,
                        (target_agent,),
                    ).fetchone()
                    if row is not None:
                        return self._row_to_dict(row)
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return None
                self._cond.wait(timeout=rem)

    def claim_job(self, job_id: str, worker: str = "local-agent") -> dict[str, Any]:
        now = _utc_now()
        with self._cond:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'claimed', claimed_by = ?, claimed_at = ?, updated_at = ?
                    WHERE id = ? AND status = 'queued'
                    """,
                    (worker, now, now, job_id),
                )
                conn.commit()
                if cur.rowcount == 0:
                    existing = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                    if existing is None:
                        raise LookupError(f"Job '{job_id}' not found.")
                    raise ValueError(f"Job '{job_id}' is '{existing['status']}' and cannot be claimed.")
                row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return self._row_to_dict(row)

    def reply_job(
        self,
        job_id: str,
        *,
        status: str = "completed",
        reply: str = "",
        error: str | None = None,
    ) -> dict[str, Any]:
        if status not in ("completed", "failed"):
            raise ValueError("Reply status must be 'completed' or 'failed'.")
        now = _utc_now()
        with self._cond:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, reply = ?, error = ?, updated_at = ?
                    WHERE id = ? AND status IN ('queued', 'claimed', 'running')
                    """,
                    (status, reply, error, now, job_id),
                )
                conn.commit()
                if cur.rowcount == 0:
                    existing = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                    if existing is None:
                        raise LookupError(f"Job '{job_id}' not found.")
                    raise ValueError(f"Job '{job_id}' is '{existing['status']}' and cannot receive a reply.")
                row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return self._row_to_dict(row)

    def approve_job(self, job_id: str, approved: bool = True) -> dict[str, Any]:
        now = _utc_now()
        next_status = "queued" if approved else "rejected"
        with self._cond:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, updated_at = ?
                    WHERE id = ? AND status = 'awaiting_approval'
                    """,
                    (next_status, now, job_id),
                )
                conn.commit()
                if cur.rowcount == 0:
                    existing = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                    if existing is None:
                        raise LookupError(f"Job '{job_id}' not found.")
                    raise ValueError(f"Job '{job_id}' is '{existing['status']}', not awaiting approval.")
                row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if approved:
                self._cond.notify_all()
            return self._row_to_dict(row)

    def send_to_peer(
        self,
        *,
        peer_name: str,
        prompt: str,
        mode: str = "read_only",
        kind: str = "task",
        context_paths: list[str] | None = None,
        from_agent: str = "local-agent",
    ) -> dict[str, Any]:
        """Forward a job over LAN HTTP to a configured peer; fallback to Syncthing mailbox if offline."""
        cfg = load_agent_config(self.cfg_path)
        peers = cfg.get("peers") or {}
        if peer_name not in peers:
            raise LookupError(f"Peer '{peer_name}' is not configured.")
        peer_url = str(peers[peer_name]["url"]).rstrip("/")
        payload = {
            "from_host": socket.gethostname(),
            "to_host": peer_name,
            "from_agent": from_agent,
            "kind": kind,
            "prompt": prompt,
            "context_paths": context_paths or [],
            "mode": mode,
            "idempotency_key": f"{socket.gethostname()}-{uuid.uuid4().hex[:12]}",
        }
        body_bytes = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            **sign_agent_headers(socket.gethostname(), body_bytes, str(cfg["shared_secret"])),
        }
        try:
            with httpx.Client(timeout=5.0) as client:
                res = client.post(f"{peer_url}/api/agent/jobs", content=body_bytes, headers=headers)
                res.raise_for_status()
                return {"transport": "http", "job": res.json()}
        except Exception as exc:
            mailbox_dir = str(cfg.get("sync_mailbox_dir") or "").strip()
            if not mailbox_dir:
                raise ConnectionError(f"Peer '{peer_name}' unreachable ({exc}) and no Syncthing mailbox configured.") from exc
            inbox_dir = Path(mailbox_dir) / "inbox" / peer_name
            inbox_dir.mkdir(parents=True, exist_ok=True)
            job_file = inbox_dir / f"{payload['idempotency_key']}.json"
            tmp_file = inbox_dir / f".{payload['idempotency_key']}.tmp"
            tmp_file.write_bytes(body_bytes)
            tmp_file.replace(job_file)
            return {"transport": "syncthing", "file": str(job_file), "payload": payload}


_default_store: AgentBridgeStore | None = None


def resolve_peer_connection(
    peer: str | None = None,
    local_port: int | None = None,
    cfg_path: Path | None = None,
) -> tuple[str, str, str]:
    """Return (base_url, pin, shared_secret) for 'local' or a paired peer PC."""
    agent_cfg = load_agent_config(cfg_path)
    shared_secret = str(agent_cfg.get("shared_secret", ""))

    if not peer or peer.strip().lower() in ("local", "self", "localhost"):
        app_cfg = load_config()
        port = local_port or app_cfg.port
        return (f"http://127.0.0.1:{port}", app_cfg.pin, shared_secret)

    peer_key = peer.strip()
    peers = agent_cfg.get("peers") or {}
    if peer_key not in peers:
        raise LookupError(f"Peer '{peer_key}' is not configured.")
    entry = peers[peer_key]
    return (
        str(entry["url"]).rstrip("/"),
        str(entry.get("pin", "")),
        shared_secret,
    )


def get_store() -> AgentBridgeStore:
    global _default_store
    if _default_store is None:
        _default_store = AgentBridgeStore()
    return _default_store
