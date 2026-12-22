from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
import pytest

from backend.llm_gateway.auth import (
    AuthenticatedCaller,
    GatewayAuthError,
    authenticate_agent_request,
    role_cred_env_name,
    verify_caller_matches_role,
)
from backend.llm_gateway.db import (
    GatewayDB,
    GatewayDBConfig,
    GatewayDBError,
    load_db_config_from_env,
)


MOCK_DB_VAL = "mock-db-unit-val-99999"
MOCK_PM_CRED = "a1b2c3d4" * 8
MOCK_SA_CRED = "e5f6a7b8" * 8


class _FakeDiag:
    def __init__(self, primary: str):
        self.message_primary = primary


class _FakeDBError(psycopg.ProgrammingError):
    def __init__(self, primary: str):
        super().__init__(primary)
        self._diag = _FakeDiag(primary)

    @property
    def diag(self):
        return self._diag


class _FakeCursor:
    def __init__(self, store: dict, response_row=None, raise_exc=None):
        self._store = store
        self._response_row = response_row
        self._raise_exc = raise_exc

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, query, params):
        self._store["query"] = query
        self._store["params"] = params
        if self._raise_exc is not None:
            raise self._raise_exc

    def fetchone(self):
        return self._response_row


class _FakeConn:
    def __init__(self, store: dict, response_row=None, raise_exc=None):
        self._store = store
        self._response_row = response_row
        self._raise_exc = raise_exc

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self._store["closed"] = True
        self._store["rolled_back"] = exc_type is not None
        return False

    def cursor(self):
        return _FakeCursor(self._store, self._response_row, self._raise_exc)


def _db_loader(name: str) -> str | None:
    if name == "AGENCY_GATEWAY_DB_PASSWORD":
        return MOCK_DB_VAL
    return None


def _role_loader(name: str) -> str | None:
    values = {
        "AGENCY_GW_CRED_PM": MOCK_PM_CRED,
        "AGENCY_GW_CRED_SA": MOCK_SA_CRED,
        "AGENCY_GW_CRED_TL": "short-val",
    }
    return values.get(name)


def test_db_config_defaults_and_guards():
    cfg = load_db_config_from_env({})
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 5432
    assert cfg.dbname == "agency_db"
    assert cfg.user == "agency_llm_gateway"

    with pytest.raises(GatewayDBError) as exc_host:
        GatewayDBConfig(host="0.0.0.0")
    assert exc_host.value.code == "INVALID_DB_HOST"

    with pytest.raises(GatewayDBError) as exc_role:
        GatewayDBConfig(user="agency_user")
    assert exc_role.value.code == "INVALID_DB_ROLE"

    with pytest.raises(GatewayDBError) as exc_port:
        load_db_config_from_env({"AGENCY_GATEWAY_DB_PORT": "bad"})
    assert exc_port.value.code == "INVALID_DB_PORT"


def test_db_missing_credential_fails_closed():
    called = {"connect": False}

    def fake_connect(**kwargs):
        called["connect"] = True
        raise AssertionError("connect_fn must not be called")

    db = GatewayDB(
        GatewayDBConfig(),
        secret_loader=lambda _: None,
        connect_fn=fake_connect,
    )
    with pytest.raises(GatewayDBError) as exc:
        db.get_gateway_status()
    assert exc.value.code == "DB_CREDENTIAL_MISSING"
    assert called["connect"] is False


def test_db_jsonb_call_and_timeout_options():
    captured = {}

    def fake_connect(**kwargs):
        captured["kwargs"] = kwargs
        return _FakeConn(captured, response_row=({"status": "REQUEST_CREATED"},))

    db = GatewayDB(GatewayDBConfig(), secret_loader=_db_loader, connect_fn=fake_connect)
    res = db.create_inference_request({"role_id": "PM"}, "PM", "exec-42")
    assert res == {"status": "REQUEST_CREATED"}
    assert captured["kwargs"]["user"] == "agency_llm_gateway"
    assert "statement_timeout=15000" in captured["kwargs"]["options"]
    assert "lock_timeout=5000" in captured["kwargs"]["options"]
    assert captured["query"] == "SELECT llm.create_inference_request(%s::jsonb, %s::text, %s::text);"
    assert isinstance(captured["params"][0], Jsonb)
    assert captured["params"][1:] == ("PM", "exec-42")
    assert captured["closed"] is True
    assert captured["rolled_back"] is False


