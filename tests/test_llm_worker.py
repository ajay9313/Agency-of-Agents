import hashlib
import time
from uuid import uuid4

import httpx

from backend.llm_gateway.db import GatewayDBError
from backend.llm_gateway.online_adapters import ProviderCallError
from backend.llm_gateway.worker import GatewayWorker


LOCAL_DIGEST = "0" * 64
ARTIFACT_HASH = hashlib.sha256(b'{"answer":42}').hexdigest()


def _make_item(**overrides):
    proj = str(uuid4())
    task = str(uuid4())
    exe = str(uuid4())
    req = str(uuid4())
    corr = str(uuid4())
    payload = {
        "schema_version": "1.0",
        "request_id": req,
        "project_id": proj,
        "task_id": task,
        "execution_id": exe,
        "lease_epoch": 1,
        "role_id": "PM",
        "attempt": 1,
        "correlation_id": corr,
        "idempotency_key": f"worker-test:{req}",
        "prompt_version": "gateway-smoke-v1",
        "context_refs": [],
        "output_schema_id": "gateway-smoke-result-v1",
        "task_class": "CLASSIFICATION",
        "input_budget": 512,
        "output_budget": 64,
    }
    item = {
        "request_id": req,
        "project_id": proj,
        "task_id": task,
        "execution_id": exe,
        "lease_epoch": 1,
        "role_id": "PM",
        "prompt_version": "gateway-smoke-v1",
        "output_schema_id": "gateway-smoke-result-v1",
        "task_class": "CLASSIFICATION",
        "input_budget": 512,
        "output_budget": 64,
        "context_refs": [],
        "policy_version": 1,
        "status": "PENDING",
        "instruction": "AGENCY_LLM_GATEWAY_SMOKE_TEST",
        "acceptance_criteria": None,
        "request_payload": payload,
    }
    item.update(overrides)
    return item


class FakeDB:
    def __init__(self, *, eligible=None, route_res=None, plan=None, cache_seq=None, heartbeat_fail=False):
        self.calls = []
        self._eligible = eligible
        self._route_res = route_res or {"status": "INFERENCE_RESERVED", "external_processing_allowed": False}
        self._plan = plan
        self._cache_seq = list(cache_seq or [])
        self._heartbeat_fail = heartbeat_fail

    def list_eligible_requests(self, limit=5):
        self.calls.append(("list_eligible_requests", limit))
        return self._eligible if self._eligible is not None else {"gateway_enabled": True, "requests": []}

    def select_and_reserve_route(self, req_id, worker_id, est, inp_hash):
        self.calls.append(("select_and_reserve_route", str(req_id), worker_id, est))
        return self._route_res

    def get_reserved_execution_plan(self, req_id, worker_id):
        self.calls.append(("get_reserved_execution_plan", str(req_id)))
        return self._plan

    def prepare_local_cache(self, req_id, worker_id, cache_key=None, ppv=None):
        self.calls.append(("prepare_local_cache", cache_key is not None))
        return self._cache_seq.pop(0)

    def invalidate_local_cache(self, req_id, worker_id, artifact_id):
        self.calls.append(("invalidate_local_cache", artifact_id))
        return {"status": "CACHE_INVALIDATED"}

    def complete_cached_local_inference(self, req_id, worker_id, inp_hash, art_id, vhash, dur):
        self.calls.append(("complete_cached_local_inference", art_id, vhash))
        return {"status": "INFERENCE_COMPLETED", "artifact_id": art_id, "cache_hit": True}

    def begin_local_inference(self, req_id, worker_id, inp_hash):
        self.calls.append(("begin_local_inference", str(req_id)))
        return {"status": "INFERENCE_STARTED"}

    def begin_online_inference(self, req_id, worker_id, inp_hash):
        self.calls.append(("begin_online_inference", str(req_id)))
        return {"status": "INFERENCE_STARTED"}

    def renew_inference_heartbeat(self, req_id, worker_id):
        self.calls.append(("renew_inference_heartbeat", str(req_id)))
        if self._heartbeat_fail:
            raise GatewayDBError("DATABASE_UNAVAILABLE", retryable=True)
        return {"status": "INFERENCE_HEARTBEAT_RENEWED"}

    def complete_local_inference(self, req_id, worker_id, inp_hash, mver, meta, ain, aout, dur):
        self.calls.append(("complete_local_inference", ain, aout, meta["content_hash"]))
        return {"status": "INFERENCE_COMPLETED", "artifact_id": meta["artifact_id"], "cache_stored": True}

    def complete_online_inference(self, req_id, worker_id, inp_hash, mver, meta, ain, aout, dur):
        self.calls.append(("complete_online_inference", ain, aout, meta["content_hash"]))
        return {"status": "INFERENCE_COMPLETED", "artifact_id": meta["artifact_id"], "over_estimate": False}

    def release_online_reservation_pre_send(self, req_id, worker_id, inp_hash, reason):
        self.calls.append(("release_online_reservation_pre_send", reason))
        return {"status": "RESERVATIONS_RELEASED"}

    def mark_inference_reconciling(self, req_id, worker_id, code):
        self.calls.append(("mark_inference_reconciling", code))
        return {"status": "INFERENCE_RECONCILING"}

    def mark_online_inference_reconciling(self, req_id, worker_id, code):
        self.calls.append(("mark_online_inference_reconciling", code))
        return {"status": "INFERENCE_RECONCILING"}

    def record_provider_rate_limit_429(self, req_id, worker_id, window_id, retry_after_seconds=None, quota_confirmed_unconsumed=False):
        self.calls.append(("record_provider_rate_limit_429", window_id, retry_after_seconds, quota_confirmed_unconsumed))
        return {"status": "RATE_LIMITED_RECONCILING"}

    def record_circuit_outcome(self, req_id, worker_id, success, error_code=None, security_failure=False):
        self.calls.append(("record_circuit_outcome", success, error_code, security_failure))
        return {"status": "CIRCUIT_OUTCOME_RECORDED"}


