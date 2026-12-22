from uuid import uuid4

from fastapi.testclient import TestClient

from backend.llm_gateway.app import app, create_app, create_runtime_app
from backend.llm_gateway.db import GatewayDBError


MOCK_PM_CRED = "a1b2c3d4" * 8
MOCK_SA_CRED = "e5f6a7b8" * 8


def _creds(name: str) -> str | None:
    return {
        "AGENCY_GW_CRED_PM": MOCK_PM_CRED,
        "AGENCY_GW_CRED_SA": MOCK_SA_CRED,
    }.get(name)


def _valid_payload(role_id: str = "PM", request_id: str | None = None) -> dict:
    return {
        "schema_version": "1.0",
        "request_id": request_id or str(uuid4()),
        "project_id": str(uuid4()),
        "task_id": str(uuid4()),
        "execution_id": str(uuid4()),
        "lease_epoch": 1,
        "role_id": role_id,
        "attempt": 1,
        "correlation_id": str(uuid4()),
        "idempotency_key": "api-test-001",
        "prompt_version": "gateway-smoke-v1",
        "context_refs": [],
        "output_schema_id": "gateway-smoke-result-v1",
        "task_class": "CLASSIFICATION",
        "input_budget": 512,
        "output_budget": 64,
    }


def _headers(role: str = "PM", cred: str = MOCK_PM_CRED, exec_id: str = "wf01_178") -> dict:
    return {
        "Authorization": f"Bearer {cred}",
        "X-Agency-Role": role,
        "X-Agency-Execution-Id": exec_id,
    }


class _FakeDB:
    def __init__(self, *, create_res=None, create_exc=None, status_res=None, status_exc=None, gw_res=None, gw_exc=None):
        self.calls = []
        self._create_res = create_res
        self._create_exc = create_exc
        self._status_res = status_res
        self._status_exc = status_exc
        self._gw_res = gw_res or {
            "gateway_enabled": True,
            "online_enabled": False,
            "dispatch_enabled": True,
            "policy_version": 1,
            "slots": {"local_enabled": 1, "local_occupied": 0, "online_enabled": 0, "online_occupied": 0},
        }
        self._gw_exc = gw_exc

    def get_gateway_status(self):
        self.calls.append("get_gateway_status")
        if self._gw_exc is not None:
            raise self._gw_exc
        return self._gw_res

    def create_inference_request(self, payload, role, exec_id):
        self.calls.append(("create_inference_request", role, exec_id))
        if self._create_exc is not None:
            raise self._create_exc
        return self._create_res

    def get_inference_request_status(self, req_id, role, exec_id):
        self.calls.append(("get_inference_request_status", str(req_id), role, exec_id))
        if self._status_exc is not None:
            raise self._status_exc
        return self._status_res


class _FakeWorker:
    def __init__(self):
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self, timeout=10.0):
        self.stopped = True


def test_default_app_disabled_and_docs_hidden():
    client = TestClient(app)
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {
        "service": "agency-llm-gateway",
        "status": "alive",
        "inference_enabled": False,
    }
    assert client.post("/internal/v1/llm/requests", json={}).status_code == 404
    assert client.get(f"/internal/v1/llm/requests/{uuid4()}").status_code == 404
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404

    rt_off = TestClient(create_runtime_app({}))
    assert rt_off.post("/internal/v1/llm/requests", json={}).status_code == 404


def test_health_reflects_db_and_degrades_safely():
    ok_client = TestClient(create_app(db=_FakeDB(), inference_enabled=True, secret_loader=_creds))
    res = ok_client.get("/health")
    assert res.status_code == 200
    assert res.json()["inference_enabled"] is True
    assert res.json()["online_enabled"] is False
    assert res.json()["slots"]["local_enabled"] == 1

    down_db = _FakeDB(gw_exc=GatewayDBError("DATABASE_UNAVAILABLE", retryable=True))
    down_client = TestClient(create_app(db=down_db, inference_enabled=True, secret_loader=_creds))
    res_down = down_client.get("/health")
    assert res_down.status_code == 503
    assert res_down.json()["status"] == "degraded"
    assert res_down.json()["inference_enabled"] is False


def test_post_auth_before_body_and_validation_guards():
    db = _FakeDB(create_res={"status": "REQUEST_CREATED"})
    client = TestClient(create_app(db=db, inference_enabled=True, secret_loader=_creds))

    # Invalid JSON without auth must fail with 401 before body parsing
    assert client.post("/internal/v1/llm/requests", content=b"{bad").status_code == 401
    assert client.post(
        "/internal/v1/llm/requests",
        json=_valid_payload(),
        headers=_headers(role="PM", cred=MOCK_SA_CRED),
    ).status_code == 401
    assert client.post(
        "/internal/v1/llm/requests",
        json=_valid_payload(),
        headers=_headers(exec_id="invalid exec!"),
    ).status_code == 400
    assert client.post(
        "/internal/v1/llm/requests",
        json=_valid_payload(role_id="SA"),
        headers=_headers(role="PM"),
    ).status_code == 403
    assert client.post(
        "/internal/v1/llm/requests",
        content=b" " * 70000,
        headers=_headers(),
    ).status_code == 413

    bad_extra = _valid_payload()
    bad_extra["provider_override"] = "unapproved"
    res_extra = client.post("/internal/v1/llm/requests", json=bad_extra, headers=_headers())
    assert res_extra.status_code == 422
    assert res_extra.json() == {"detail": "INVALID_REQUEST_PAYLOAD"}
    assert db.calls == []


