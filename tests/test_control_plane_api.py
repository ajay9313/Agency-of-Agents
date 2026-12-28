import hashlib
import json
import os
import secrets
import uuid
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from backend.control_plane.app import create_app
from backend.control_plane.db import ControlPlaneDB, ControlPlaneDBConfig


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load_control_plane_db() -> ControlPlaneDB:
    svc_file = Path.home() / ".agency_of_agents" / "service_db_passwords.json"
    if not svc_file.exists():
        pytest.skip("service_db_passwords.json not found")
    pws = json.loads(svc_file.read_text(encoding="utf-8"))
    cp_pw = pws.get("agency_control_plane")
    if not cp_pw:
        pytest.skip("agency_control_plane password not synced")
    return ControlPlaneDB(
        ControlPlaneDBConfig(
            host="127.0.0.1",
            port=5432,
            dbname="agency_db",
            user="agency_control_plane",
            password=cp_pw,
        )
    )


@pytest.fixture()
def api_sandbox():
    admin_pw = os.environ.get("PG_ADMIN_PW") or os.environ.get("AGENCY_PG_ADMIN_PW")
    if not admin_pw:
        pytest.skip("PG_ADMIN_PW not set for live Control Plane API integration tests")

    conn = psycopg.connect(
        host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=admin_pw, autocommit=False
    )
    project_id = uuid.uuid4()
    req_uid = uuid.uuid4()
    adm_uid = uuid.uuid4()
    req_tok = secrets.token_urlsafe(24)
    adm_tok = secrets.token_urlsafe(24)

    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO projects.projects (project_id, name, status) VALUES (%s, %s, 'CREATED')",
            (project_id, f"CP API Test {project_id.hex[:8]}"),
        )
        for uid, uname, is_adm, tok in (
            (req_uid, f"cp_req_{project_id.hex[:8]}", False, req_tok),
            (adm_uid, f"cp_adm_{project_id.hex[:8]}", True, adm_tok),
        ):
            cur.execute(
                "INSERT INTO security.users (user_id, username, password_hash, is_admin, is_enabled) VALUES (%s, %s, 'test', %s, TRUE)",
                (uid, uname, is_adm),
            )
            cur.execute(
                "INSERT INTO security.sessions (user_id, token_hash, expires_at) VALUES (%s, %s, clock_timestamp() + INTERVAL '1 hour')",
                (uid, _sha256(tok)),
            )
    conn.commit()

    def make_task(role="SE-02", status="VALIDATING", title="API Task"):
        tid = uuid.uuid4()
        paths = {
            "CREATED": [],
            "PENDING": ["PENDING"],
            "IN_PROGRESS": ["PENDING", "ASSIGNED", "IN_PROGRESS"],
            "VALIDATING": ["PENDING", "ASSIGNED", "IN_PROGRESS", "VALIDATING"],
            "FAILED": ["PENDING", "ASSIGNED", "IN_PROGRESS", "FAILED"],
        }
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO tasks.tasks (task_id, project_id, assigned_role_code, title, instruction, status) VALUES (%s, %s, %s, %s, 'Test', 'CREATED')",
                (tid, project_id, role, title),
            )
            for st in paths[status]:
                cur.execute("UPDATE tasks.tasks SET status = %s WHERE task_id = %s", (st, tid))
        conn.commit()
        return tid

    def make_lease(task_id, role="QA-01", state="RECONCILING"):
        exec_id = uuid.uuid4()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO execution.leases (execution_id, project_id, task_id, role_code, attempt, owner_id, lease_epoch, state) VALUES (%s, %s, %s, %s, 1, 'WF-00:88801', 1, %s)",
                (exec_id, project_id, task_id, role, state),
            )
            cur.execute(
                "UPDATE execution.slots SET execution_id = %s, lease_epoch = 1, claimed_at = clock_timestamp() WHERE slot_id = 'AGENT-01' AND execution_id IS NULL RETURNING slot_id",
                (exec_id,),
            )
            assert cur.fetchone() is not None, "AGENT-01 must be free"
        conn.commit()
        return exec_id

    client = TestClient(create_app(_load_control_plane_db()))

    try:
        yield {
            "client": client,
            "project_id": project_id,
            "req_headers": {"Authorization": f"Bearer {req_tok}"},
            "adm_headers": {"Authorization": f"Bearer {adm_tok}"},
            "make_task": make_task,
            "make_lease": make_lease,
        }
    finally:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("UPDATE execution.slots SET execution_id = NULL, lease_epoch = NULL, claimed_at = NULL WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM execution.release_evidence WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM execution.resource_claims WHERE execution_id IN (SELECT execution_id FROM execution.leases WHERE project_id = %s)", (project_id,))
            cur.execute("DELETE FROM execution.failed_tasks WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM observability.errors WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM security.audit_logs WHERE project_id = %s OR user_id IN (%s, %s)", (project_id, req_uid, adm_uid))
            cur.execute("DELETE FROM approvals.approvals WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM execution.leases WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM tasks.state_history WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM tasks.tasks WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM projects.projects WHERE project_id = %s", (project_id,))
            cur.execute("DELETE FROM security.sessions WHERE user_id IN (%s, %s)", (req_uid, adm_uid))
            cur.execute("DELETE FROM security.users WHERE user_id IN (%s, %s)", (req_uid, adm_uid))
        conn.commit()
        conn.close()


