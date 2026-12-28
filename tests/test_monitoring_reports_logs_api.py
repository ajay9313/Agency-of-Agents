import json
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from backend.control_plane.app import create_app
from backend.control_plane.db import ControlPlaneDB, ControlPlaneDBConfig


def _load_cp_config() -> ControlPlaneDBConfig:
    svc_file = Path.home() / ".agency_of_agents" / "service_db_passwords.json"
    if not svc_file.exists():
        pytest.skip("service_db_passwords.json not found")
    pws = json.loads(svc_file.read_text(encoding="utf-8"))
    cp_pw = pws.get("agency_control_plane")
    if not cp_pw:
        pytest.skip("agency_control_plane password not found")
    return ControlPlaneDBConfig(
        host="127.0.0.1",
        port=5432,
        dbname="agency_db",
        user="agency_control_plane",
        password=cp_pw,
    )


def _load_operator_token() -> str:
    tok_file = Path.home() / ".agency_of_agents" / "control_plane_tokens.json"
    if not tok_file.exists():
        pytest.skip("control_plane_tokens.json not found")
    data = json.loads(tok_file.read_text(encoding="utf-8"))
    tok = data.get("agency_operator", {}).get("token")
    if not tok:
        pytest.skip("agency_operator token not found")
    return tok


def test_control_plane_cannot_read_password_hash():
    cfg = _load_cp_config()
    with psycopg.connect(
        host=cfg.host, port=cfg.port, dbname=cfg.dbname, user=cfg.user, password=cfg.password
    ) as conn:
        with conn.cursor() as cur:
            # Allowed: non-secret identity columns
            cur.execute("SELECT user_id, username, is_admin, is_enabled FROM security.users LIMIT 1")
            assert cur.fetchone() is not None
            # Denied: password_hash must remain unreadable to agency_control_plane
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cur.execute("SELECT password_hash FROM security.users LIMIT 1")


def test_monitoring_reports_logs_and_exports_endpoints():
    client = TestClient(create_app(ControlPlaneDB(_load_cp_config())))
    headers = {"Authorization": f"Bearer {_load_operator_token()}"}

    # 1. Global task monitor
    r_tasks = client.get("/v1/tasks", headers=headers, params={"limit": 25})
    assert r_tasks.status_code == 200, r_tasks.text
    tasks_data = r_tasks.json()
    assert "tasks" in tasks_data and tasks_data["count"] == len(tasks_data["tasks"])

    if tasks_data["tasks"]:
        tid = tasks_data["tasks"][0]["task_id"]
        r_hist = client.get(f"/v1/tasks/{tid}/history", headers=headers)
        assert r_hist.status_code == 200, r_hist.text
        hist = r_hist.json()
        assert hist["task"]["task_id"] == tid
        assert "state_history" in hist and "leases" in hist and "errors" in hist

    # 2. Enriched approvals list
    r_app = client.get("/v1/approvals", headers=headers)
    assert r_app.status_code == 200, r_app.text
    assert "approvals" in r_app.json()

    # 3. Reports summary
    r_rep = client.get("/v1/reports/summary", headers=headers, params={"days": 14})
    assert r_rep.status_code == 200, r_rep.text
    rep = r_rep.json()
    assert rep["window_days"] == 14
    assert "totals" in rep and "tasks_by_status" in rep and "tasks_by_role" in rep
    assert "approvals_by_gate" in rep and "errors_by_category" in rep
    assert len(rep["daily_activity"]) == 14

    # 4. CSV & JSON exports
    r_csv = client.get("/v1/reports/export", headers=headers, params={"dataset": "projects", "format": "csv"})
    assert r_csv.status_code == 200
    assert "text/csv" in r_csv.headers["content-type"]
    assert "attachment;" in r_csv.headers["content-disposition"]

    r_json = client.get("/v1/reports/export", headers=headers, params={"dataset": "audit_logs", "format": "json"})
    assert r_json.status_code == 200
    assert "application/json" in r_json.headers["content-type"]
    assert "rows" in r_json.json()

    # Invalid export params rejected cleanly
    assert client.get("/v1/reports/export", headers=headers, params={"dataset": "invalid"}).status_code == 400
    assert client.get("/v1/reports/export", headers=headers, params={"format": "xml"}).status_code == 400

    # 5. Audit & error logs
    r_audit = client.get("/v1/logs/audit", headers=headers, params={"limit": 20})
    assert r_audit.status_code == 200, r_audit.text
    assert "logs" in r_audit.json()

    r_errs = client.get("/v1/logs/errors", headers=headers, params={"limit": 20})
    assert r_errs.status_code == 200, r_errs.text
    assert "errors" in r_errs.json()