def test_db_list_eligible_clamps_and_key_methods():
    captured = {}

    def fake_connect(**kwargs):
        return _FakeConn(captured, response_row=({"status": "OK"},))

    db = GatewayDB(GatewayDBConfig(), secret_loader=_db_loader, connect_fn=fake_connect)
    db.list_eligible_requests(999)
    assert captured["params"] == (20,)
    db.list_eligible_requests(0)
    assert captured["params"] == (1,)

    req_id = uuid4()
    win_id = uuid4()
    db.record_provider_rate_limit_429(req_id, "W1", win_id, retry_after_seconds=60, quota_confirmed_unconsumed=False)
    assert "record_provider_rate_limit_429" in captured["query"]
    assert captured["params"] == (str(req_id), "W1", str(win_id), 60, None, False)

    db.record_circuit_outcome(req_id, "W1", False, error_code="INFERENCE_TIMEOUT", security_failure=True)
    assert "record_circuit_outcome" in captured["query"]
    assert captured["params"] == (str(req_id), "W1", False, "INFERENCE_TIMEOUT", True)


def test_db_error_sanitization():
    def op_err(**kwargs):
        raise psycopg.OperationalError(MOCK_DB_VAL)

    db_op = GatewayDB(GatewayDBConfig(), secret_loader=_db_loader, connect_fn=op_err)
    with pytest.raises(GatewayDBError) as exc_op:
        db_op.get_gateway_status()
    assert exc_op.value.code == "DATABASE_UNAVAILABLE"
    assert exc_op.value.retryable is True
    assert MOCK_DB_VAL not in str(exc_op.value)

    cap_domain = {}

    def domain_err(**kwargs):
        return _FakeConn(cap_domain, raise_exc=_FakeDBError("LLM_REQUEST_NOT_FOUND: hidden detail"))

    db_dom = GatewayDB(GatewayDBConfig(), secret_loader=_db_loader, connect_fn=domain_err)
    with pytest.raises(GatewayDBError) as exc_dom:
        db_dom.get_inference_request_status(uuid4(), "PM", "101")
    assert exc_dom.value.code == "LLM_REQUEST_NOT_FOUND"
    assert exc_dom.value.retryable is False
    assert cap_domain["rolled_back"] is True

    cap_raw = {}

    def raw_err(**kwargs):
        return _FakeConn(cap_raw, raise_exc=_FakeDBError(f"syntax error near {MOCK_DB_VAL}"))

    db_raw = GatewayDB(GatewayDBConfig(), secret_loader=_db_loader, connect_fn=raw_err)
    with pytest.raises(GatewayDBError) as exc_raw:
        db_raw.get_gateway_status()
    assert exc_raw.value.code == "DATABASE_ERROR"
    assert MOCK_DB_VAL not in str(exc_raw.value)


def test_auth_env_mapping_and_success():
    assert role_cred_env_name("PM") == "AGENCY_GW_CRED_PM"
    assert role_cred_env_name("FE-01") == "AGENCY_GW_CRED_FE_01"

    with pytest.raises(GatewayAuthError) as exc_bad:
        role_cred_env_name("pm-lower")
    assert exc_bad.value.status_code == 401

    caller = authenticate_agent_request(
        "Bearer " + MOCK_PM_CRED,
        "PM",
        "wf01_exec_178",
        secret_loader=_role_loader,
    )
    assert caller == AuthenticatedCaller(role_id="PM", agent_execution_id="wf01_exec_178")
    verify_caller_matches_role(caller, "PM")

    with pytest.raises(GatewayAuthError) as exc_mismatch:
        verify_caller_matches_role(caller, "SA")
    assert exc_mismatch.value.code == "ROLE_MISMATCH"
    assert exc_mismatch.value.status_code == 403


@pytest.mark.parametrize(
    ("auth_hdr", "role_hdr", "exec_hdr", "expected_status", "expected_code"),
    [
        (None, "PM", "101", 401, "GATEWAY_AUTH_FAILED"),
        ("Basic " + MOCK_PM_CRED, "PM", "101", 401, "GATEWAY_AUTH_FAILED"),
        ("Bearer " + MOCK_PM_CRED, "SA", "101", 401, "GATEWAY_AUTH_FAILED"),
        ("Bearer " + MOCK_PM_CRED, "BE", "101", 401, "GATEWAY_AUTH_FAILED"),
        ("Bearer " + "short-val", "TL", "101", 401, "GATEWAY_AUTH_FAILED"),
        ("Bearer " + MOCK_PM_CRED + " extra", "PM", "101", 401, "GATEWAY_AUTH_FAILED"),
        ("Bearer " + MOCK_PM_CRED, "PM", "bad exec id!", 400, "INVALID_AGENT_EXECUTION_ID"),
        ("Bearer " + MOCK_PM_CRED, "PM", None, 400, "INVALID_AGENT_EXECUTION_ID"),
    ],
)
def test_auth_rejections(auth_hdr, role_hdr, exec_hdr, expected_status, expected_code):
    with pytest.raises(GatewayAuthError) as exc:
        authenticate_agent_request(auth_hdr, role_hdr, exec_hdr, secret_loader=_role_loader)
    assert exc.value.status_code == expected_status
    assert exc.value.code == expected_code