def _local_plan():
    return {
        "provider_id": "OLLAMA",
        "provider_type": "LOCAL",
        "model_id": str(uuid4()),
        "model_name": "qwen3:4b-instruct-2507-q4_K_M",
        "model_version": LOCAL_DIGEST,
        "policy_version": 1,
        "provider_policy_version": 1,
        "context_limit": 4096,
        "output_limit": 1024,
    }


def _online_plan():
    return {
        "provider_id": "GROQ",
        "provider_type": "ONLINE",
        "base_url": "https://api.groq.com/openai/v1",
        "credential_ref": "TEST_GROQ_CRED",
        "privacy_policy": {"external_processing_allowed": True},
        "free_policy": {"no_automatic_paid_usage": True},
        "model_id": str(uuid4()),
        "model_name": "llama-3.3-70b-versatile",
        "model_version": "v1-mock",
        "policy_version": 1,
        "provider_policy_version": 1,
        "context_limit": 8192,
        "output_limit": 1024,
        "reservations": [{"window_id": str(uuid4()), "dimension": "RPM"}],
    }


def _fake_store(proj_id, art_id, content):
    return {
        "artifact_id": art_id,
        "project_id": proj_id,
        "relative_path": f"artifacts/{art_id}.bin",
        "content_hash": hashlib.sha256(content).hexdigest(),
        "file_size_bytes": len(content),
    }


def _local_ok(**kwargs):
    return {
        "provider": "OLLAMA",
        "model_version": LOCAL_DIGEST,
        "output": {"answer": 42},
        "usage": {"input_tokens": 33, "output_tokens": 8},
        "duration_ms": 120,
    }


def _online_ok(**kwargs):
    return {
        "provider": "GROQ",
        "model_version": "v1-mock",
        "output": {"answer": 42},
        "usage": {"input_tokens": 30, "output_tokens": 7},
        "duration_ms": 95,
    }


def test_local_cache_miss_full_lifecycle():
    item = _make_item()
    db = FakeDB(
        eligible={"gateway_enabled": True, "requests": [item]},
        plan=_local_plan(),
        cache_seq=[
            {"status": "CACHE_POLICY_READY", "provider_policy_version": 1},
            {"status": "CACHE_MISS"},
        ],
    )
    worker = GatewayWorker(db, local_generator=_local_ok, artifact_storer=_fake_store)
    res = worker.run_once()
    assert res["status"] == "INFERENCE_COMPLETED"
    assert res["cache_hit"] is False
    assert res["cache_stored"] is True
    assert res["output"] == {"answer": 42}
    names = [c[0] for c in db.calls]
    assert names == [
        "list_eligible_requests",
        "select_and_reserve_route",
        "get_reserved_execution_plan",
        "prepare_local_cache",
        "prepare_local_cache",
        "begin_local_inference",
        "complete_local_inference",
        "record_circuit_outcome",
    ]
    assert db.calls[-1] == ("record_circuit_outcome", True, None, False)


