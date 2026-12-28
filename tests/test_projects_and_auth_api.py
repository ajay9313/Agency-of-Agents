import json
import os
import secrets
import uuid
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from backend.control_plane.app import create_app
from backend.control_plane.auth import hash_password, verify_password
from backend.control_plane.db import ControlPlaneDB, ControlPlaneDBConfig


def _load_db() -> ControlPlaneDB:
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


def test_scrypt_password_hash_roundtrip():
    h = hash_password("StrongPass!2026")
    assert h.startswith("scrypt$")
    assert verify_password("StrongPass!2026", h) is True
    assert verify_password("WrongPass!2026", h) is False
    assert verify_password("StrongPass!2026", "not-a-valid-hash") is False


@pytest.fixture()
def live_api():
    admin_pw = os.environ.get("PG_ADMIN_PW") or os.environ.get("AGENCY_PG_ADMIN_PW")
    if not admin_pw:
        pytest.skip("PG_ADMIN_PW not set for live auth/projects API integration tests")

    conn = psycopg.connect(
        host="127.0.0.1", port=5432, dbname="agency_db", user="postgres", password=admin_pw, autocommit=False
    )
    suffix = uuid.uuid4().hex[:8]
    adm_user = f"ui_adm_{suffix}"
    req_user = f"ui_req_{suffix}"
    adm_pw = f"AdmPass_{secrets.token_hex(6)}"
    req_pw = f"ReqPass_{secrets.token_hex(6)}"
    created_projects: list[str] = []

    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO security.users (username, password_hash, is_admin, is_enabled) VALUES (%s, %s, TRUE, TRUE) RETURNING user_id",
            (adm_user, hash_password(adm_pw)),
        )
        adm_uid = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO security.users (username, password_hash, is_admin, is_enabled) VALUES (%s, %s, FALSE, TRUE) RETURNING user_id",
            (req_user, hash_password(req_pw)),
        )
        req_uid = cur.fetchone()[0]
    conn.commit()

    client = TestClient(create_app(_load_db()))

    try:
        yield {
            "client": client,
            "adm_user": adm_user,
            "adm_pw": adm_pw,
            "req_user": req_user,
            "req_pw": req_pw,
            "created_projects": created_projects,
        }
    finally:
        conn.rollback()
        with conn.cursor() as cur:
            for pid in created_projects:
                cur.execute("DELETE FROM security.audit_logs WHERE project_id = %s", (pid,))
                cur.execute("DELETE FROM approvals.approvals WHERE project_id = %s", (pid,))
                cur.execute("DELETE FROM tasks.state_history WHERE project_id = %s", (pid,))
                cur.execute("DELETE FROM tasks.tasks WHERE project_id = %s", (pid,))
                cur.execute("DELETE FROM projects.milestones WHERE project_id = %s", (pid,))
                cur.execute("DELETE FROM projects.requirements WHERE project_id = %s", (pid,))
                cur.execute("DELETE FROM projects.requests WHERE project_id = %s", (pid,))
                cur.execute("DELETE FROM projects.projects WHERE project_id = %s", (pid,))
            cur.execute("DELETE FROM security.audit_logs WHERE user_id IN (%s, %s) OR resource_id IN (%s, %s)", (adm_uid, req_uid, adm_user, req_user))
            cur.execute("DELETE FROM security.sessions WHERE user_id IN (%s, %s)", (adm_uid, req_uid))
            cur.execute("DELETE FROM security.users WHERE user_id IN (%s, %s)", (adm_uid, req_uid))
        conn.commit()
        conn.close()


def test_login_lockout_me_and_logout(live_api):
    c = live_api["client"]

    # 1. Wrong password 5 times locks out non-admin user
    for i in range(4):
        r = c.post("/v1/auth/login", json={"username": live_api["req_user"], "password": "wrong-password"})
        assert r.status_code == 401
    r_lock = c.post("/v1/auth/login", json={"username": live_api["req_user"], "password": "wrong-password"})
    assert r_lock.status_code == 423
    assert r_lock.json()["detail"]["error_code"] == "ACCOUNT_LOCKED"

    # Even right password fails while locked
    r_still = c.post("/v1/auth/login", json={"username": live_api["req_user"], "password": live_api["req_pw"]})
    assert r_still.status_code == 423

    # 2. Valid admin login -> /v1/auth/me -> /v1/auth/logout -> token rejected
    r_ok = c.post("/v1/auth/login", json={"username": live_api["adm_user"], "password": live_api["adm_pw"]})
    assert r_ok.status_code == 200, r_ok.text
    token = r_ok.json()["access_token"]
    assert r_ok.json()["user"]["username"] == live_api["adm_user"]
    assert r_ok.json()["user"]["is_admin"] is True

    headers = {"Authorization": f"Bearer {token}"}
    r_me = c.get("/v1/auth/me", headers=headers)
    assert r_me.status_code == 200
    assert r_me.json()["user"]["username"] == live_api["adm_user"]

    r_out = c.post("/v1/auth/logout", headers=headers)
    assert r_out.status_code == 200
    assert r_out.json()["status"] == "LOGGED_OUT"

    # Token is now revoked
    assert c.get("/v1/auth/me", headers=headers).status_code == 401


