"""CLI client for local and cross-PC AI-to-AI Bridge interactions."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.agent_bridge import load_agent_config, save_agent_config
from backend.config import load_config


def _base_url() -> str:
    cfg = load_config()
    return f"http://127.0.0.1:{cfg.port}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Remote PC Control AI Bridge CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show local agent config, peers, and shared secret")

    p_pair = sub.add_parser("pair", help="Add/update a peer PC URL or set shared secret")
    p_pair.add_argument("--name", required=True, help="Peer hostname/alias (e.g. thien)")
    p_pair.add_argument("--url", required=True, help="Peer base URL (e.g. http://192.168.0.20:38417)")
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

    args = parser.parse_args()

    if args.cmd == "status":
        cfg = load_agent_config()
        print(json.dumps(cfg, indent=2))
        return 0

    if args.cmd == "pair":
        cfg = load_agent_config()
        cfg.setdefault("peers", {})[args.name] = {"url": args.url.rstrip("/")}
        if args.secret:
            cfg["shared_secret"] = args.secret
        save_agent_config(cfg)
        print(f"Paired peer '{args.name}' -> {args.url}")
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