def test_control_plane_auth_and_rbac(api_sandbox):
    c = api_sandbox["client"]
    assert c.get("/health").status_code == 200
    assert c.get("/v1/status").status_code == 401
    assert c.get("/v1/status", headers={"Authorization": "Bearer invalid-token"}).status_code == 401
    assert c.get("/v1/status", headers=api_sandbox["req_headers"]).status_code == 200
    # Non-admin requester cannot run admin sweep
    assert c.post("/v1/recovery/sweep", headers=api_sandbox["req_headers"]).status_code == 403


def test_control_plane_approvals_recovery_retry_and_cancel_e2e(api_sandbox):
    c = api_sandbox["client"]
    pid = str(api_sandbox["project_id"])
    req_h = api_sandbox["req_headers"]
    adm_h = api_sandbox["adm_headers"]

    # 1. Approval gate request (requester) -> approve (admin) -> consume
    t_app = str(api_sandbox["make_task"](status="VALIDATING", title="Approval API Task"))
    thash = _sha256("artifact-v1")
    r = c.post("/v1/approvals/request", headers=req_h, json={
        "project_id": pid,
        "task_id": t_app,
        "gate_code": "AG04",
        "operation_key": "release:prod",
        "target_version": "1.0",
        "target_hash": thash,
    })
    assert r.status_code == 200, r.text
    aid = r.json()["approval_id"]
    assert r.json()["task_status"] == "UNDER_REVIEW"

    # Admin approves
    r = c.post(f"/v1/approvals/{aid}/decide", headers=adm_h, json={
        "decision": "APPROVED",
        "reason": "Verified via Control Plane API",
        "next_task_state": "COMPLETED",
        "consume_immediately": False,
    })
    assert r.status_code == 200, r.text
    assert r.json()["task_status"] == "COMPLETED"

    # Consume once -> 200; second consume -> 409
    assert c.post(f"/v1/approvals/{aid}/consume", headers=req_h, json={"operation_key": "release:prod", "target_hash": thash}).status_code == 200
    assert c.post(f"/v1/approvals/{aid}/consume", headers=req_h, json={"operation_key": "release:prod", "target_hash": thash}).status_code == 409

    # 2. Stalled execution recovery -> retry -> safe cancellation
    t_rec = str(api_sandbox["make_task"](role="QA-01", status="IN_PROGRESS", title="Recovery API Task"))
    ex_id = str(api_sandbox["make_lease"](uuid.UUID(t_rec), role="QA-01", state="RECONCILING"))

    r = c.post(f"/v1/recovery/executions/{ex_id}/recover", headers=adm_h, json={
        "lease_epoch": 1,
        "evidence_ref": "n8n execution confirmed stopped",
    })
    assert r.status_code == 200, r.text
    assert r.json()["task_status"] == "FAILED"
    assert r.json()["resources_released"] is True

    # Retry task -> PENDING
    r = c.post(f"/v1/tasks/{t_rec}/retry", headers=adm_h, json={"reason": "Retrying after fix", "delay_seconds": 0})
    assert r.status_code == 200, r.text
    assert r.json()["task_status"] == "PENDING"
    assert r.json()["next_attempt"] == 2

    # Safe cancellation of PENDING task -> CANCELLED_SAFELY
    r = c.post(f"/v1/tasks/{t_rec}/cancel", headers=adm_h, json={"reason": "No longer needed"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "TASK_CANCELLED"
    assert r.json()["release_required"] is False
