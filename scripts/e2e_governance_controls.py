"""Live End-to-End Verification of Human Approvals, Task Recovery, Retries, and Safe Cancellation."""
import hashlib
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
import psycopg

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
CTL = ROOT / "scripts" / "agency_ctl.py"
PW = os.environ["PG_ADMIN_PW"]


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def run_ctl(*args: str, profile: str = "agency_operator", expect_ok: bool = True) -> tuple[int, str, str]:
    cmd = [str(PYTHON), str(CTL), "--profile", profile, *args]
    res = subprocess.run(cmd, cwd=str(ROOT), text=True, capture_output=True)
    if expect_ok and res.returncode != 0:
        raise RuntimeError(f"CLI failed ({' '.join(args)}): {res.stderr.strip() or res.stdout.strip()}")
    return res.returncode, res.stdout.strip(), res.stderr.strip()


def make_task(conn, project_id, role, status, title, parent_task_id=None):
    tid = uuid.uuid4()
    paths = {
        "CREATED": [],
        "PENDING": ["PENDING"],
        "ASSIGNED": ["PENDING", "ASSIGNED"],
        "IN_PROGRESS": ["PENDING", "ASSIGNED", "IN_PROGRESS"],
        "VALIDATING": ["PENDING", "ASSIGNED", "IN_PROGRESS", "VALIDATING"],
        "UNDER_REVIEW": ["PENDING", "ASSIGNED", "IN_PROGRESS", "UNDER_REVIEW"],
    }
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO tasks.tasks (task_id, project_id, parent_task_id, assigned_role_code, title, instruction, status) VALUES (%s, %s, %s, %s, %s, 'E2E Governance Check', 'CREATED')",
            (tid, project_id, parent_task_id, role, title),
        )
        for st in paths[status]:
            cur.execute("UPDATE tasks.tasks SET status = %s WHERE task_id = %s", (st, tid))
    conn.commit()
    return tid


def make_lease(conn, project_id, task_id, role, state="ACTIVE", owner="WF-00:77701"):
    exec_id = uuid.uuid4()
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO execution.leases (execution_id, project_id, task_id, role_code, attempt, owner_id, lease_epoch, state) VALUES (%s, %s, %s, %s, 1, %s, 1, %s)",
            (exec_id, project_id, task_id, role, owner, state),
        )
        cur.execute(
            "UPDATE execution.slots SET execution_id = %s, lease_epoch = 1, claimed_at = clock_timestamp() WHERE slot_id = 'AGENT-01' AND execution_id IS NULL RETURNING slot_id",
            (exec_id,),
        )
        if cur.fetchone() is None:
            raise RuntimeError("AGENT-01 slot is currently occupied")
    conn.commit()
    return exec_id


