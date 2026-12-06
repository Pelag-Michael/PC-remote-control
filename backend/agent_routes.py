"""FastAPI router for AI-to-AI Bridge endpoints (/api/agent/*)."""

from __future__ import annotations

import hmac
from typing import Any, Callable

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.agent_bridge import AgentBridgeStore, get_store
from backend.agent_sync import export_reply_to_mailbox, import_mailbox_once


class AgentJobCreateRequest(BaseModel):
    from_host: str = Field(min_length=1, max_length=120)
    to_host: str | None = None
    from_agent: str = Field(default="agent", max_length=80)
    target_agent: str = Field(default="any", max_length=80)
    kind: str = Field(default="task", max_length=40)
    prompt: str = Field(min_length=1, max_length=20000)
    context_paths: list[str] = Field(default_factory=list)
    workspace_root_alias: str = Field(default="project", max_length=80)
    mode: str = Field(default="read_only")
    thread_id: str | None = None
    hop_count: int = Field(default=1, ge=1, le=20)
    max_hops: int = Field(default=4, ge=1, le=20)
    idempotency_key: str | None = None


class AgentSendPeerRequest(BaseModel):
    peer: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=20000)
    mode: str = Field(default="read_only")
    kind: str = Field(default="task")
    context_paths: list[str] = Field(default_factory=list)
    from_agent: str = Field(default="local-agent")


class AgentClaimRequest(BaseModel):
    worker: str = Field(default="local-agent", min_length=1, max_length=120)


class AgentReplyRequest(BaseModel):
    status: str = Field(default="completed")
    reply: str = Field(default="")
    error: str | None = None


class AgentPeerPairRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=8, max_length=300)
    pin: str | None = Field(default=None, max_length=32)


class AgentPauseRequest(BaseModel):
    paused: bool


