"""Optional Syncthing file mailbox watcher for offline AI-to-AI delivery."""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from typing import Any

from backend.agent_bridge import AgentBridgeStore


def import_mailbox_once(store: AgentBridgeStore, mailbox_dir: str | Path) -> int:
    """Import any pending immutable job envelopes for this host from Syncthing mailbox."""
    root = Path(mailbox_dir)
    host = socket.gethostname()
    inbox = root / "inbox" / host
    if not inbox.exists():
        return 0

    imported = 0
    processed_dir = inbox / "_imported"
    for f in sorted(inbox.glob("*.json")):
        try:
            raw = json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not raw.get("prompt"):
                continue
            store.create_job(
                from_host=str(raw.get("from_host", "peer")),
                to_host=host,
                from_agent=str(raw.get("from_agent", "peer-agent")),
                target_agent=str(raw.get("target_agent", "any")),
                kind=str(raw.get("kind", "task")),
                prompt=str(raw["prompt"]),
                context_paths=list(raw.get("context_paths") or []),
                mode=str(raw.get("mode", "read_only")),
                thread_id=raw.get("thread_id"),
                hop_count=int(raw.get("hop_count", 1)),
                max_hops=int(raw.get("max_hops", 4)),
                idempotency_key=str(raw.get("idempotency_key") or f.stem),
            )
            processed_dir.mkdir(parents=True, exist_ok=True)
            f.replace(processed_dir / f.name)
            imported += 1
        except Exception:
            continue
    return imported


def export_reply_to_mailbox(mailbox_dir: str | Path, job: dict[str, Any]) -> Path | None:
    """Write an immutable reply envelope to this host's outbox inside Syncthing."""
    if not mailbox_dir:
        return None
    host = socket.gethostname()
    outbox = Path(mailbox_dir) / "outbox" / host
    outbox.mkdir(parents=True, exist_ok=True)
    target = outbox / f"{job['id']}.reply.json"
    tmp = outbox / f".{job['id']}.tmp"
    tmp.write_text(json.dumps(job, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)
    return target


def start_mailbox_watcher(store: AgentBridgeStore, interval_sec: float = 3.0) -> threading.Thread:
    """Start daemon thread polling configured sync_mailbox_dir if present."""

    def _loop() -> None:
        while True:
            try:
                cfg = store.get_config()
                mdir = str(cfg.get("sync_mailbox_dir") or "").strip()
                if mdir and not cfg.get("paused"):
                    import_mailbox_once(store, mdir)
            except Exception:
                pass
            time.sleep(interval_sec)

    t = threading.Thread(target=_loop, daemon=True)
    t.start()
    return t