def test_local_cache_hit_skips_generation():
    item = _make_item()
    src_art = str(uuid4())
    db = FakeDB(
        plan=_local_plan(),
        cache_seq=[
            {"status": "CACHE_POLICY_READY", "provider_policy_version": 1},
            {"status": "CACHE_HIT_CANDIDATE", "artifact": {"artifact_id": src_art}},
        ],
    )

    def fail_gen(**kwargs):
        raise AssertionError("local generator must not run on cache hit")

    worker = GatewayWorker(
        db,
        local_generator=fail_gen,
        cache_reader=lambda meta, proj, model: {"artifact_id": src_art, "verified_hash": ARTIFACT_HASH, "output": {"answer": 42}},
    )
    res = worker.process_request_item(item)
    assert res["status"] == "CACHE_HIT_COMPLETED"
    assert res["inference_called"] is False
    assert res["input_tokens"] == 0
    assert res["output_tokens"] == 0
    assert "begin_local_inference" not in [c[0] for c in db.calls]


def test_local_corrupt_cache_invalidates_and_regenerates():
    item = _make_item()
    bad_art = str(uuid4())
    db = FakeDB(
        plan=_local_plan(),
        cache_seq=[
            {"status": "CACHE_POLICY_READY", "provider_policy_version": 1},
            {"status": "CACHE_HIT_CANDIDATE", "artifact": {"artifact_id": bad_art}},
            {"status": "CACHE_MISS"},
        ],
    )

    def bad_reader(meta, proj, model):
        raise ValueError("CACHE_CHECKSUM_MISMATCH")

    worker = GatewayWorker(db, local_generator=_local_ok, artifact_storer=_fake_store, cache_reader=bad_reader)
    res = worker.process_request_item(item)
    assert res["status"] == "INFERENCE_COMPLETED"
    assert ("invalidate_local_cache", bad_art) in db.calls
    assert "complete_local_inference" in [c[0] for c in db.calls]


def test_local_cache_busy_does_not_call_llm():
    item = _make_item()
    db = FakeDB(
        plan=_local_plan(),
        cache_seq=[
            {"status": "CACHE_POLICY_READY", "provider_policy_version": 1},
            {"status": "CACHE_BUSY"},
        ],
    )
    worker = GatewayWorker(db, local_generator=lambda **kw: (_ for _ in ()).throw(AssertionError("must not call LLM")))
    res = worker.process_request_item(item)
    assert res["status"] == "CACHE_BUSY"
    assert res["inference_called"] is False
    assert ("mark_inference_reconciling", "INFERENCE_COMPLETION_UNCERTAIN") in db.calls


def test_local_timeout_and_artifact_failure_reconcile():
    item = _make_item()
    db_to = FakeDB(plan=_local_plan(), cache_seq=[{"status": "CACHE_DISABLED"}])

    def timeout_gen(**kwargs):
        raise httpx.ReadTimeout("timed out")

    res_to = GatewayWorker(db_to, local_generator=timeout_gen).process_request_item(item)
    assert res_to["status"] == "INFERENCE_RECONCILING"
    assert res_to["reason"] == "INFERENCE_TIMEOUT"
    assert ("mark_inference_reconciling", "INFERENCE_TIMEOUT") in db_to.calls
    assert ("record_circuit_outcome", False, "INFERENCE_TIMEOUT", False) in db_to.calls

    db_st = FakeDB(plan=_local_plan(), cache_seq=[{"status": "CACHE_DISABLED"}])

    def fail_store(proj, art, data):
        raise RuntimeError("disk full")

    res_st = GatewayWorker(db_st, local_generator=_local_ok, artifact_storer=fail_store).process_request_item(item)
    assert res_st["reason"] == "INFERENCE_COMPLETION_UNCERTAIN"
    assert ("mark_inference_reconciling", "INFERENCE_COMPLETION_UNCERTAIN") in db_st.calls
    assert "complete_local_inference" not in [c[0] for c in db_st.calls]


