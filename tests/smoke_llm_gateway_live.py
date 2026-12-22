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


BASE_URL = "http://127.0.0.1:8000"
EXPECTED_OLLAMA_DIGEST = "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0"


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
        time.sleep(0.5)
    raise RuntimeError(f"Gateway did not become healthy in time: {last_err}")


def _wait_for_terminal_status(
    client: httpx.Client,
    request_id: str,
    headers: dict[str, str],
    timeout_s: float,
) -> dict:
    deadline = time.monotonic() + timeout_s
    last_body = None
    while time.monotonic() < deadline:
        resp = client.get(
            f"{BASE_URL}/internal/v1/llm/requests/{request_id}",
            headers=headers,
            timeout=10.0,
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"GET status failed for {request_id}: HTTP {resp.status_code} {resp.text}"
            )
        body = resp.json()
        last_body = body
        if body.get("status") in ("COMPLETED", "FAILED", "CANCELLED", "RECONCILING"):
            return body
        time.sleep(1.0)
    raise TimeoutError(f"Timed out waiting for {request_id}; last status={last_body}")


def _make_payload(
    *,
    request_id: str,
    project_id: str,
    task_id: str,
    execution_id: str,
    lease_epoch: int,
    correlation_id: str,
    idempotency_key: str,
    role_id: str = "PM",
) -> dict:
    return {
        "schema_version": "1.0",
        "request_id": request_id,
        "project_id": project_id,
        "task_id": task_id,
        "execution_id": execution_id,
        "lease_epoch": lease_epoch,
        "role_id": role_id,
        "attempt": 1,
        "correlation_id": correlation_id,
        "idempotency_key": idempotency_key,
        "prompt_version": "gateway-smoke-v1",
        "context_refs": [],
        "output_schema_id": "gateway-smoke-result-v1",
        "task_class": "CLASSIFICATION",
        "input_budget": 512,
        "output_budget": 64,
    }


