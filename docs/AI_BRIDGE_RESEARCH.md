# AI-to-AI Bridge Research (`haivo` <-> `thien`)

Architecture research for cross-PC AI agent communication built on top of `remote-pc-control` and `Kellysync 2` (Syncthing), drawing on local patterns from `.ai-bridge`, `CodexPro/message-bridge.ps1`, and `PENDING_AGENT_ARCHITECTURE.md`.

## 1. Recommended Architecture: Hybrid LAN HTTP + Syncthing Backing Store
- **Primary real-time transport (Control Plane):** FastAPI REST + Long-Poll/SSE inside `remote-pc-control` (`/api/agent/jobs`, `/api/agent/wait`, `/api/agent/inbox`, `/api/agent/reply`, `/api/agent/approve`).
  - Mutable job state (`queued`, `awaiting_approval`, `claimed`, `running`, `completed`, `failed`) lives in a **local-only SQLite DB** (`%LOCALAPPDATA%\RemotePCControl\agent_jobs.db`) on the receiving PC—never synced by Syncthing—so there are zero `.sync-conflict-*` races.
  - Supports the **Inversion-of-Control (IoC) Long-Poll** pattern (`GET /api/agent/wait`): an already-open IDE agent (`agy`, `claude`, `codex`) waits on a CLI/MCP tool and wakes in ~10–50 ms with full IDE tools and user oversight.
- **Offline & Context Store (Data Plane, Optional Milestone 3):**
  - Mirror immutable job/reply envelopes through `Kellysync 2/.ai-bridge-peers/inbox/<to_host>/<job_id>.json` and `outbox/<to_host>/<job_id>.reply.json` (split ownership per host + atomic `.tmp` rename).
  - Context file paths in jobs remain **workspace-relative** (e.g., `remote-pc-control/app.py`) using `workspace_root_alias` so `C:\Users\haivo\...` and `C:\Users\thien\...` resolve cleanly on each PC.

## 2. Job Schema (`AgentJob`)
```json
{
  "id": "0194f1a2-7c3b-7d1e-9a4b-123456789abc",
  "thread_id": "0194f1a0-0000-7000-8000-000000000001",
  "from_host": "haivo",
  "to_host": "thien",
  "kind": "task",
  "prompt": "Run pytest in remote-pc-control and summarize failures.",
  "context_paths": ["remote-pc-control/app.py"],
  "workspace_root_alias": "kellysync2",
  "mode": "read_only",
  "hop_count": 1,
  "max_hops": 4,
  "requires_human_approval": false,
  "idempotency_key": "haivo-20261206-001",
  "status": "queued",
  "reply": null
}
```

## 3. Agent Consumption Tiers
1. **Tier 1 (Preferred — IoC CLI / Thin MCP Server):** `agent_bridge_cli.py` + `agent_mcp.py` (`peer_send`, `peer_wait`, `peer_reply`) connected to `127.0.0.1:38417`.
2. **Tier 2 (Unattended Fallback):** If no live listener is attached, `read_only` tasks can optionally invoke a constrained headless CLI runner (`CREATE_NO_WINDOW`), while write/exec tasks wait for human approval.

## 4. Security & Loop Guardrails
- **Auth:** Store 256-bit peer secrets in `%LOCALAPPDATA%\RemotePCControl\agent_secrets.json` (never synced). Require HMAC-SHA256 headers (`X-Agent-Host`, `X-Agent-Timestamp`, `X-Agent-Nonce`, `X-Agent-Signature`) + replay/timestamp checks + optional peer IP allowlist.
- **Path Traversal Guard:** Resolve `context_paths` strictly inside configured `workspace_aliases` (`is_relative_to`).
- **Loop Prevention:** Enforce `hop_count <= max_hops` per `thread_id`, rate limits, and a dashboard Kill-Switch/Pause toggle.
- **Human Approval Gate:** Jobs with `mode != "read_only"` enter `awaiting_approval` and surface Approve/Reject buttons in the `remote-pc-control` Web UI.

## 5. Companion Feature: Live Terminal & AI CLI Console (`/api/cli/*`)
While **AI ↔ AI** communication uses the structured JSON API (`/api/agent/*`) above, human users can interact directly with a live shell or AI CLI (`PowerShell`, `agy`, `claude`, `codex`) from the Web Dashboard / iPhone via **Windows ConPTY (`pywinpty`)**:
- **Host PTY inside `remote-pc-control` (`backend/terminal.py`):** Spawns allowlisted shells/CLIs inside ConPTY (works even when the monitor is off or workstation is locked).
- **WebSocket + HTTP Ring Buffer:** Streams live output to a `Terminal` tab on the dashboard (with mobile quick-keys: `Enter`, `Ctrl+C`, `Tab`, `↑/↓`, `y + Enter`), and stores clean ANSI-stripped output for quick inspection.
- **Security Gate:** Disabled by default (`"enable_terminal": false` in `config.json`), allowlisted presets only, plus a Read-Only toggle on the dashboard.

## 6. Implementation Milestones
1. **M1 (Agent Core):** SQLite store (`backend/agent_store.py`), HMAC auth (`backend/agent_auth.py`), and `/api/agent/*` endpoints.
2. **M2 (Agent Tools):** `agent_bridge_cli.py` + `agent_mcp.py` stdio MCP server (`peer_send`, `peer_wait`, `peer_reply`).
3. **M3 (Terminal, Safety UI & Syncthing):** `backend/terminal.py` (`pywinpty` ConPTY live console tab), Approve/Reject UI + Kill Switch, and `Kellysync 2` offline mailbox watcher (`backend/agent_sync.py`).