def create_agent_router(
    get_expected_pin: Callable[[], str],
    store_provider: Callable[[], AgentBridgeStore] = get_store,
) -> APIRouter:
    """Create /api/agent router with HMAC peer + localhost + dashboard PIN auth."""
    router = APIRouter(prefix="/api/agent", tags=["agent-bridge"])

    async def verify_agent_access(
        request: Request,
        x_pin: str = Header(default=""),
        x_agent_host: str = Header(default=""),
        x_agent_timestamp: str = Header(default=""),
        x_agent_nonce: str = Header(default=""),
        x_agent_signature: str = Header(default=""),
    ) -> None:
        client_host = request.client.host if request.client else ""
        # Local CLI / MCP / TestClient access
        if client_host in ("127.0.0.1", "::1", "localhost"):
            return

        expected_pin = get_expected_pin()
        if not expected_pin or (x_pin and hmac.compare_digest(x_pin, expected_pin)):
            return

        body = await request.body()
        store = store_provider()
        if store.verify_hmac(x_agent_host, x_agent_timestamp, x_agent_nonce, x_agent_signature, body):
            return

        raise HTTPException(status_code=401, detail="Unauthorized agent bridge access.")

    @router.get("/config", dependencies=[Depends(verify_agent_access)])
    def get_agent_cfg() -> dict[str, Any]:
        cfg = dict(store_provider().get_config())
        secret = str(cfg.get("shared_secret", ""))
        cfg["shared_secret_preview"] = f"{secret[:6]}...{secret[-4:]}" if len(secret) > 10 else "***"
        cfg.pop("shared_secret", None)
        raw_peers = cfg.get("peers") or {}
        cfg["peers"] = {
            k: {"url": str(v.get("url", "")), "has_pin": bool(v.get("pin"))}
            for k, v in raw_peers.items()
            if isinstance(v, dict)
        }
        return cfg

    @router.post("/peers", dependencies=[Depends(verify_agent_access)])
    def pair_peer(body: AgentPeerPairRequest) -> dict[str, Any]:
        try:
            cfg = store_provider().upsert_peer(body.name, body.url, pin=body.pin)
            safe_peers = {
                k: {"url": str(v.get("url", "")), "has_pin": bool(v.get("pin"))}
                for k, v in (cfg.get("peers") or {}).items()
                if isinstance(v, dict)
            }
            return {"status": "ok", "peers": safe_peers}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/pause", dependencies=[Depends(verify_agent_access)])
    def toggle_pause(body: AgentPauseRequest) -> dict[str, Any]:
        cfg = store_provider().set_paused(body.paused)
        return {"status": "ok", "paused": cfg.get("paused", False)}

    @router.get("/inbox", dependencies=[Depends(verify_agent_access)])
    def get_inbox(
        status: str | None = Query(default=None),
        limit: int = Query(default=40, ge=1, le=200),
    ) -> dict[str, Any]:
        store = store_provider()
        cfg = store.get_config()
        mdir = str(cfg.get("sync_mailbox_dir") or "").strip()
        if mdir and not cfg.get("paused"):
            import_mailbox_once(store, mdir)
        return {
            "paused": bool(cfg.get("paused", False)),
            "jobs": store.list_jobs(status=status, limit=limit),
        }

    @router.post("/jobs", dependencies=[Depends(verify_agent_access)])
    def create_incoming_job(body: AgentJobCreateRequest) -> dict[str, Any]:
        try:
            return store_provider().create_job(
                from_host=body.from_host,
                to_host=body.to_host,
                from_agent=body.from_agent,
                target_agent=body.target_agent,
                kind=body.kind,
                prompt=body.prompt,
                context_paths=body.context_paths,
                workspace_root_alias=body.workspace_root_alias,
                mode=body.mode,
                thread_id=body.thread_id,
                hop_count=body.hop_count,
                max_hops=body.max_hops,
                idempotency_key=body.idempotency_key,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/send", dependencies=[Depends(verify_agent_access)])
    def send_peer_job(body: AgentSendPeerRequest) -> dict[str, Any]:
        try:
            return store_provider().send_to_peer(
                peer_name=body.peer,
                prompt=body.prompt,
                mode=body.mode,
                kind=body.kind,
                context_paths=body.context_paths,
                from_agent=body.from_agent,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ConnectionError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/wait", dependencies=[Depends(verify_agent_access)])
    def wait_for_next_job(
        timeout: float = Query(default=30.0, ge=0.2, le=300.0),
        agent: str = Query(default="any"),
    ) -> dict[str, Any]:
        job = store_provider().wait_for_job(timeout_sec=timeout, target_agent=agent)
        return {"job": job}

    @router.get("/jobs/{job_id}", dependencies=[Depends(verify_agent_access)])
    def get_job(job_id: str) -> dict[str, Any]:
        try:
            return store_provider().get_job(job_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/jobs/{job_id}/claim", dependencies=[Depends(verify_agent_access)])
    def claim_job(job_id: str, body: AgentClaimRequest) -> dict[str, Any]:
        try:
            return store_provider().claim_job(job_id, worker=body.worker)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/jobs/{job_id}/reply", dependencies=[Depends(verify_agent_access)])
    def reply_job(job_id: str, body: AgentReplyRequest) -> dict[str, Any]:
        try:
            store = store_provider()
            job = store.reply_job(job_id, status=body.status, reply=body.reply, error=body.error)
            mdir = str(store.get_config().get("sync_mailbox_dir") or "").strip()
            if mdir:
                export_reply_to_mailbox(mdir, job)
            return job
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/jobs/{job_id}/approve", dependencies=[Depends(verify_agent_access)])
    def approve_job(job_id: str) -> dict[str, Any]:
        try:
            return store_provider().approve_job(job_id, approved=True)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/jobs/{job_id}/reject", dependencies=[Depends(verify_agent_access)])
    def reject_job(job_id: str) -> dict[str, Any]:
        try:
            return store_provider().approve_job(job_id, approved=False)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return router