def main() -> int:
    conn = psycopg.connect(host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=PW)
    project_id = uuid.uuid4()

    with conn.cursor() as cur:
        cur.execute("INSERT INTO projects.projects (project_id, name, status) VALUES (%s, %s, 'CREATED')", (project_id, f"Live Gov E2E {project_id.hex[:8]}"))
        cur.execute("SELECT provider_id, model_id FROM llm.models LIMIT 1")
        provider_id, model_id = cur.fetchone()
    conn.commit()

    try:
        print("=== 1. Pillar 1: Human Approval Gates (CLI -> :8002 -> DB) ===")
        t_app = make_task(conn, project_id, "SE-02", "VALIDATING", "Live E2E Approval Gate Task")
        thash = sha256("e2e-deploy-v1")

        # Request via non-admin requester profile
        _, out, _ = run_ctl(
            "approvals", "request",
            "--project-id", str(project_id),
            "--task-id", str(t_app),
            "--gate", "AG03",
            "--operation-key", "e2e:release:v1",
            "--target-version", "1.0",
            "--target-hash", thash,
            profile="agency_requester",
        )
        req_res = json.loads(out)
        aid = req_res["approval_id"]
        assert req_res["task_status"] == "UNDER_REVIEW"

        # Verify non-admin cannot approve (403)
        rc, _, err = run_ctl("approvals", "approve", aid, "--reason", "Self attempt", profile="agency_requester", expect_ok=False)
        assert rc != 0 and "403" in err

        # Approve via admin operator profile -> COMPLETED
        _, out, _ = run_ctl("approvals", "approve", aid, "--reason", "Security review approved", "--next-state", "COMPLETED")
        dec_res = json.loads(out)
        assert dec_res["task_status"] == "COMPLETED"

        # Consume once -> OK, second consume -> 409
        _, out, _ = run_ctl("approvals", "consume", aid, "--operation-key", "e2e:release:v1", "--target-hash", thash)
        assert json.loads(out)["status"] == "APPROVAL_CONSUMED"
        rc, _, err = run_ctl("approvals", "consume", aid, "--operation-key", "e2e:release:v1", "--target-hash", thash, expect_ok=False)
        assert rc != 0 and "409" in err
        print("  PASS: request -> RBAC/SoD guard -> approve -> single-use consume")

        print("=== 2. Pillar 2 & 3: Stalled Task Recovery + Controlled Retries ===")
        t_rec = make_task(conn, project_id, "QA-01", "IN_PROGRESS", "Live E2E Stalled QA Task")
        ex_rec = make_lease(conn, project_id, t_rec, "QA-01", state="ACTIVE", owner="WF-00:77702")
        with conn.cursor() as cur:
            # Force lease expiry so sweep catches it
            cur.execute("UPDATE execution.leases SET heartbeat_at = now() - interval '5 minutes', expires_at = now() - interval '2 minutes' WHERE execution_id = %s", (ex_rec,))
            cur.execute(
                """
                INSERT INTO llm.requests (
                    request_id, project_id, task_id, execution_id, lease_epoch,
                    provider_id, model_id, correlation_id, idempotency_key,
                    prompt_version, policy_version, max_output_tokens, status,
                    request_payload, agent_execution_id, worker_id,
                    reserved_at, started_at, last_heartbeat_at
                )
                VALUES (%s, %s, %s, %s, 1, %s, %s, %s, %s, 'qa-01-v1', 1, 1024, 'RECONCILING', '{}'::jsonb, '77703', 'GW-WORKER-1', clock_timestamp(), clock_timestamp(), clock_timestamp())
                """,
                (uuid.uuid4(), project_id, t_rec, ex_rec, provider_id, model_id, uuid.uuid4(), f"llm:{ex_rec}:1"),
            )
            cur.execute("UPDATE execution.slots SET execution_id = %s, lease_epoch = 1, claimed_at = clock_timestamp() WHERE slot_id = 'LOCAL-01' AND execution_id IS NULL", (ex_rec,))
            cur.execute(
                """
                INSERT INTO execution.operations (
                    operation_id, project_id, task_id, execution_id, lease_epoch,
                    operation_key, operation_type, target_ref, input_hash, status
                )
                VALUES (%s, %s, %s, %s, 1, %s, 'write_file', 'tests/test_e2e.py', %s, 'IN_PROGRESS')
                """,
                (uuid.uuid4(), project_id, t_rec, ex_rec, f"op:{ex_rec}:1", sha256("e2e-op")),
            )
        conn.commit()

        _, out, _ = run_ctl("recover", "sweep")
        assert json.loads(out)["expired_leases_detected"] >= 1

        _, out, _ = run_ctl("recover", "execution", str(ex_rec), "--epoch", "1", "--evidence", "n8n execution 77702 verified stopped")
        rec_res = json.loads(out)
        assert rec_res["task_status"] == "TIMED_OUT", f"Expected TIMED_OUT after lease expiry sweep, got: {rec_res}"
        assert rec_res["llm_requests_reconciled"] == 1
        assert rec_res["operations_reconciled"] == 1
        assert rec_res["resources_released"] is True

        # Retry via CLI -> PENDING (attempt 2)
        _, out, _ = run_ctl("retry", str(t_rec), "--reason", "Fixed timeout, retrying attempt 2", "--delay", "0")
        ret_res = json.loads(out)
        assert ret_res["task_status"] == "PENDING"
        assert ret_res["next_attempt"] == 2
        print("  PASS: lease expiry sweep -> full recovery (LLM+tool+slots) -> retry requeue")

        print("=== 3. Pillar 4: Safe Cancellation (Active Lease + Cascading Child) ===")
        t_parent = make_task(conn, project_id, "BE-01", "IN_PROGRESS", "Live E2E Active Parent")
        t_child = make_task(conn, project_id, "BE-02", "PENDING", "Live E2E Child Subtask", parent_task_id=t_parent)
        ex_can = make_lease(conn, project_id, t_parent, "BE-01", state="ACTIVE", owner="WF-00:77704")

        _, out, _ = run_ctl("cancel", "request", str(t_parent), "--reason", "Operator aborted workflow", "--cascade")
        can_res = json.loads(out)
        assert can_res["status"] == "CANCELLATION_PENDING_RELEASE"
        assert can_res["release_required"] is True
        assert can_res["cascaded_children"] == 1

        _, out, _ = run_ctl("cancel", "finalize", str(ex_can), "--epoch", "1", "--evidence", "n8n execution 77704 canceled cleanly")
        fin_res = json.loads(out)
        assert fin_res["status"] == "CANCELLATION_FINALIZED"
        assert fin_res["resources_released"] is True

        with conn.cursor() as cur:
            cur.execute("SELECT slot_id, execution_id FROM execution.slots WHERE slot_id IN ('AGENT-01', 'LOCAL-01')")
            slots = cur.fetchall()
            assert all(ex is None for _, ex in slots), f"Leaked slots: {slots}"
            cur.execute("SELECT COUNT(*) FROM security.audit_logs WHERE project_id = %s", (project_id,))
            audit_cnt = cur.fetchone()[0]
            assert audit_cnt >= 6
        print(f"  PASS: cascading safe cancel -> finalized release -> 0 leaked slots ({audit_cnt} audit log entries recorded)")
        print("\n=== ALL 4 GOVERNANCE PILLARS VERIFIED LIVE E2E ===")
        return 0
    finally:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("UPDATE execution.slots SET execution_id = NULL, lease_epoch = NULL, claimed_at = NULL WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM llm.cache_claims WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM llm.reservations WHERE request_id IN (SELECT request_id FROM llm.requests WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM llm.requests WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM execution.operations WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM execution.release_evidence WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM execution.resource_claims WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM execution.failed_tasks WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM execution.task_results WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM execution.task_assignments WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM execution.agent_starts WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM observability.errors WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM security.audit_logs WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM approvals.approvals WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM execution.leases WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM tasks.state_history WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM tasks.tasks WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM projects.projects WHERE project_id = %s", (project_id,))
        conn.commit()
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
