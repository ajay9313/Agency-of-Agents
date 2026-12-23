import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

import httpx
import psycopg

from backend.workspace import create_workspace


BASE_URL = "http://127.0.0.1:8001"


def _admin_conn():
    return psycopg.connect(
        host="127.0.0.1",
        port=5432,
        dbname="agency_db",
        user="agency_user",
        password=os.environ["SMOKE_ADMIN_DB_PASSWORD"],
        connect_timeout=5,
        options="-c lock_timeout=5000 -c statement_timeout=15000",
    )


def _wait_for_health(client: httpx.Client, timeout_s: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last_err = None
    while time.monotonic() < deadline:
        try:
            resp = client.get(f"{BASE_URL}/health", timeout=2.0)
            if resp.status_code == 200:
                return resp.json()
            last_err = f"HTTP {resp.status_code}: {resp.text}"
        except httpx.HTTPError as exc:
            last_err = type(exc).__name__
        time.sleep(0.4)
    raise RuntimeError(f"Tool executor did not become healthy in time: {last_err}")


def main() -> int:
    for var in ("SMOKE_ADMIN_DB_PASSWORD", "AGENCY_TOOL_DB_PASSWORD", "AGENCY_GW_CRED_PM"):
        if not os.environ.get(var):
            raise RuntimeError(f"Missing required session environment variable: {var}")

    proc = None
    project_id = None
    task_id = None
    execution_id = None
    lease_epoch = None
    pm_cred = os.environ["AGENCY_GW_CRED_PM"]
    owner_suffix = f"TOOL-E2E-OWN-{uuid4().hex[:12]}"
    agent_exec_id = f"TOOL-E2E-AGT-{uuid4().hex[:12]}"

    try:
        with _admin_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        (SELECT count(*) FROM execution.leases WHERE released_at IS NULL),
                        (SELECT count(*) FROM tasks.tasks WHERE status IN ('PENDING', 'IN_PROGRESS')),
                        (SELECT count(*) FROM execution.operations WHERE status IN ('PLANNED', 'IN_PROGRESS', 'UNCERTAIN', 'RECONCILING'))
                    """
                )
                open_leases, active_tasks, unresolved_ops = cur.fetchone()
                if (open_leases, active_tasks, unresolved_ops) != (0, 0, 0):
                    raise RuntimeError(
                        f"System not idle before smoke test: leases={open_leases}, tasks={active_tasks}, ops={unresolved_ops}"
                    )

                cur.execute("UPDATE execution.dispatch_control SET enabled = TRUE WHERE singleton;")

                cur.execute(
                    "SELECT n8n_workflow_id FROM agents.workflows WHERE workflow_code = 'WF-01' AND is_enabled;"
                )
                wf_row = cur.fetchone()
                if not wf_row:
                    raise RuntimeError("WF-01 is missing or disabled")
                workflow_id = wf_row[0]

                cur.execute(
                    "INSERT INTO projects.projects (name, description) VALUES (%s, %s) RETURNING project_id;",
                    ("Phase 5 Tool Executor Live Smoke Test", "Controlled live HTTP -> PostgreSQL -> workspace verification"),
                )
                project_id = str(cur.fetchone()[0])

                ws = create_workspace(project_id)
                cur.execute(
                    "UPDATE projects.projects SET workspace_path = %s, repository_path = %s WHERE project_id = %s;",
                    (ws["workspace_path"], ws["repository_path"], project_id),
                )

                cur.execute(
                    """
                    INSERT INTO tasks.tasks (project_id, title, instruction, assigned_role_code)
                    VALUES (%s, %s, %s, 'PM')
                    RETURNING task_id;
                    """,
                    (project_id, "Tool Executor Live E2E Smoke Task", "AGENCY_TOOL_EXECUTOR_SMOKE_TEST"),
                )
                task_id = str(cur.fetchone()[0])

                cur.execute("UPDATE tasks.tasks SET status = 'PENDING' WHERE task_id = %s;", (task_id,))
                cur.execute(
                    "UPDATE tasks.tasks SET eligible_since = clock_timestamp() WHERE task_id = %s RETURNING version;",
                    (task_id,),
                )
                version = cur.fetchone()[0]

                cur.execute(
                    "SELECT execution.reserve_agent_attempt(%s::uuid, %s::uuid, %s::integer, %s::text, %s::text[]);",
                    (project_id, task_id, version, f"WF-00:{owner_suffix}", [f"PROJECT:{project_id}"]),
                )
                res_obj = cur.fetchone()[0]
                execution_id = str(res_obj["execution_id"])
                lease_epoch = int(res_obj["lease_epoch"])

                cur.execute(
                    "SELECT execution.prepare_task_assignment(%s::uuid, %s::bigint, %s::text);",
                    (execution_id, lease_epoch, owner_suffix),
                )
                cur.execute(
                    """
                    INSERT INTO execution.agent_starts
                        (execution_id, lease_epoch, workflow_code, workflow_id, agent_execution_id, database_role)
                    VALUES (%s::uuid, %s::bigint, 'WF-01', %s::text, %s::text, 'agency_agent_wf01');
                    """,
                    (execution_id, lease_epoch, workflow_id, agent_exec_id),
                )
                cur.execute("UPDATE tasks.tasks SET status = 'IN_PROGRESS' WHERE task_id = %s;", (task_id,))
            conn.commit()

        print(json.dumps({
            "step": "SETUP_COMPLETE",
            "project_id": project_id,
            "task_id": task_id,
            "execution_id": execution_id,
            "lease_epoch": lease_epoch,
        }))

        tool_env = {
            **os.environ,
            "AGENCY_TOOL_API_ENABLED": "true",
            "AGENCY_TOOL_DB_HOST": "127.0.0.1",
            "AGENCY_TOOL_DB_PORT": "5432",
            "AGENCY_TOOL_DB_NAME": "agency_db",
            "AGENCY_TOOL_DB_USER": "agency_tool_executor",
        }
        tool_env.pop("SMOKE_ADMIN_DB_PASSWORD", None)

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "--factory",
                "backend.tool_executor.app:create_runtime_app",
                "--host",
                "127.0.0.1",
                "--port",
                "8001",
                "--no-access-log",
            ],
            env=tool_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        headers = {
            "Authorization": f"Bearer {pm_cred}",
            "X-Agency-Role": "PM",
            "X-Agency-Execution-Id": agent_exec_id,
        }

        def _base_req(tool_code: str, op_key: str, arguments: dict, role_code: str = "PM") -> dict:
            return {
                "project_id": project_id,
                "task_id": task_id,
                "execution_id": execution_id,
                "lease_epoch": lease_epoch,
                "role_code": role_code,
                "tool_code": tool_code,
                "operation_key": op_key,
                "arguments": arguments,
            }

        with httpx.Client(trust_env=False, follow_redirects=False, timeout=15.0) as client:
            health = _wait_for_health(client, timeout_s=20.0)
            print(json.dumps({"step": "HEALTH_OK", "health": health}))
            assert health.get("api_enabled") is True, health
            assert health.get("enabled_tool_count") == 7, health
            assert health.get("role_grant_count") == 44, health

            # Auth guards (401 unauth, 403 role mismatch)
            assert client.post(f"{BASE_URL}/internal/v1/tools/execute", json={}).status_code == 401
            r_mis = client.post(
                f"{BASE_URL}/internal/v1/tools/execute",
                json=_base_req("workspace.list_files", "op-mis", {"subdir": "docs"}, role_code="BE"),
                headers=headers,
            )
            assert r_mis.status_code == 403 and r_mis.json().get("error") == "ROLE_MISMATCH", r_mis.text

            # Live policy lookup for PM
            pol = client.get(f"{BASE_URL}/internal/v1/tools/policies", headers=headers)
            assert pol.status_code == 200 and len(pol.json()["policies"]) == 3, pol.text
            print(json.dumps({"step": "AUTH_AND_POLICIES_OK", "pm_policy_count": 3}))

            # 1. PM writes docs/pm-brief.md -> VERIFIED
            brief_text = "# Project Brief\nVerified via live tool executor.\n"
            write_payload = _base_req(
                "workspace.write_file",
                "smoke-write-brief-1",
                {"subdir": "docs", "relative_path": "pm-brief.md", "content": brief_text},
            )
            r_write = client.post(f"{BASE_URL}/internal/v1/tools/execute", json=write_payload, headers=headers)
            assert r_write.status_code == 200, (r_write.status_code, r_write.text)
            w_body = r_write.json()
            assert w_body["operation_status"] == "VERIFIED", w_body
            assert w_body["idempotent_replay"] is False, w_body
            assert w_body["result_ref"] == "docs/pm-brief.md", w_body

            brief_file = Path(ws["workspace_path"]) / "docs" / "pm-brief.md"
            assert brief_file.read_text(encoding="utf-8") == brief_text

            # 2. Idempotent replay returns existing VERIFIED operation without re-running
            r_replay = client.post(f"{BASE_URL}/internal/v1/tools/execute", json=write_payload, headers=headers)
            assert r_replay.status_code == 200, (r_replay.status_code, r_replay.text)
            rep_body = r_replay.json()
            assert rep_body["idempotent_replay"] is True, rep_body
            assert rep_body["operation_id"] == w_body["operation_id"], rep_body

            # 3. Conflicting payload on same operation_key -> 409
            r_conf = client.post(
                f"{BASE_URL}/internal/v1/tools/execute",
                json=_base_req(
                    "workspace.write_file",
                    "smoke-write-brief-1",
                    {"subdir": "docs", "relative_path": "pm-brief.md", "content": "different"},
                ),
                headers=headers,
            )
            assert r_conf.status_code == 409 and r_conf.json().get("error") == "TOOL_OPERATION_CONFLICT", r_conf.text

            # 4. PM reads docs/pm-brief.md -> VERIFIED
            r_read = client.post(
                f"{BASE_URL}/internal/v1/tools/execute",
                json=_base_req(
                    "workspace.read_file",
                    "smoke-read-brief-1",
                    {"subdir": "docs", "relative_path": "pm-brief.md"},
                ),
                headers=headers,
            )
            assert r_read.status_code == 200, (r_read.status_code, r_read.text)
            read_body = r_read.json()
            assert read_body["operation_status"] == "VERIFIED", read_body
            assert read_body["result"]["output"]["content"] == brief_text, read_body

            # 5. Unauthorized tool for PM (git.commit) -> 403 from DB
            r_unauth_tool = client.post(
                f"{BASE_URL}/internal/v1/tools/execute",
                json=_base_req(
                    "git.commit",
                    "smoke-pm-git-commit-1",
                    {"paths": ["README.md"], "message": "should be denied"},
                ),
                headers=headers,
            )
            assert r_unauth_tool.status_code == 403 and r_unauth_tool.json().get("error") == "TOOL_NOT_AUTHORIZED", r_unauth_tool.text

            # 6. Disallowed subdir for PM write (repository/) -> recorded as FAILED (SUBDIR_NOT_GRANTED)
            r_bad_dir = client.post(
                f"{BASE_URL}/internal/v1/tools/execute",
                json=_base_req(
                    "workspace.write_file",
                    "smoke-pm-bad-dir-1",
                    {"subdir": "repository", "relative_path": "nope.py", "content": "x = 1\n"},
                ),
                headers=headers,
            )
            assert r_bad_dir.status_code == 200, (r_bad_dir.status_code, r_bad_dir.text)
            bd_body = r_bad_dir.json()
            assert bd_body["operation_status"] == "FAILED", bd_body
            assert bd_body["result"]["error_code"] == "SUBDIR_NOT_GRANTED", bd_body

            print(json.dumps({
                "step": "LIVE_TOOL_CALLS_PASSED",
                "write_op_id": w_body["operation_id"],
                "read_op_id": read_body["operation_id"],
                "denied_subdir_op_id": bd_body["operation_id"],
            }))

        # Verify audit records and cleanly release the lease
        with _admin_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT status, count(*)
                    FROM execution.operations
                    WHERE execution_id = %s::uuid
                    GROUP BY status
                    ORDER BY status;
                    """,
                    (execution_id,),
                )
                op_counts = dict(cur.fetchall())
                assert op_counts == {"FAILED": 1, "VERIFIED": 2}, op_counts

                cur.execute(
                    """
                    SELECT count(*)
                    FROM observability.logs
                    WHERE execution_id = %s::uuid
                      AND event_type LIKE 'TOOL_OPERATION_%%';
                    """,
                    (execution_id,),
                )
                log_count = cur.fetchone()[0]
                assert log_count == 6, log_count

                cur.execute("UPDATE tasks.tasks SET status = 'VALIDATING' WHERE task_id = %s;", (task_id,))
                cur.execute(
                    "UPDATE tasks.tasks SET status = 'COMPLETED', completed_at = clock_timestamp() WHERE task_id = %s;",
                    (task_id,),
                )
                cur.execute(
                    "UPDATE execution.leases SET state = 'STOPPING' WHERE execution_id = %s::uuid AND lease_epoch = %s::bigint;",
                    (execution_id, lease_epoch),
                )
                cur.execute(
                    """
                    INSERT INTO execution.release_evidence
                        (execution_id, lease_epoch, stopped_at, effects_reconciled, evidence_ref, verified_by, verified_at)
                    VALUES
                        (%s::uuid, %s::bigint, clock_timestamp(), TRUE, %s, 'phase5-tool-live-smoke', clock_timestamp());
                    """,
                    (execution_id, lease_epoch, f"tool-smoke:{execution_id}"),
                )
                cur.execute(
                    "SELECT execution.release_verified_attempt(%s::uuid, %s::bigint);",
                    (execution_id, lease_epoch),
                )
            conn.commit()

        print(json.dumps({
            "step": "ALL_LIVE_TOOL_E2E_CHECKS_PASSED",
            "operation_counts": op_counts,
            "audit_log_rows": log_count,
            "lease_released": True,
        }))
        return 0
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if proc is not None and proc.returncode not in (0, -15, 1, None):
            stderr_tail = (proc.stderr.read() if proc.stderr else "")[-1500:]
            if stderr_tail:
                print("UVICORN_STDERR_TAIL:", stderr_tail, file=sys.stderr)

        try:
            with _admin_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE execution.dispatch_control SET enabled = FALSE WHERE singleton;")
                    cur.execute(
                        """
                        SELECT
                            (SELECT enabled FROM execution.dispatch_control WHERE singleton),
                            (SELECT count(*) FROM execution.leases WHERE released_at IS NULL),
                            (SELECT count(*) FROM tasks.tasks WHERE status IN ('PENDING', 'IN_PROGRESS')),
                            (SELECT count(*) FROM execution.slots WHERE execution_id IS NOT NULL),
                            (SELECT count(*) FROM execution.operations WHERE status IN ('PLANNED', 'IN_PROGRESS', 'UNCERTAIN', 'RECONCILING'))
                        """
                    )
                    state = cur.fetchone()
                conn.commit()
            print(json.dumps({
                "step": "FINAL_IDLE_STATE",
                "dispatch_enabled": state[0],
                "open_leases": state[1],
                "active_tasks": state[2],
                "occupied_slots": state[3],
                "unresolved_operations": state[4],
            }))
        except Exception as cleanup_exc:
            print(f"CLEANUP_WARNING: {cleanup_exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())