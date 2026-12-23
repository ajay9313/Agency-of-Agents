from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
import pytest

from backend.tool_executor.app import create_app
from backend.tool_executor.db import ToolDBConfig, ToolExecutorDBError, sanitize_db_error
from backend.tool_executor.service import (
    AuditedToolService,
    ToolOperationRequest,
    ToolServiceInputError,
)
from backend.workspace import _create_workspace


MOCK_PM_CRED = "a1b2c3d4" * 5
MOCK_BE_CRED = "e5f6a7b8" * 5


class FakeToolDB:
    def __init__(self, *, restrictions_by_role: dict[str, dict[str, dict]] | None = None):
        self.restrictions_by_role = restrictions_by_role or {
            "PM": {
                "workspace.list_files": {"allowed_subdirs": ["repository", "docs", "tests", "uploads", "artifacts"]},
                "workspace.read_file": {"allowed_subdirs": ["repository", "docs", "tests", "uploads"]},
                "workspace.write_file": {"allowed_subdirs": ["docs"]},
            },
            "BE": {
                "workspace.write_file": {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]},
                "pytest.run": {},
            },
        }
        self.ops: dict[tuple[UUID, str], dict] = {}
        self.ops_by_id: dict[UUID, dict] = {}
        self.begin_calls: list[dict] = []
        self.complete_calls: list[dict] = []
        self.fail_on_begin: ToolExecutorDBError | None = None
        self.fail_on_list: ToolExecutorDBError | None = None

    def list_role_tool_policies(self, role_code: str | None = None) -> list[dict]:
        if self.fail_on_list:
            raise self.fail_on_list
        rows = []
        for r_code, tools in sorted(self.restrictions_by_role.items()):
            if role_code is not None and r_code != role_code:
                continue
            for t_code, restr in sorted(tools.items()):
                rows.append({
                    "role_code": r_code,
                    "tool_code": t_code,
                    "is_allowed": True,
                    "restrictions": restr,
                    "timeout_seconds": 30,
                    "requires_approval": False,
                    "version": 1,
                })
        return rows

    def begin_tool_operation(
        self,
        *,
        project_id: UUID,
        task_id: UUID,
        execution_id: UUID,
        lease_epoch: int,
        role_code: str,
        agent_execution_id: str,
        tool_code: str,
        operation_key: str,
        target_ref: str,
        input_hash: str,
        approval_ref: str | None = None,
    ) -> dict:
        self.begin_calls.append({
            "project_id": project_id,
            "role_code": role_code,
            "tool_code": tool_code,
            "operation_key": operation_key,
            "target_ref": target_ref,
            "input_hash": input_hash,
        })
        if self.fail_on_begin:
            raise self.fail_on_begin

        role_tools = self.restrictions_by_role.get(role_code) or {}
        if tool_code not in role_tools:
            raise ToolExecutorDBError("TOOL_NOT_AUTHORIZED")

        key = (project_id, operation_key)
        existing = self.ops.get(key)
        if existing is not None:
            if existing["input_hash"] != input_hash or existing["tool_code"] != tool_code:
                raise ToolExecutorDBError("TOOL_OPERATION_CONFLICT")
            return {
                "status": "OPERATION_ALREADY_EXISTS",
                "operation_id": str(existing["operation_id"]),
                "operation_status": existing["status"],
                "result_ref": existing["result_ref"],
                "tool_code": tool_code,
                "role_code": role_code,
                "timeout_seconds": 30,
                "requires_approval": False,
                "restrictions": role_tools[tool_code],
            }

        op_id = uuid4()
        rec = {
            "operation_id": op_id,
            "status": "IN_PROGRESS",
            "result_ref": None,
            "input_hash": input_hash,
            "tool_code": tool_code,
        }
        self.ops[key] = rec
        self.ops_by_id[op_id] = rec
        return {
            "status": "OPERATION_STARTED",
            "operation_id": str(op_id),
            "operation_status": "IN_PROGRESS",
            "result_ref": None,
            "tool_code": tool_code,
            "role_code": role_code,
            "timeout_seconds": 30,
            "requires_approval": False,
            "restrictions": role_tools[tool_code],
        }

    def complete_tool_operation(
        self,
        *,
        operation_id: UUID,
        execution_id: UUID,
        lease_epoch: int,
        outcome: str,
        result_ref: str | None = None,
        evidence: dict | None = None,
        error_code: str | None = None,
    ) -> dict:
        rec = self.ops_by_id[operation_id]
        rec["status"] = outcome
        rec["result_ref"] = result_ref
        self.complete_calls.append({
            "operation_id": operation_id,
            "outcome": outcome,
            "result_ref": result_ref,
            "evidence": evidence or {},
            "error_code": error_code,
        })
        return {
            "status": "OPERATION_COMPLETED",
            "operation_id": str(operation_id),
            "operation_status": outcome,
            "verified_at": "2026-12-23T12:00:00Z" if outcome == "VERIFIED" else None,
        }


