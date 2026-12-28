"""Operator CLI for Agency Control Plane (:8002)."""
import argparse
import hashlib
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


SDIR = Path.home() / ".agency_of_agents"
DEFAULT_URL = os.environ.get("AGENCY_CONTROL_URL", "http://127.0.0.1:8002").rstrip("/")


def load_token(profile: str = "agency_operator") -> str:
    env_tok = os.environ.get("AGENCY_CONTROL_TOKEN", "").strip()
    if env_tok:
        return env_tok
    tok_file = SDIR / "control_plane_tokens.json"
    if tok_file.exists():
        data = json.loads(tok_file.read_text(encoding="utf-8"))
        if profile in data and isinstance(data[profile], dict) and data[profile].get("token"):
            return str(data[profile]["token"])
    raise SystemExit(
        f"Missing operator token. Set AGENCY_CONTROL_TOKEN or run scripts/start_agency_services.py (profile={profile})."
    )


def api_call(method: str, path: str, body: dict | None = None, profile: str = "agency_operator") -> dict:
    url = f"{DEFAULT_URL}{path}"
    headers = {"Authorization": f"Bearer {load_token(profile)}", "Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        print(f"HTTP {exc.code}: {raw}", file=sys.stderr)
        raise SystemExit(1) from None
    except urllib.error.URLError as exc:
        print(f"Connection error to {url}: {exc}", file=sys.stderr)
        raise SystemExit(1) from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agency_ctl", description="Agency-of-Agents Operator Control Plane CLI")
    parser.add_argument("--profile", default="agency_operator", help="Token profile in ~/.agency_of_agents/control_plane_tokens.json")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show dispatch state, slots, open leases, pending approvals, and failures")

    p_disp = sub.add_parser("dispatch", help="Enable or pause task dispatch")
    p_disp.add_argument("mode", choices=["on", "off"])
    p_disp.add_argument("--reason", required=True)

    p_app = sub.add_parser("approvals", help="Manage human approval gates (AG01-AG07)")
    app_sub = p_app.add_subparsers(dest="action", required=True)
    p_app_ls = app_sub.add_parser("list")
    p_app_ls.add_argument("--status", default=None)
    p_app_ls.add_argument("--project-id", default=None)
    p_app_ls.add_argument("--task-id", default=None)

    p_app_req = app_sub.add_parser("request")
    p_app_req.add_argument("--project-id", required=True)
    p_app_req.add_argument("--task-id", required=True)
    p_app_req.add_argument("--gate", required=True, choices=["AG01", "AG02", "AG03", "AG04", "AG05", "AG06", "AG07"])
    p_app_req.add_argument("--operation-key", required=True)
    p_app_req.add_argument("--target-version", default="1.0")
    p_app_req.add_argument("--target-hash", default=None)
    p_app_req.add_argument("--ttl-minutes", type=int, default=1440)

    for act in ("approve", "reject"):
        p_dec = app_sub.add_parser(act)
        p_dec.add_argument("approval_id")
        p_dec.add_argument("--reason", required=True)
        p_dec.add_argument("--next-state", default=None)
        if act == "approve":
            p_dec.add_argument("--consume", action="store_true")

    p_app_con = app_sub.add_parser("consume")
    p_app_con.add_argument("approval_id")
    p_app_con.add_argument("--operation-key", required=True)
    p_app_con.add_argument("--target-hash", required=True)

    p_app_rev = app_sub.add_parser("revoke")
    p_app_rev.add_argument("approval_id")
    p_app_rev.add_argument("--reason", required=True)

    app_sub.add_parser("expire")

    p_rec = sub.add_parser("recover", help="Inspect and recover stalled executions")
    rec_sub = p_rec.add_subparsers(dest="action", required=True)
    rec_sub.add_parser("list")
    rec_sub.add_parser("sweep")
    p_rec_ex = rec_sub.add_parser("execution")
    p_rec_ex.add_argument("execution_id")
    p_rec_ex.add_argument("--epoch", type=int, required=True)
    p_rec_ex.add_argument("--evidence", required=True)
    p_rec_ex.add_argument("--llm-resolution", default="CONFIRMED_CONSUMED", choices=["CONFIRMED_CONSUMED", "CONFIRMED_NOT_SENT"])
    p_rec_ex.add_argument("--op-resolution", default="FAILED", choices=["FAILED", "VERIFIED", "COMPENSATED"])

    p_fail = sub.add_parser("failures", help="Inspect or close failed task records")
    fail_sub = p_fail.add_subparsers(dest="action", required=True)
    p_fail_ls = fail_sub.add_parser("list")
    p_fail_ls.add_argument("--all", action="store_true")
    p_fail_cl = fail_sub.add_parser("close")
    p_fail_cl.add_argument("failure_id")
    p_fail_cl.add_argument("--reason", required=True)

    p_ret = sub.add_parser("retry", help="Authorize and requeue a task for retry")
    p_ret.add_argument("task_id")
    p_ret.add_argument("--reason", required=True)
    p_ret.add_argument("--delay", type=int, default=None)

    p_can = sub.add_parser("cancel", help="Request or finalize safe task cancellation")
    can_sub = p_can.add_subparsers(dest="action", required=True)
    p_can_req = can_sub.add_parser("request")
    p_can_req.add_argument("task_id")
    p_can_req.add_argument("--reason", required=True)
    p_can_req.add_argument("--cascade", action="store_true")
    p_can_fin = can_sub.add_parser("finalize")
    p_can_fin.add_argument("execution_id")
    p_can_fin.add_argument("--epoch", type=int, required=True)
    p_can_fin.add_argument("--evidence", required=True)

    args = parser.parse_args(argv)
    prof = args.profile

    if args.cmd == "status":
        res = api_call("GET", "/v1/status", profile=prof)
    elif args.cmd == "dispatch":
        res = api_call("POST", "/v1/dispatch", {"enabled": args.mode == "on", "reason": args.reason}, profile=prof)
    elif args.cmd == "approvals":
        if args.action == "list":
            qs = urllib.parse.urlencode({k: v for k, v in [("status", args.status), ("project_id", args.project_id), ("task_id", args.task_id)] if v})
            res = api_call("GET", f"/v1/approvals{('?' + qs) if qs else ''}", profile=prof)
        elif args.action == "request":
            thash = args.target_hash or hashlib.sha256(f"{args.task_id}:{args.operation_key}:{args.target_version}".encode()).hexdigest()
            res = api_call("POST", "/v1/approvals/request", {
                "project_id": args.project_id,
                "task_id": args.task_id,
                "gate_code": args.gate,
                "operation_key": args.operation_key,
                "target_version": args.target_version,
                "target_hash": thash,
                "expires_in_minutes": args.ttl_minutes,
            }, profile=prof)
        elif args.action in ("approve", "reject"):
            res = api_call("POST", f"/v1/approvals/{args.approval_id}/decide", {
                "decision": "APPROVED" if args.action == "approve" else "REJECTED",
                "reason": args.reason,
                "next_task_state": args.next_state,
                "consume_immediately": getattr(args, "consume", False),
            }, profile=prof)
        elif args.action == "consume":
            res = api_call("POST", f"/v1/approvals/{args.approval_id}/consume", {
                "operation_key": args.operation_key,
                "target_hash": args.target_hash,
            }, profile=prof)
        elif args.action == "revoke":
            res = api_call("POST", f"/v1/approvals/{args.approval_id}/revoke", {"reason": args.reason}, profile=prof)
        else:
            res = api_call("POST", "/v1/approvals/expire", {}, profile=prof)
    elif args.cmd == "recover":
        if args.action == "list":
            res = api_call("GET", "/v1/executions/open", profile=prof)
        elif args.action == "sweep":
            res = api_call("POST", "/v1/recovery/sweep", {}, profile=prof)
        else:
            res = api_call("POST", f"/v1/recovery/executions/{args.execution_id}/recover", {
                "lease_epoch": args.epoch,
                "evidence_ref": args.evidence,
                "llm_resolution": args.llm_resolution,
                "op_resolution": args.op_resolution,
            }, profile=prof)
    elif args.cmd == "failures":
        if args.action == "list":
            res = api_call("GET", f"/v1/failures?only_open={'false' if args.all else 'true'}", profile=prof)
        else:
            res = api_call("POST", f"/v1/failures/{args.failure_id}/close", {"reason": args.reason}, profile=prof)
    elif args.cmd == "retry":
        res = api_call("POST", f"/v1/tasks/{args.task_id}/retry", {"reason": args.reason, "delay_seconds": args.delay}, profile=prof)
    elif args.cmd == "cancel":
        if args.action == "request":
            res = api_call("POST", f"/v1/tasks/{args.task_id}/cancel", {"reason": args.reason, "cascade_children": args.cascade}, profile=prof)
        else:
            res = api_call("POST", f"/v1/executions/{args.execution_id}/cancel/finalize", {"lease_epoch": args.epoch, "evidence_ref": args.evidence}, profile=prof)
    else:
        raise SystemExit(2)

    print(json.dumps(res, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
