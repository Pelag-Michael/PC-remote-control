"""CLI client for local and cross-PC AI-to-AI Bridge and Remote CLI sessions."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent_mcp import cli_request
from backend.agent_bridge import get_store, load_agent_config, save_agent_config
from backend.config import load_config


def _base_url() -> str:
    cfg = load_config()
    return f"http://127.0.0.1:{cfg.port}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Remote PC Control AI Bridge CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show local agent config, peers, and shared secret")

    p_pair = sub.add_parser("pair", help="Add/update a peer PC URL, optional PIN, or shared secret")
    p_pair.add_argument("--name", required=True, help="Peer hostname/alias (e.g. office-pc)")
    p_pair.add_argument("--url", required=True, help="Peer base URL (e.g. http://192.168.1.20:38417)")
    p_pair.add_argument("--pin", help="Optional peer dashboard PIN for remote CLI")
    p_pair.add_argument("--secret", help="Optional shared HMAC secret (copied from primary PC)")

    p_send = sub.add_parser("send", help="Send a prompt/task to a configured peer")
    p_send.add_argument("--to", required=True, help="Peer name")
    p_send.add_argument("--prompt", required=True, help="Prompt or task description")
    p_send.add_argument("--mode", default="read_only", choices=["read_only", "workspace_write", "exec_approved"])

    p_wait = sub.add_parser("wait", help="IoC long-poll for the next queued job on this PC")
    p_wait.add_argument("--timeout", type=float, default=60.0)
    p_wait.add_argument("--agent", default="any")

    p_claim = sub.add_parser("claim", help="Claim a queued job")
    p_claim.add_argument("job_id")
    p_claim.add_argument("--worker", default="local-cli")

    p_reply = sub.add_parser("reply", help="Submit reply for a job")
    p_reply.add_argument("job_id")
    p_reply.add_argument("--reply", required=True)
    p_reply.add_argument("--status", default="completed", choices=["completed", "failed"])

    sub.add_parser("inbox", help="List recent jobs on this PC")

    p_cpre = sub.add_parser("cli-presets", help="List available CLI presets on local or peer PC")
    p_cpre.add_argument("--peer", default="local")

    p_csess = sub.add_parser("cli-sessions", help="List open CLI sessions on local or peer PC")
    p_csess.add_argument("--peer", default="local")

    p_cstart = sub.add_parser("cli-start", help="Start a CLI session on local or peer PC")
    p_cstart.add_argument("--peer", default="local")
    p_cstart.add_argument("--preset", default="powershell")
    p_cstart.add_argument("--cwd", default=None)

    p_csend = sub.add_parser("cli-send", help="Send text or key to a CLI session")
    p_csend.add_argument("session_id")
    p_csend.add_argument("--peer", default="local")
    p_csend.add_argument("--text", default="")
    p_csend.add_argument("--key", choices=["enter", "ctrl_c", "tab", "esc", "up", "down", "backspace"])
    p_csend.add_argument("--no-enter", action="store_true")

    p_cread = sub.add_parser("cli-read", help="Read cleaned output from a CLI session")
    p_cread.add_argument("session_id")
    p_cread.add_argument("--peer", default="local")
    p_cread.add_argument("--since", type=int, default=0)
    p_cread.add_argument("--raw", action="store_true")

    p_cclose = sub.add_parser("cli-close", help="Close a CLI session")
    p_cclose.add_argument("session_id")
    p_cclose.add_argument("--peer", default="local")

    args = parser.parse_args()

    if args.cmd == "status":
        cfg = load_agent_config()
        print(json.dumps(cfg, indent=2))
        return 0

    if args.cmd == "pair":
        get_store().upsert_peer(args.name, args.url, pin=args.pin)
        if args.secret:
            cfg = load_agent_config()
            cfg["shared_secret"] = args.secret
            save_agent_config(cfg)
        print(f"Paired peer '{args.name}' -> {args.url}")
        return 0

    if args.cmd.startswith("cli-"):
        if args.cmd == "cli-presets":
            res = cli_request(args.peer, "GET", "/api/cli/presets")
        elif args.cmd == "cli-sessions":
            res = cli_request(args.peer, "GET", "/api/cli/sessions")
        elif args.cmd == "cli-start":
            body = {"preset": args.preset}
            if args.cwd:
                body["cwd"] = args.cwd
            res = cli_request(args.peer, "POST", "/api/cli/sessions", json_body=body)
        elif args.cmd == "cli-send":
            body = {"text": args.text, "enter": not args.no_enter}
            if args.key:
                body["key"] = args.key
            res = cli_request(args.peer, "POST", f"/api/cli/sessions/{args.session_id}/input", json_body=body)
        elif args.cmd == "cli-read":
            res = cli_request(
                args.peer,
                "GET",
                f"/api/cli/sessions/{args.session_id}/output",
                params={"since": args.since, "clean": not args.raw},
            )
        elif args.cmd == "cli-close":
            res = cli_request(args.peer, "DELETE", f"/api/cli/sessions/{args.session_id}")
        else:
            return 1
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    base = _base_url()
    with httpx.Client(timeout=310.0) as client:
        if args.cmd == "send":
            r = client.post(
                f"{base}/api/agent/send",
                json={"peer": args.to, "prompt": args.prompt, "mode": args.mode},
            )
        elif args.cmd == "wait":
            r = client.get(f"{base}/api/agent/wait", params={"timeout": args.timeout, "agent": args.agent})
        elif args.cmd == "claim":
            r = client.post(f"{base}/api/agent/jobs/{args.job_id}/claim", json={"worker": args.worker})
        elif args.cmd == "reply":
            r = client.post(
                f"{base}/api/agent/jobs/{args.job_id}/reply",
                json={"status": args.status, "reply": args.reply},
            )
        elif args.cmd == "inbox":
            r = client.get(f"{base}/api/agent/inbox")
        else:
            return 1

        print(json.dumps(r.json(), indent=2, ensure_ascii=False))
        return 0 if r.is_success else 1


if __name__ == "__main__":
    raise SystemExit(main())