def test_project_management_full_crud_and_roles(live_api):
    c = live_api["client"]
    login = c.post("/v1/auth/login", json={"username": live_api["adm_user"], "password": live_api["adm_pw"]})
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    # 1. Roles list returns all 38 agent roles
    r_roles = c.get("/v1/roles", headers=headers)
    assert r_roles.status_code == 200
    assert r_roles.json()["count"] >= 38

    # 2. Create project
    r_create = c.post("/v1/projects", headers=headers, json={
        "name": "UI Project Management Test",
        "description": "End-to-end API validation project",
    })
    assert r_create.status_code == 201, r_create.text
    pid = r_create.json()["project_id"]
    live_api["created_projects"].append(pid)
    assert r_create.json()["status"] == "CREATED"

    # 3. Update project status -> ACTIVE
    r_upd = c.patch(f"/v1/projects/{pid}", headers=headers, json={"status": "ACTIVE", "description": "Active project"})
    assert r_upd.status_code == 200
    assert r_upd.json()["status"] == "ACTIVE"
    assert r_upd.json()["version"] == 2

    # 4. Create request (with idempotency replay check)
    r_req1 = c.post(f"/v1/projects/{pid}/requests", headers=headers, json={
        "request_type": "FEATURE",
        "request_content": "Build login and project management screens",
        "idempotency_key": f"idem-{pid}",
    })
    assert r_req1.status_code == 201
    req_id = r_req1.json()["request_id"]
    r_req2 = c.post(f"/v1/projects/{pid}/requests", headers=headers, json={
        "request_type": "FEATURE",
        "request_content": "Build login and project management screens",
        "idempotency_key": f"idem-{pid}",
    })
    assert r_req2.status_code == 201
    assert r_req2.json()["request_id"] == req_id
    assert r_req2.json()["idempotent_replay"] is True

    # 5. Create requirement & milestone & update milestone
    r_rq = c.post(f"/v1/projects/{pid}/requirements", headers=headers, json={
        "requirement_code": "REQ-01",
        "title": "Operator Login",
        "description": "Operators must authenticate with scrypt passwords and session tokens.",
        "acceptance_criteria": "Invalid password 5x triggers lockout.",
        "request_id": req_id,
    })
    assert r_rq.status_code == 201

    r_ms = c.post(f"/v1/projects/{pid}/milestones", headers=headers, json={
        "title": "M1: REST API & Login",
        "description": "Ship REST API + UI login",
        "target_date": "2026-12-31",
    })
    assert r_ms.status_code == 201
    ms_id = r_ms.json()["milestone_id"]

    r_ms_upd = c.patch(f"/v1/milestones/{ms_id}", headers=headers, json={"status": "COMPLETED"})
    assert r_ms_upd.status_code == 200
    assert r_ms_upd.json()["status"] == "COMPLETED"
    assert r_ms_upd.json()["completed_at"] is not None

    # 6. Create task (CREATED ? do not enqueue so orchestrator doesn't grab it during test)
    r_task = c.post(f"/v1/projects/{pid}/tasks", headers=headers, json={
        "assigned_role_code": "FE-01",
        "title": "Build Login Screen",
        "instruction": "Create the operator login screen wired to /v1/auth/login.",
        "priority": 75,
        "request_id": req_id,
        "enqueue_immediately": False,
    })
    assert r_task.status_code == 201, r_task.text
    assert r_task.json()["status"] == "CREATED"
    assert r_task.json()["assigned_role_code"] == "FE-01"

    # 7. List projects & fetch project detail
    r_list = c.get("/v1/projects", headers=headers, params={"search": "UI Project Management"})
    assert r_list.status_code == 200
    assert any(p["project_id"] == pid and p["total_tasks"] == 1 for p in r_list.json()["projects"])

    r_det = c.get(f"/v1/projects/{pid}", headers=headers)
    assert r_det.status_code == 200
    det = r_det.json()
    assert len(det["tasks"]) == 1
    assert len(det["requests"]) == 1
    assert len(det["requirements"]) == 1
    assert len(det["milestones"]) == 1