def _make_project(tmp_path: Path):
    storage_root = tmp_path / "projects"
    storage_root.mkdir(exist_ok=True)
    project_id = uuid4()
    ws = _create_workspace(project_id, storage_root, 1.0)
    return storage_root, project_id, Path(ws["workspace_path"])


def _secret_loader(name: str) -> str | None:
    return {
        "AGENCY_GW_CRED_PM": MOCK_PM_CRED,
        "AGENCY_GW_CRED_BE": MOCK_BE_CRED,
    }.get(name)


def test_db_config_and_error_sanitization():
    with pytest.raises(ToolExecutorDBError) as missing:
        ToolDBConfig.from_env({})
    assert missing.value.code == "TOOL_DB_CONFIG_MISSING"

    mock_pw = "mock-unit-db-" + "9" * 8
    with pytest.raises(ToolExecutorDBError) as bad_port:
        ToolDBConfig.from_env({"AGENCY_TOOL_DB_PASSWORD": mock_pw, "AGENCY_TOOL_DB_PORT": "bad"})
    assert bad_port.value.code == "TOOL_DB_CONFIG_INVALID"

    cfg = ToolDBConfig.from_env({"AGENCY_TOOL_DB_PASSWORD": mock_pw})
    assert cfg.user == "agency_tool_executor"
    assert cfg.port == 5432

    assert sanitize_db_error(psycopg.errors.RaiseException("TOOL_NOT_AUTHORIZED")).code == "TOOL_NOT_AUTHORIZED"
    assert sanitize_db_error(psycopg.errors.RaiseException("raw secret detail here")).code == "TOOL_DB_REJECTED"
    assert sanitize_db_error(psycopg.OperationalError("connection refused")).code == "TOOL_DB_UNAVAILABLE"


def test_audited_service_write_verify_and_idempotent_replay(tmp_path: Path):
    storage_root, project_id, ws = _make_project(tmp_path)
    db = FakeToolDB()
    service = AuditedToolService(db, storage_root=storage_root, min_free_disk_percent=1.0)

    req = ToolOperationRequest(
        project_id=project_id,
        task_id=uuid4(),
        execution_id=uuid4(),
        lease_epoch=1,
        role_code="PM",
        tool_code="workspace.write_file",
        operation_key="pm-plan-v1",
        arguments={"subdir": "docs", "relative_path": "plan.md", "content": "# Plan\nInitial scope\n"},
    )

    resp1 = service.execute_operation(req, agent_execution_id="WF01-EXEC-1")
    assert resp1.operation_status == "VERIFIED"
    assert resp1.idempotent_replay is False
    assert resp1.result is not None and resp1.result.status == "SUCCESS"
    assert resp1.result_ref == "docs/plan.md"
    assert (ws / "docs" / "plan.md").read_text(encoding="utf-8") == "# Plan\nInitial scope\n"

    # Evidence stores sha256/size only, never full file text
    ev = db.complete_calls[0]["evidence"]
    assert "sha256" in ev and "content" not in ev

    # Modify file externally to prove idempotent replay does not re-execute write
    (ws / "docs" / "plan.md").write_text("externally-kept", encoding="utf-8")
    resp2 = service.execute_operation(req, agent_execution_id="WF01-EXEC-1")
    assert resp2.idempotent_replay is True
    assert resp2.operation_id == resp1.operation_id
    assert resp2.result is None
    assert len(db.complete_calls) == 1
    assert (ws / "docs" / "plan.md").read_text(encoding="utf-8") == "externally-kept"


