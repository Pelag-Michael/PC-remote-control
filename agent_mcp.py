"""Minimal stdio MCP server exposing AI-to-AI Bridge tools to IDE/CLI agents."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.config import load_config

TOOLS = [
    {
        "name": "peer_send",
        "description": "Send a task or query to a paired peer PC's AI agent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "peer": {"type": "string", "description": "Peer alias (e.g. thien)"},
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
]


def _call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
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
                        "serverInfo": {"name": "remote-pc-bridge", "version": "1.0.0"},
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
