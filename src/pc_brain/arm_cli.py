"""User-only CLI to inspect, pause, grant one-time consent, or arm a specific PC-Brain session.

NEVER exposed as an MCP tool.
"""

from __future__ import annotations

import argparse
import json

from .gate import get_gate


def main() -> None:
    parser = argparse.ArgumentParser(description="PC-Brain user safety latch control")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show current PC-Brain & Skydive latch status")
    p_res = sub.add_parser("resume", help="Explicitly arm ONE specific PC-Brain session")
    p_res.add_argument("--session-id", required=True, help="Target session_id shown by gate_status")
    p_res.add_argument("--pid", type=int, required=True, help="Target server PID")
    p_res.add_argument("--ttl", type=int, default=1800, help="Auto-disarm TTL in seconds (default 1800)")
    p_pause = sub.add_parser("pause", help="One-way global pause across all sessions")
    p_pause.add_argument("--reason", default="user_cli_pause")
    p_con = sub.add_parser("consent", help="Issue a single-use consent token for sensitive reads")
    p_con.add_argument("--kind", required=True, choices=["clipboard", "recent_files"])
    p_con.add_argument("--session-id", required=True)
    p_con.add_argument("--ttl", type=int, default=120)

    args = parser.parse_args()
    gate = get_gate()
    if args.cmd == "status":
        paused, reason, meta = gate.get_effective_pause()
        print(json.dumps({"paused": paused, "reason": reason, "source": meta.get("source"), "raw": gate.read_gate_state()}, indent=2))
    elif args.cmd == "resume":
        print(json.dumps(gate.user_resume_and_arm(ttl_s=args.ttl, reason="user_cli_arm", target_session_id=args.session_id, target_pid=args.pid), indent=2))
    elif args.cmd == "pause":
        print(json.dumps(gate.emergency_stop(reason=args.reason), indent=2))
    elif args.cmd == "consent":
        tok = gate.issue_one_time_consent(data_kind=args.kind, session_id=args.session_id, ttl_s=args.ttl)
        print(json.dumps({"kind": args.kind, "session_id": args.session_id, "consent_token": tok, "ttl_s": args.ttl}, indent=2))


if __name__ == "__main__":
    main()