def test_audited_service_invalid_args_denied_subdir_and_timeout_uncertain(tmp_path: Path):
    storage_root, project_id, _ = _make_project(tmp_path)
    db = FakeToolDB()
    service = AuditedToolService(db, storage_root=storage_root, min_free_disk_percent=1.0)

    # Invalid tool arguments rejected before DB begin_tool_operation
    bad_req = ToolOperationRequest(
        project_id=project_id,
        task_id=uuid4(),
        execution_id=uuid4(),
        lease_epoch=1,
        role_code="PM",
        tool_code="workspace.write_file",
        operation_key="bad-args-1",
        arguments={"subdir": "docs", "unknown_field": True},
    )
    with pytest.raises(ToolServiceInputError) as err:
        service.execute_operation(bad_req, agent_execution_id="WF01-EXEC-1")
    assert err.value.code == "INVALID_TOOL_ARGUMENTS"
    assert len(db.begin_calls) == 0

    # PM writing repository/ violates DB-returned allowed_subdirs -> recorded as FAILED
    denied_req = ToolOperationRequest(
        project_id=project_id,
        task_id=uuid4(),
        execution_id=uuid4(),
        lease_epoch=1,
        role_code="PM",
        tool_code="workspace.write_file",
        operation_key="pm-bad-dir-1",
        arguments={"subdir": "repository", "relative_path": "x.py", "content": "x = 1\n"},
    )
    denied_resp = service.execute_operation(denied_req, agent_execution_id="WF01-EXEC-1")
    assert denied_resp.operation_status == "FAILED"
    assert denied_resp.result is not None and denied_resp.result.error_code == "SUBDIR_NOT_GRANTED"
    assert db.complete_calls[-1]["outcome"] == "FAILED"
    assert db.complete_calls[-1]["error_code"] == "SUBDIR_NOT_GRANTED"

    # Hanging pytest -> recorded as UNCERTAIN
    write_hang = ToolOperationRequest(
        project_id=project_id,
        task_id=uuid4(),
        execution_id=uuid4(),
        lease_epoch=1,
        role_code="BE",
        tool_code="workspace.write_file",
        operation_key="be-write-hang-1",
        arguments={
            "subdir": "repository",
            "relative_path": "tests/test_hang.py",
            "content": "import time\ndef test_h():\n    time.sleep(15)\n",
        },
    )
    assert service.execute_operation(write_hang, agent_execution_id="WF06-EXEC-1").operation_status == "VERIFIED"

    hang_req = ToolOperationRequest(
        project_id=project_id,
        task_id=uuid4(),
        execution_id=uuid4(),
        lease_epoch=1,
        role_code="BE",
        tool_code="pytest.run",
        operation_key="be-run-hang-1",
        arguments={"target_paths": ["tests/test_hang.py"], "timeout_seconds": 5},
    )
    hang_resp = service.execute_operation(hang_req, agent_execution_id="WF06-EXEC-1")
    assert hang_resp.operation_status == "UNCERTAIN"
    assert hang_resp.result is not None and hang_resp.result.status == "TIMEOUT"
    assert db.complete_calls[-1]["outcome"] == "UNCERTAIN"
    assert db.complete_calls[-1]["error_code"] == "TOOL_TIMEOUT"