def test_post_submit_created_duplicate_conflict_and_unavailable():
    req = _valid_payload()
    db_new = _FakeDB(create_res={"status": "REQUEST_CREATED", "request_id": req["request_id"]})
    c_new = TestClient(create_app(db=db_new, inference_enabled=True, secret_loader=_creds))
    r_new = c_new.post("/internal/v1/llm/requests", json=req, headers=_headers())
    assert r_new.status_code == 202
    assert r_new.json()["status"] == "REQUEST_CREATED"

    db_dup = _FakeDB(create_res={"status": "REQUEST_ALREADY_EXISTS", "request_id": req["request_id"]})
    c_dup = TestClient(create_app(db=db_dup, inference_enabled=True, secret_loader=_creds))
    r_dup = c_dup.post("/internal/v1/llm/requests", json=req, headers=_headers())
    assert r_dup.status_code == 200

    db_conf = _FakeDB(create_res={"status": "CONFLICTING_LLM_REQUEST"})
    c_conf = TestClient(create_app(db=db_conf, inference_enabled=True, secret_loader=_creds))
    r_conf = c_conf.post("/internal/v1/llm/requests", json=req, headers=_headers())
    assert r_conf.status_code == 409
    assert r_conf.json() == {"detail": "CONFLICTING_LLM_REQUEST"}

    db_down = _FakeDB(create_exc=GatewayDBError("DATABASE_UNAVAILABLE", retryable=True))
    c_down = TestClient(create_app(db=db_down, inference_enabled=True, secret_loader=_creds))
    assert c_down.post("/internal/v1/llm/requests", json=req, headers=_headers()).status_code == 503


def test_get_status_scoping_and_verified_result():
    req_id = str(uuid4())
    proj_id = str(uuid4())
    art_id = str(uuid4())

    db_nf = _FakeDB(status_exc=GatewayDBError("LLM_REQUEST_NOT_FOUND"))
    c_nf = TestClient(create_app(db=db_nf, inference_enabled=True, secret_loader=_creds))
    assert c_nf.get(f"/internal/v1/llm/requests/{req_id}").status_code == 401
    assert c_nf.get("/internal/v1/llm/requests/not-a-uuid", headers=_headers()).status_code == 400
    assert c_nf.get(f"/internal/v1/llm/requests/{req_id}", headers=_headers()).status_code == 404

    completed_row = {
        "request_id": req_id,
        "project_id": proj_id,
        "status": "COMPLETED",
        "prompt_version": "gateway-smoke-v1",
        "output_schema_id": "gateway-smoke-result-v1",
        "artifact": {
            "artifact_id": art_id,
            "project_id": proj_id,
            "relative_path": f"artifacts/{art_id}.bin",
            "content_hash": "a" * 64,
            "file_size_bytes": 13,
        },
    }
    db_ok = _FakeDB(status_res=completed_row)
    c_ok = TestClient(
        create_app(
            db=db_ok,
            inference_enabled=True,
            secret_loader=_creds,
            cache_reader=lambda meta, proj, model: {"output": {"answer": 42}},
        )
    )
    r_ok = c_ok.get(f"/internal/v1/llm/requests/{req_id}", headers=_headers())
    assert r_ok.status_code == 200
    assert r_ok.json()["result"] == {"answer": 42}

    def bad_reader(meta, proj, model):
        raise ValueError("CACHE_CHECKSUM_MISMATCH")

    c_bad = TestClient(
        create_app(db=db_ok, inference_enabled=True, secret_loader=_creds, cache_reader=bad_reader)
    )
    r_bad = c_bad.get(f"/internal/v1/llm/requests/{req_id}", headers=_headers())
    assert r_bad.status_code == 503
    assert r_bad.json() == {"detail": "ARTIFACT_VERIFICATION_FAILED"}


def test_lifespan_starts_and_stops_worker():
    worker = _FakeWorker()
    runtime = create_app(
        db=_FakeDB(),
        worker=worker,
        inference_enabled=True,
        worker_enabled=True,
        secret_loader=_creds,
    )
    with TestClient(runtime) as client:
        assert worker.started is True
        assert client.get("/health").status_code == 200
    assert worker.stopped is True