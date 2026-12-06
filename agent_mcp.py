"""Minimal stdio MCP server exposing AI-to-AI Bridge and Remote CLI tools."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.agent_bridge import resolve_peer_connection, sign_agent_headers
from backend.config import load_config

TOOLS = [
    {
        "name": "peer_send",
        "description": "Send a task or query to a paired peer PC's AI agent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "peer": {"type": "string", "description": "Peer alias (e.g. office-pc)"},
                "prompt": {"type": "string", "description": "Task or question for the peer AI"},
                "mode": {
                    "type": "string",
                    "enum": ["read_only", "workspace_write", "exec_approved"],
                    "default": "read_only",
                },
            },
            "required": ["peer", "prompt"],
        },
    },
    {
        "name": "peer_wait",
        "description": "Wait (long-poll) for an incoming AI job queued for this PC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "timeout": {"type": "number", "default": 60},
                "agent": {"type": "string", "default": "any"},
            },
        },
    },
    {
        "name": "peer_claim",
        "description": "Claim a queued incoming AI job before executing it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "worker": {"type": "string", "default": "mcp-agent"},
            },
            "required": ["job_id"],
        },
    },
    {
        "name": "peer_reply",
        "description": "Submit the final reply for a claimed AI job.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "reply": {"type": "string"},
                "status": {"type": "string", "enum": ["completed", "failed"], "default": "completed"},
            },
            "required": ["job_id", "reply"],
        },
    },
    {
        "name": "peer_inbox",
        "description": "List recent incoming AI jobs on this PC.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "remote_cli_presets",
        "description": "List available CLI presets (powershell, cmd, agy, claude, codex) on 'local' or a paired peer PC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "peer": {"type": "string", "description": "Peer alias or 'local'", "default": "local"},
            },
        },
    },
    {
        "name": "remote_cli_sessions",
        "description": "List active ConPTY terminal sessions on 'local' or a paired peer PC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "peer": {"type": "string", "description": "Peer alias or 'local'", "default": "local"},
            },
        },
    },
    {
        "name": "remote_cli_start",
        "description": "Start a new interactive ConPTY terminal or AI CLI session on 'local' or a paired peer PC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "peer": {"type": "string", "description": "Peer alias or 'local'", "default": "local"},
                "preset": {"type": "string", "description": "Preset id (powershell, cmd, agy, claude, codex)", "default": "powershell"},
                "cwd": {"type": "string", "description": "Optional working directory on the target PC"},
            },
        },
    },
    {
        "name": "remote_cli_send",
        "description": "Send command text or a special key to an interactive CLI session on 'local' or a paired peer PC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "peer": {"type": "string", "description": "Peer alias or 'local'", "default": "local"},
                "text": {"type": "string", "default": ""},
                "key": {
                    "type": "string",
                    "enum": ["enter", "ctrl_c", "tab", "esc", "up", "down", "backspace"],
                },
                "enter": {"type": "boolean", "default": True},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "remote_cli_read",
        "description": "Read ANSI-cleaned terminal output and sequence cursor from a CLI session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "peer": {"type": "string", "description": "Peer alias or 'local'", "default": "local"},
                "since": {"type": "integer", "default": 0},
                "clean": {"type": "boolean", "default": True},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "remote_cli_close",
        "description": "Close an interactive CLI session on 'local' or a paired peer PC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "peer": {"type": "string", "description": "Peer alias or 'local'", "default": "local"},
            },
            "required": ["session_id"],
        },
    },
]


def cli_request(
    peer: str | None,
    method: str,
    path: str,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send an authenticated /api/cli/* request to 'local' or a paired peer PC."""
    base_url, pin, shared_secret = resolve_peer_connection(peer)
    body_bytes = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
    headers: dict[str, str] = {}
    if json_body is not None:
        headers["Content-Type"] = "application/json"
    if pin:
        headers["X-Pin"] = pin
    if shared_secret:
        headers.update(sign_agent_headers(socket.gethostname(), body_bytes, shared_secret))

    with httpx.Client(timeout=15.0) as client:
        r = client.request(
            method,
            f"{base_url}{path}",
            content=body_bytes if json_body is not None else None,
            params=params,
            headers=headers,
        )
        if r.is_error:
            detail = ""
            try:
                detail = r.json().get("detail", "")
            except Exception:
                detail = r.text
            raise RuntimeError(f"HTTP {r.status_code}: {detail or r.reason_phrase}")
        return r.json()


def _call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name.startswith("remote_cli_"):
        peer = args.get("peer", "local")
        if name == "remote_cli_presets":
            return cli_request(peer, "GET", "/api/cli/presets")
        if name == "remote_cli_sessions":
            return cli_request(peer, "GET", "/api/cli/sessions")
        if name == "remote_cli_start":
            payload: dict[str, Any] = {"preset": args.get("preset", "powershell")}
            if args.get("cwd"):
                payload["cwd"] = args["cwd"]
            return cli_request(peer, "POST", "/api/cli/sessions", json_body=payload)
        if name == "remote_cli_send":
            payload = {
                "text": args.get("text", ""),
                "enter": bool(args.get("enter", True)),
            }
            if args.get("key"):
                payload["key"] = args["key"]
            return cli_request(peer, "POST", f"/api/cli/sessions/{args['session_id']}/input", json_body=payload)
        if name == "remote_cli_read":
            return cli_request(
                peer,
                "GET",
                f"/api/cli/sessions/{args['session_id']}/output",
                params={"since": args.get("since", 0), "clean": args.get("clean", True)},
            )
        if name == "remote_cli_close":
            return cli_request(peer, "DELETE", f"/api/cli/sessions/{args['session_id']}")

    cfg = load_config()
    base = f"http://127.0.0.1:{cfg.port}"
    with httpx.Client(timeout=310.0) as client:
        if name == "peer_send":
            r = client.post(
                f"{base}/api/agent/send",
                json={
                    "peer": args["peer"],
                    "prompt": args["prompt"],
                    "mode": args.get("mode", "read_only"),
                },
            )
        elif name == "peer_wait":
            r = client.get(
                f"{base}/api/agent/wait",
                params={"timeout": args.get("timeout", 60), "agent": args.get("agent", "any")},
            )
        elif name == "peer_claim":
            r = client.post(
                f"{base}/api/agent/jobs/{args['job_id']}/claim",
                json={"worker": args.get("worker", "mcp-agent")},
            )
        elif name == "peer_reply":
            r = client.post(
                f"{base}/api/agent/jobs/{args['job_id']}/reply",
                json={"reply": args["reply"], "status": args.get("status", "completed")},
            )
        elif name == "peer_inbox":
            r = client.get(f"{base}/api/agent/inbox")
        else:
            raise ValueError(f"Unknown tool: {name}")
        return r.json()


def _write_msg(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def main() -> None:
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError:
            continue
        req_id = req.get("id")
        method = req.get("method", "")

        if method == "initialize":
            _write_msg(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "remote-pc-bridge", "version": "1.1.0"},
                    },
                }
            )
        elif method == "tools/list":
            _write_msg({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = req.get("params") or {}
            try:
                res = _call_tool(str(params.get("name", "")), dict(params.get("arguments") or {}))
                _write_msg(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"content": [{"type": "text", "text": json.dumps(res, indent=2)}]},
                    }
                )
            except Exception as exc:
                _write_msg(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": f"Error: {exc}"}],
                            "isError": True,
                        },
                    }
                )
        elif req_id is not None:
            _write_msg({"jsonrpc": "2.0", "id": req_id, "result": {}})


if __name__ == "__main__":
    main()