def test_local_heartbeat_failure_prevents_completion():
    item = _make_item()
    db = FakeDB(plan=_local_plan(), cache_seq=[{"status": "CACHE_DISABLED"}], heartbeat_fail=True)

    def slow_ok(**kwargs):
        time.sleep(0.08)
        return _local_ok(**kwargs)

    worker = GatewayWorker(db, heartbeat_interval_seconds=0.02, local_generator=slow_ok, artifact_storer=_fake_store)
    res = worker.process_request_item(item)
    assert res["status"] == "INFERENCE_RECONCILING"
    assert res["reason"] == "INFERENCE_HEARTBEAT_FAILED"
    assert "complete_local_inference" not in [c[0] for c in db.calls]


def test_online_success_429_security_error_and_policy_abort():
    item = _make_item()
    plan = _online_plan()
    win_id = plan["reservations"][0]["window_id"]

    # Success
    db_ok = FakeDB(route_res={"status": "INFERENCE_RESERVED", "external_processing_allowed": True}, plan=plan)
    res_ok = GatewayWorker(db_ok, online_generator=_online_ok, artifact_storer=_fake_store).process_request_item(item)
    assert res_ok["status"] == "INFERENCE_COMPLETED"
    assert res_ok["provider_id"] == "GROQ"
    assert ("record_circuit_outcome", True, None, False) in db_ok.calls

    # 429 must keep reconciling and NOT touch circuit breaker
    db_429 = FakeDB(route_res={"status": "INFERENCE_RESERVED", "external_processing_allowed": True}, plan=plan)

    def raise_429(**kwargs):
        raise ProviderCallError("PROVIDER_RATE_LIMITED_429", "GROQ", retry_after_seconds=90, uncertain_consumption=True)

    res_429 = GatewayWorker(db_429, online_generator=raise_429).process_request_item(item)
    assert res_429["status"] == "RATE_LIMITED_RECONCILING"
    assert ("record_provider_rate_limit_429", win_id, 90, False) in db_429.calls
    assert "record_circuit_outcome" not in [c[0] for c in db_429.calls]

    # Unexpected paid usage triggers immediate security circuit breaker
    db_paid = FakeDB(route_res={"status": "INFERENCE_RESERVED", "external_processing_allowed": True}, plan=plan)

    def raise_paid(**kwargs):
        raise ProviderCallError("UNEXPECTED_PAID_USAGE", "GROQ", uncertain_consumption=True)

    res_paid = GatewayWorker(db_paid, online_generator=raise_paid).process_request_item(item)
    assert res_paid["status"] == "INFERENCE_RECONCILING"
    assert ("mark_online_inference_reconciling", "INFERENCE_COMPLETION_UNCERTAIN") in db_paid.calls
    assert ("record_circuit_outcome", False, "UNEXPECTED_PAID_USAGE", True) in db_paid.calls

    # Missing external authorization releases pre-send without calling online generator
    db_deny = FakeDB(route_res={"status": "INFERENCE_RESERVED", "external_processing_allowed": False}, plan=plan)
    res_deny = GatewayWorker(
        db_deny,
        online_generator=lambda **kw: (_ for _ in ()).throw(AssertionError("must not call online")),
    ).process_request_item(item)
    assert res_deny["status"] == "RELEASED_PRE_SEND"
    assert ("release_online_reservation_pre_send", "PRE_SEND_VALIDATION_FAILED") in db_deny.calls


def test_disabled_deferred_and_rejected_pre_route():
    db_off = FakeDB(eligible={"gateway_enabled": False, "requests": []})
    assert GatewayWorker(db_off).run_once() == {"status": "GATEWAY_DISABLED"}

    item = _make_item()
    db_def = FakeDB(route_res={"status": "ROUTE_DEFERRED", "reason": "NO_AVAILABLE_ROUTE_CAPACITY"})
    res_def = GatewayWorker(db_def).process_request_item(item)
    assert res_def["status"] == "ROUTE_DEFERRED"
    assert "get_reserved_execution_plan" not in [c[0] for c in db_def.calls]

    bad_item = _make_item(instruction="UNAPPROVED_INSTRUCTION")
    db_bad = FakeDB()
    res_bad = GatewayWorker(db_bad).process_request_item(bad_item)
    assert res_bad["status"] == "REJECTED_PRE_ROUTE"
    assert res_bad["reason"] == "PROMPT_INSTRUCTION_NOT_ALLOWED"
    assert "select_and_reserve_route" not in [c[0] for c in db_bad.calls]