def test_fastapi_disabled_by_default_and_health():
    db = FakeToolDB()
    client = TestClient(create_app(db=db, api_enabled=False, secret_loader=_secret_loader))

    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["service"] == "agency-tool-executor"
    assert body["api_enabled"] is False
    assert body["enabled_tool_count"] == 4

    assert client.post("/internal/v1/tools/execute", json={}).status_code == 404
    assert client.get("/internal/v1/tools/policies").status_code == 404


def test_fastapi_auth_policies_execute_and_error_mapping(tmp_path: Path):
    storage_root, project_id, _ = _make_project(tmp_path)
    db = FakeToolDB()
    client = TestClient(
        create_app(
            db=db,
            api_enabled=True,
            storage_root=storage_root,
            min_free_disk_percent=1.0,
            secret_loader=_secret_loader,
        )
    )

    # Auth runs before body validation (malformed JSON still returns 401)
    unauth = client.post(
        "/internal/v1/tools/execute",
        content=b"{not-valid-json",
        headers={"Content-Type": "application/json"},
    )
    assert unauth.status_code == 401

    pm_headers = {
        "Authorization": f"Bearer {MOCK_PM_CRED}",
        "X-Agency-Role": "PM",
        "X-Agency-Execution-Id": "WF01-EXEC-1",
    }

    pol = client.get("/internal/v1/tools/policies", headers=pm_headers)
    assert pol.status_code == 200
    assert pol.json()["role_code"] == "PM"
    assert len(pol.json()["policies"]) == 3

    # Role mismatch returns 403
    mismatch_payload = {
        "project_id": str(project_id),
        "task_id": str(uuid4()),
        "execution_id": str(uuid4()),
        "lease_epoch": 1,
        "role_code": "BE",
        "tool_code": "workspace.write_file",
        "operation_key": "mismatch-1",
        "arguments": {"subdir": "docs", "relative_path": "a.md", "content": "hi"},
    }
    r_mis = client.post("/internal/v1/tools/execute", json=mismatch_payload, headers=pm_headers)
    assert r_mis.status_code == 403
    assert r_mis.json()["error"] == "ROLE_MISMATCH"

    # Valid PM write -> 200 VERIFIED
    valid_payload = {
        "project_id": str(project_id),
        "task_id": str(uuid4()),
        "execution_id": str(uuid4()),
        "lease_epoch": 1,
        "role_code": "PM",
        "tool_code": "workspace.write_file",
        "operation_key": "http-doc-1",
        "arguments": {"subdir": "docs", "relative_path": "brief.md", "content": "# Brief\n"},
    }
    r_ok = client.post("/internal/v1/tools/execute", json=valid_payload, headers=pm_headers)
    assert r_ok.status_code == 200
    assert r_ok.json()["operation_status"] == "VERIFIED"
    assert r_ok.json()["idempotent_replay"] is False

    # Conflicting operation_key with different content -> 409 TOOL_OPERATION_CONFLICT
    conflict_payload = {
        **valid_payload,
        "arguments": {"subdir": "docs", "relative_path": "brief.md", "content": "# Different\n"},
    }
    r_conf = client.post("/internal/v1/tools/execute", json=conflict_payload, headers=pm_headers)
    assert r_conf.status_code == 409
    assert r_conf.json()["error"] == "TOOL_OPERATION_CONFLICT"

    # DB unavailable -> 503
    db.fail_on_begin = ToolExecutorDBError("TOOL_DB_UNAVAILABLE")
    r_503 = client.post(
        "/internal/v1/tools/execute",
        json={**valid_payload, "operation_key": "http-doc-2"},
        headers=pm_headers,
    )
    assert r_503.status_code == 503
    assert r_503.json()["error"] == "TOOL_DB_UNAVAILABLE"