def main() -> int:
    for var in ("SMOKE_ADMIN_DB_PASSWORD", "AGENCY_GATEWAY_DB_PASSWORD", "AGENCY_GW_CRED_PM"):
        if not os.environ.get(var):
            raise RuntimeError(f"Missing required session environment variable: {var}")

    proc = None
    execution_id = None
    lease_epoch = None
    task_id = None
    project_id = None
    req1_id = str(uuid4())
    req2_id = str(uuid4())
    pm_cred = os.environ["AGENCY_GW_CRED_PM"]
    owner_suffix = f"GW-E2E-OWN-{uuid4().hex[:12]}"
    agent_exec_id = f"GW-E2E-AGT-{uuid4().hex[:12]}"

    try:
        with _admin_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        (SELECT count(*) FROM execution.leases WHERE released_at IS NULL),
                        (SELECT count(*) FROM tasks.tasks WHERE status IN ('PENDING', 'IN_PROGRESS')),
                        (SELECT count(*) FROM llm.requests WHERE status IN ('PENDING', 'DEFERRED', 'RESERVED', 'IN_PROGRESS', 'RECONCILING'))
                    """
                )
                open_leases, active_tasks, open_reqs = cur.fetchone()
                if (open_leases, active_tasks, open_reqs) != (0, 0, 0):
                    raise RuntimeError(
                        f"System not idle before smoke test: leases={open_leases}, tasks={active_tasks}, reqs={open_reqs}"
                    )

                cur.execute(
                    """
                    UPDATE llm.providers
                    SET is_enabled = TRUE,
                        privacy_verified = TRUE
                    WHERE provider_id = 'OLLAMA'
                      AND provider_type = 'LOCAL'
                      AND base_url = 'http://127.0.0.1:11434'
                    """
                )
                if cur.rowcount != 1:
                    raise RuntimeError("Failed to activate local OLLAMA provider row")

                cur.execute(
                    """
                    UPDATE llm.models
                    SET status = 'ACTIVE',
                        capabilities = capabilities || '{"task_classes":["CLASSIFICATION"]}'::jsonb
                    WHERE provider_id = 'OLLAMA'
                      AND model_name = 'qwen3:4b-instruct-2507-q4_K_M'
                      AND model_version = %s
                    """,
                    (EXPECTED_OLLAMA_DIGEST,),
                )
                if cur.rowcount != 1:
                    raise RuntimeError("Failed to activate pinned OLLAMA model row")

                cur.execute(
                    "UPDATE llm.gateway_control SET enabled = TRUE, online_enabled = FALSE, updated_at = now() WHERE singleton;"
                )
                cur.execute(
                    "UPDATE execution.dispatch_control SET enabled = TRUE WHERE singleton;"
                )

                cur.execute(
                    "SELECT n8n_workflow_id FROM agents.workflows WHERE workflow_code = 'WF-01' AND is_enabled;"
                )
                wf_row = cur.fetchone()
                if not wf_row:
                    raise RuntimeError("WF-01 is missing or disabled")
                workflow_id = wf_row[0]

                cur.execute(
                    "INSERT INTO projects.projects (name, description) VALUES (%s, %s) RETURNING project_id;",
                    ("Phase 4 Gateway Live Smoke Test", "Controlled local-only Ollama + cache E2E verification"),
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
                    RETURNING task_id, correlation_id;
                    """,
                    (project_id, "Gateway Live E2E Smoke Task", "AGENCY_LLM_GATEWAY_SMOKE_TEST"),
                )
                task_id, correlation_id = (str(x) for x in cur.fetchone())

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

        gw_env = {
            **os.environ,
            "AGENCY_GATEWAY_API_ENABLED": "true",
            "AGENCY_GATEWAY_WORKER_ENABLED": "true",
            "AGENCY_GATEWAY_DB_HOST": "127.0.0.1",
            "AGENCY_GATEWAY_DB_PORT": "5432",
            "AGENCY_GATEWAY_DB_NAME": "agency_db",
            "AGENCY_GATEWAY_DB_USER": "agency_llm_gateway",
            "AGENCY_GATEWAY_WORKER_ID": "GW-E2E-1",
        }
        gw_env.pop("SMOKE_ADMIN_DB_PASSWORD", None)

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "--factory",
                "backend.llm_gateway.app:create_runtime_app",
                "--host",
                "127.0.0.1",
                "--port",
                "8000",
                "--no-access-log",
            ],
            env=gw_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        headers = {
            "Authorization": f"Bearer {pm_cred}",
            "X-Agency-Role": "PM",
            "X-Agency-Execution-Id": agent_exec_id,
        }

        with httpx.Client(trust_env=False, follow_redirects=False) as client:
            health = _wait_for_health(client, timeout_s=20.0)
            print(json.dumps({"step": "HEALTH_OK", "health": health}))
            assert health.get("inference_enabled") is True, health
            assert health.get("online_enabled") is False, health
            assert health.get("worker_enabled") is True, health

            # Live auth guards
            r_unauth = client.post(f"{BASE_URL}/internal/v1/llm/requests", json={})
            assert r_unauth.status_code == 401, r_unauth.status_code

            bad_role_payload = _make_payload(
                request_id=str(uuid4()),
                project_id=project_id,
                task_id=task_id,
                execution_id=execution_id,
                lease_epoch=lease_epoch,
                correlation_id=correlation_id,
                idempotency_key=f"e2e-mismatch:{uuid4().hex[:8]}",
                role_id="SA",
            )
            r_mismatch = client.post(
                f"{BASE_URL}/internal/v1/llm/requests",
                json=bad_role_payload,
                headers=headers,
            )
            assert r_mismatch.status_code == 403, r_mismatch.status_code
            print(json.dumps({"step": "LIVE_AUTH_GUARDS_PASSED", "unauth": 401, "mismatch": 403}))

            # Request 1: live Ollama inference (cache miss)
            payload1 = _make_payload(
                request_id=req1_id,
                project_id=project_id,
                task_id=task_id,
                execution_id=execution_id,
                lease_epoch=lease_epoch,
                correlation_id=correlation_id,
                idempotency_key=f"e2e-req1:{req1_id}",
            )
            r1 = client.post(f"{BASE_URL}/internal/v1/llm/requests", json=payload1, headers=headers)
            assert r1.status_code == 202, (r1.status_code, r1.text)
            assert r1.json().get("status") == "REQUEST_CREATED", r1.json()

            r1_dup = client.post(f"{BASE_URL}/internal/v1/llm/requests", json=payload1, headers=headers)
            assert r1_dup.status_code == 200, (r1_dup.status_code, r1_dup.text)
            assert r1_dup.json().get("status") == "REQUEST_ALREADY_EXISTS", r1_dup.json()

            res1 = _wait_for_terminal_status(client, req1_id, headers, timeout_s=210.0)
            print(json.dumps({"step": "REQUEST_1_TERMINAL", "result": res1}))
            assert res1["status"] == "COMPLETED", res1
            assert res1["provider_id"] == "OLLAMA", res1
            assert res1["cache_hit"] is False, res1
            assert res1["fallback_used"] is False, res1
            assert res1.get("result") == {"answer": 42}, res1
            assert res1["actual_input_tokens"] > 0 and res1["actual_output_tokens"] > 0, res1

            artifact_path = Path(ws["workspace_path"]) / res1["artifact"]["relative_path"]
            assert artifact_path.is_file(), f"Missing artifact file: {artifact_path}"

            # Request 2: same scope/prompt/schema/budgets -> cache hit
            payload2 = _make_payload(
                request_id=req2_id,
                project_id=project_id,
                task_id=task_id,
                execution_id=execution_id,
                lease_epoch=lease_epoch,
                correlation_id=correlation_id,
                idempotency_key=f"e2e-req2:{req2_id}",
            )
            r2 = client.post(f"{BASE_URL}/internal/v1/llm/requests", json=payload2, headers=headers)
            assert r2.status_code == 202, (r2.status_code, r2.text)

            res2 = _wait_for_terminal_status(client, req2_id, headers, timeout_s=60.0)
            print(json.dumps({"step": "REQUEST_2_TERMINAL", "result": res2}))
            assert res2["status"] == "COMPLETED", res2
            assert res2["provider_id"] == "OLLAMA", res2
            assert res2["cache_hit"] is True, res2
            assert res2["actual_input_tokens"] == 0 and res2["actual_output_tokens"] == 0, res2
            assert res2.get("result") == {"answer": 42}, res2
            assert res2["artifact"]["content_hash"] == res1["artifact"]["content_hash"], (res1, res2)

        # Clean lease release via verified evidence
        with _admin_conn() as conn:
            with conn.cursor() as cur:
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
                        (%s::uuid, %s::bigint, clock_timestamp(), TRUE, %s, 'phase4-live-e2e-smoke', clock_timestamp());
                    """,
                    (execution_id, lease_epoch, f"smoke:{req1_id}:{req2_id}"),
                )
                cur.execute(
                    "SELECT execution.release_verified_attempt(%s::uuid, %s::bigint);",
                    (execution_id, lease_epoch),
                )
                cur.execute(
                    "SELECT count(*) FROM llm.result_cache WHERE project_id = %s::uuid;",
                    (project_id,),
                )
                cache_rows = cur.fetchone()[0]
            conn.commit()

        print(json.dumps({
            "step": "ALL_LIVE_E2E_CHECKS_PASSED",
            "cache_rows": cache_rows,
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

        # Always restore idle control flags and print final DB status
        try:
            with _admin_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE llm.gateway_control SET enabled = FALSE, online_enabled = FALSE, updated_at = now() WHERE singleton;"
                    )
                    cur.execute(
                        "UPDATE execution.dispatch_control SET enabled = FALSE WHERE singleton;"
                    )
                    cur.execute(
                        """
                        SELECT
                            (SELECT enabled FROM llm.gateway_control WHERE singleton),
                            (SELECT online_enabled FROM llm.gateway_control WHERE singleton),
                            (SELECT enabled FROM execution.dispatch_control WHERE singleton),
                            (SELECT count(*) FROM execution.leases WHERE released_at IS NULL),
                            (SELECT count(*) FROM tasks.tasks WHERE status IN ('PENDING', 'IN_PROGRESS')),
                            (SELECT count(*) FROM llm.requests WHERE status IN ('PENDING', 'DEFERRED', 'RESERVED', 'IN_PROGRESS', 'RECONCILING')),
                            (SELECT count(*) FROM execution.slots WHERE execution_id IS NOT NULL),
                            (SELECT count(*) FROM llm.providers WHERE provider_type = 'ONLINE' AND is_enabled)
                        """
                    )
                    state = cur.fetchone()
                conn.commit()
            print(json.dumps({
                "step": "FINAL_IDLE_STATE",
                "gateway_enabled": state[0],
                "online_enabled": state[1],
                "dispatch_enabled": state[2],
                "open_leases": state[3],
                "active_tasks": state[4],
                "open_llm_requests": state[5],
                "occupied_slots": state[6],
                "enabled_online_providers": state[7],
            }))
        except Exception as cleanup_exc:
            print(f"CLEANUP_WARNING: {cleanup_exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())