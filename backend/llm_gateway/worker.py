import json
import re
import threading
import time
from typing import Any, Callable, Mapping
from uuid import UUID

import httpx
from pydantic import ValidationError

from backend.artifact_storage import store_artifact
from backend.llm_gateway.cache_keys import build_local_cache_key
from backend.llm_gateway.cache_storage import read_verified_result
from backend.llm_gateway.contracts import LLMRequest
from backend.llm_gateway.db import GatewayDB, GatewayDBError
from backend.llm_gateway.local_inference import generate_local_json
from backend.llm_gateway.online_adapters import (
    OnlineProviderConfig,
    ProviderCallError,
    generate_online_json,
)
from backend.llm_gateway.prompt_registry import (
    PromptRegistryError,
    RenderedPrompt,
    render_from_eligible_request,
)
from backend.llm_gateway.token_budget import estimate_local_input_tokens


_WORKER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_SECURITY_ONLINE_ERRORS = frozenset({
    "PROVIDER_REDIRECT_BLOCKED",
    "UNEXPECTED_PAID_USAGE",
    "EXTERNAL_PROCESSING_NOT_AUTHORIZED",
    "FREE_ONLY_ENFORCEMENT_NOT_VERIFIED",
})
_ONLINE_RECONCILING_CODES = frozenset({
    "INFERENCE_TIMEOUT",
    "INFERENCE_TRANSPORT_ERROR",
    "INFERENCE_RESULT_INVALID",
    "INFERENCE_MODEL_CHANGED",
    "INFERENCE_HEARTBEAT_FAILED",
    "INFERENCE_COMPLETION_UNCERTAIN",
    "PROVIDER_RATE_LIMITED_429",
    "PROVIDER_SERVER_ERROR",
})
_PRE_SEND_ABORT_CODES = frozenset({
    "ONLINE_INFERENCE_DISABLED",
    "MODEL_NOT_AUTHORIZED",
    "INFERENCE_START_NOT_AUTHORIZED",
    "INVALID_INFERENCE_LEASE",
})


class _LeaseHeartbeat:
    def __init__(
        self,
        db: GatewayDB,
        request_id: str,
        worker_id: str,
        interval_seconds: float,
    ):
        self._db = db
        self._request_id = request_id
        self._worker_id = worker_id
        self._interval = interval_seconds
        self._stop = threading.Event()
        self.failed = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self._db.renew_inference_heartbeat(self._request_id, self._worker_id)
            except Exception:
                self.failed.set()
                return

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5.0)


def _canonical_json_bytes(output: Mapping[str, Any]) -> bytes:
    return json.dumps(
        dict(output),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _classify_local_error(exc: Exception) -> str:
    if str(exc) == "LOCAL_MODEL_VERSION_CHANGED":
        return "INFERENCE_MODEL_CHANGED"
    if isinstance(exc, httpx.TimeoutException):
        return "INFERENCE_TIMEOUT"
    if isinstance(exc, httpx.HTTPError):
        return "INFERENCE_TRANSPORT_ERROR"
    if isinstance(exc, (ValidationError, ValueError, KeyError, json.JSONDecodeError)):
        return "INFERENCE_RESULT_INVALID"
    return "INFERENCE_TRANSPORT_ERROR"


def _pick_rate_limit_window_id(reservations: list[Mapping[str, Any]]) -> str | None:
    for item in reservations:
        if item.get("dimension") in ("RPM", "RPD") and item.get("window_id"):
            return str(item["window_id"])
    for item in reservations:
        if item.get("window_id"):
            return str(item["window_id"])
    return None


class GatewayWorker:
    """Bounded single-flight worker driving durable LLM requests safely."""

    def __init__(
        self,
        db: GatewayDB,
        *,
        worker_id: str = "GW-WORKER-1",
        poll_interval_seconds: float = 2.0,
        heartbeat_interval_seconds: float = 15.0,
        local_generator: Callable[..., dict[str, Any]] = generate_local_json,
        online_generator: Callable[..., dict[str, Any]] = generate_online_json,
        artifact_storer: Callable[[str, str, bytes], dict[str, Any]] = store_artifact,
        cache_reader: Callable[..., dict[str, Any]] = read_verified_result,
    ):
        if not isinstance(worker_id, str) or not _WORKER_ID_RE.fullmatch(worker_id):
            raise ValueError("INVALID_WORKER_ID")
        if poll_interval_seconds <= 0 or heartbeat_interval_seconds <= 0:
            raise ValueError("INVALID_WORKER_INTERVAL")

        self.db = db
        self.worker_id = worker_id
        self.poll_interval_seconds = float(poll_interval_seconds)
        self.heartbeat_interval_seconds = float(heartbeat_interval_seconds)
        self._local_generator = local_generator
        self._online_generator = online_generator
        self._artifact_storer = artifact_storer
        self._cache_reader = cache_reader
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name=self.worker_id, daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                outcome = self.run_once()
                if outcome.get("status") in ("IDLE", "GATEWAY_DISABLED"):
                    self._stop_event.wait(self.poll_interval_seconds)
            except Exception:
                self._stop_event.wait(self.poll_interval_seconds)

    def run_once(self) -> dict[str, Any]:
        listed = self.db.list_eligible_requests(limit=1)
        if not listed.get("gateway_enabled"):
            return {"status": "GATEWAY_DISABLED"}

        items = listed.get("requests") or []
        if not items:
            return {"status": "IDLE"}

        return self.process_request_item(items[0])

    def _safe_mark_local_reconciling(self, request_id: str, error_code: str) -> None:
        try:
            self.db.mark_inference_reconciling(request_id, self.worker_id, error_code)
        except Exception:
            pass

    def _safe_mark_online_reconciling(self, request_id: str, error_code: str) -> None:
        try:
            self.db.mark_online_inference_reconciling(request_id, self.worker_id, error_code)
        except Exception:
            pass

    def _safe_record_circuit(
        self,
        request_id: str,
        success: bool,
        *,
        error_code: str | None = None,
        security_failure: bool = False,
    ) -> None:
        try:
            self.db.record_circuit_outcome(
                request_id,
                self.worker_id,
                success,
                error_code=error_code,
                security_failure=security_failure,
            )
        except Exception:
            pass

    def process_request_item(self, item: Mapping[str, Any]) -> dict[str, Any]:
        request_id = str(item.get("request_id", ""))
        try:
            llm_req = LLMRequest.model_validate(item["request_payload"])
            rendered = render_from_eligible_request(item)
            estimated_input = estimate_local_input_tokens(rendered.local_prompt)
        except (ValidationError, PromptRegistryError, ValueError, KeyError) as exc:
            code = exc.code if isinstance(exc, PromptRegistryError) else "INVALID_REQUEST_SPEC"
            return {
                "status": "REJECTED_PRE_ROUTE",
                "request_id": request_id,
                "reason": code,
                "inference_called": False,
            }

        if estimated_input > llm_req.input_budget:
            return {
                "status": "REJECTED_PRE_ROUTE",
                "request_id": str(llm_req.request_id),
                "reason": "INPUT_TOKEN_BUDGET_EXCEEDED",
                "inference_called": False,
            }

        route_res = self.db.select_and_reserve_route(
            llm_req.request_id,
            self.worker_id,
            estimated_input,
            rendered.input_hash,
        )
        route_status = route_res.get("status")
        if route_status != "INFERENCE_RESERVED":
            return {
                "status": route_status or "ROUTE_DEFERRED",
                "request_id": str(llm_req.request_id),
                "reason": route_res.get("reason"),
                "next_eligible_at": route_res.get("next_eligible_at"),
                "inference_called": False,
            }

        plan = self.db.get_reserved_execution_plan(llm_req.request_id, self.worker_id)
        provider_type = plan.get("provider_type")

        if provider_type == "LOCAL" and plan.get("provider_id") == "OLLAMA":
            return self._execute_local(llm_req, rendered, plan)

        if provider_type == "ONLINE":
            return self._execute_online(llm_req, rendered, route_res, plan)

        self._safe_mark_local_reconciling(str(llm_req.request_id), "INFERENCE_MODEL_CHANGED")
        return {
            "status": "INFERENCE_RECONCILING",
            "request_id": str(llm_req.request_id),
            "reason": "UNSUPPORTED_RESERVED_PROVIDER",
            "inference_called": False,
        }

    def _prepare_and_check_local_cache(
        self,
        llm_req: LLMRequest,
        rendered: RenderedPrompt,
        plan: Mapping[str, Any],
    ) -> dict[str, Any]:
        req_id = str(llm_req.request_id)
        if not rendered.cache_eligible:
            return {"action": "INFER"}

        policy_res = self.db.prepare_local_cache(req_id, self.worker_id, None, None)
        p_status = policy_res.get("status")
        if p_status == "CACHE_DISABLED":
            return {"action": "INFER"}
        if p_status != "CACHE_POLICY_READY":
            return {"action": "RECONCILE", "reason": "INFERENCE_COMPLETION_UNCERTAIN"}

        provider_policy_version = int(policy_res["provider_policy_version"])
        cache_key = build_local_cache_key(
            request=llm_req,
            prompt=rendered.local_prompt,
            response_schema=rendered.response_schema,
            model_id=UUID(str(plan["model_id"])),
            model_version=str(plan["model_version"]),
            policy_version=int(plan["policy_version"]),
            provider_policy_version=provider_policy_version,
        )

        lookup = self.db.prepare_local_cache(req_id, self.worker_id, cache_key, provider_policy_version)
        l_status = lookup.get("status")

        if l_status == "CACHE_BUSY":
            return {"action": "CACHE_BUSY"}
        if l_status == "CACHE_DISABLED":
            return {"action": "INFER"}
        if l_status == "CACHE_MISS":
            return {"action": "INFER"}
        if l_status != "CACHE_HIT_CANDIDATE":
            return {"action": "RECONCILE", "reason": "INFERENCE_COMPLETION_UNCERTAIN"}

        artifact_meta = lookup.get("artifact") or {}
        started = time.perf_counter()
        try:
            verified = self._cache_reader(
                artifact_meta,
                str(llm_req.project_id),
                rendered.response_model,
            )
        except Exception:
            artifact_id = artifact_meta.get("artifact_id")
            if not artifact_id:
                return {"action": "RECONCILE", "reason": "INFERENCE_RESULT_INVALID"}
            self.db.invalidate_local_cache(req_id, self.worker_id, str(artifact_id))
            retry_lookup = self.db.prepare_local_cache(req_id, self.worker_id, cache_key, provider_policy_version)
            if retry_lookup.get("status") == "CACHE_MISS":
                return {"action": "INFER"}
            return {"action": "CACHE_BUSY"}

        duration_ms = round((time.perf_counter() - started) * 1000)
        comp = self.db.complete_cached_local_inference(
            req_id,
            self.worker_id,
            rendered.input_hash,
            verified["artifact_id"],
            verified["verified_hash"],
            duration_ms,
        )
        return {
            "action": "HIT_COMPLETED",
            "completion": comp,
            "output": verified["output"],
        }

    def _execute_local(
        self,
        llm_req: LLMRequest,
        rendered: RenderedPrompt,
        plan: Mapping[str, Any],
    ) -> dict[str, Any]:
        req_id = str(llm_req.request_id)
        try:
            cache_outcome = self._prepare_and_check_local_cache(llm_req, rendered, plan)
        except Exception:
            self._safe_mark_local_reconciling(req_id, "INFERENCE_COMPLETION_UNCERTAIN")
            return {
                "status": "INFERENCE_RECONCILING",
                "request_id": req_id,
                "reason": "CACHE_ERROR",
                "inference_called": False,
            }

        action = cache_outcome["action"]
        if action == "HIT_COMPLETED":
            comp = cache_outcome["completion"]
            return {
                "status": "CACHE_HIT_COMPLETED",
                "request_id": req_id,
                "provider_id": "OLLAMA",
                "artifact_id": comp.get("artifact_id"),
                "cache_hit": True,
                "input_tokens": 0,
                "output_tokens": 0,
                "inference_called": False,
                "output": cache_outcome["output"],
            }
        if action == "CACHE_BUSY":
            self._safe_mark_local_reconciling(req_id, "INFERENCE_COMPLETION_UNCERTAIN")
            return {
                "status": "CACHE_BUSY",
                "request_id": req_id,
                "reason": "CACHE_BUSY",
                "inference_called": False,
            }
        if action == "RECONCILE":
            reason = cache_outcome["reason"]
            self._safe_mark_local_reconciling(req_id, reason)
            return {
                "status": "INFERENCE_RECONCILING",
                "request_id": req_id,
                "reason": reason,
                "inference_called": False,
            }

        try:
            self.db.begin_local_inference(req_id, self.worker_id, rendered.input_hash)
        except GatewayDBError as exc:
            self._safe_mark_local_reconciling(req_id, "INFERENCE_MODEL_CHANGED" if "MODEL" in exc.code else "INFERENCE_COMPLETION_UNCERTAIN")
            return {
                "status": "INFERENCE_RECONCILING",
                "request_id": req_id,
                "reason": exc.code,
                "inference_called": False,
            }

        hb = _LeaseHeartbeat(self.db, req_id, self.worker_id, self.heartbeat_interval_seconds)
        hb.start()
        try:
            result = self._local_generator(
                prompt=rendered.local_prompt,
                response_model=rendered.response_model,
                expected_digest=str(plan["model_version"]),
                input_budget=llm_req.input_budget,
                output_budget=llm_req.output_budget,
            )
        except Exception as exc:
            hb.stop()
            err_code = _classify_local_error(exc)
            self._safe_mark_local_reconciling(req_id, err_code)
            self._safe_record_circuit(req_id, False, error_code=err_code)
            return {
                "status": "INFERENCE_RECONCILING",
                "request_id": req_id,
                "provider_id": "OLLAMA",
                "reason": err_code,
                "inference_called": True,
            }
        finally:
            hb.stop()

        if hb.failed.is_set():
            self._safe_mark_local_reconciling(req_id, "INFERENCE_HEARTBEAT_FAILED")
            self._safe_record_circuit(req_id, False, error_code="INFERENCE_HEARTBEAT_FAILED")
            return {
                "status": "INFERENCE_RECONCILING",
                "request_id": req_id,
                "provider_id": "OLLAMA",
                "reason": "INFERENCE_HEARTBEAT_FAILED",
                "inference_called": True,
            }

        try:
            if result.get("provider") != "OLLAMA" or result.get("model_version") != str(plan["model_version"]):
                raise ValueError("LOCAL_MODEL_VERSION_CHANGED")
            validated = rendered.response_model.model_validate(result["output"]).model_dump(mode="json")
            usage = result["usage"]
            duration_ms = int(result["duration_ms"])
        except Exception as exc:
            err_code = "INFERENCE_MODEL_CHANGED" if str(exc) == "LOCAL_MODEL_VERSION_CHANGED" else "INFERENCE_RESULT_INVALID"
            self._safe_mark_local_reconciling(req_id, err_code)
            self._safe_record_circuit(req_id, False, error_code=err_code)
            return {
                "status": "INFERENCE_RECONCILING",
                "request_id": req_id,
                "provider_id": "OLLAMA",
                "reason": err_code,
                "inference_called": True,
            }

        try:
            metadata = self._artifact_storer(
                str(llm_req.project_id),
                req_id,
                _canonical_json_bytes(validated),
            )
            comp = self.db.complete_local_inference(
                req_id,
                self.worker_id,
                rendered.input_hash,
                str(plan["model_version"]),
                metadata,
                int(usage["input_tokens"]),
                int(usage["output_tokens"]),
                duration_ms,
            )
        except Exception:
            self._safe_mark_local_reconciling(req_id, "INFERENCE_COMPLETION_UNCERTAIN")
            return {
                "status": "INFERENCE_RECONCILING",
                "request_id": req_id,
                "provider_id": "OLLAMA",
                "reason": "INFERENCE_COMPLETION_UNCERTAIN",
                "inference_called": True,
            }

        self._safe_record_circuit(req_id, True)
        return {
            "status": "INFERENCE_COMPLETED",
            "request_id": req_id,
            "provider_id": "OLLAMA",
            "artifact_id": comp.get("artifact_id"),
            "cache_hit": False,
            "cache_stored": comp.get("cache_stored"),
            "input_tokens": int(usage["input_tokens"]),
            "output_tokens": int(usage["output_tokens"]),
            "duration_ms": duration_ms,
            "inference_called": True,
            "output": validated,
        }

    def _execute_online(
        self,
        llm_req: LLMRequest,
        rendered: RenderedPrompt,
        route_res: Mapping[str, Any],
        plan: Mapping[str, Any],
    ) -> dict[str, Any]:
        req_id = str(llm_req.request_id)
        provider_id = str(plan.get("provider_id", ""))

        if (
            route_res.get("external_processing_allowed") is not True
            or not plan.get("base_url")
            or not plan.get("credential_ref")
        ):
            try:
                self.db.release_online_reservation_pre_send(
                    req_id, self.worker_id, rendered.input_hash, "PRE_SEND_VALIDATION_FAILED"
                )
            except Exception:
                self._safe_mark_online_reconciling(req_id, "INFERENCE_COMPLETION_UNCERTAIN")
            return {
                "status": "RELEASED_PRE_SEND",
                "request_id": req_id,
                "provider_id": provider_id,
                "reason": "PRE_SEND_VALIDATION_FAILED",
                "inference_called": False,
            }

        config = OnlineProviderConfig(
            provider_id=provider_id,
            base_url=str(plan["base_url"]),
            model_name=str(plan["model_name"]),
            model_version=str(plan["model_version"]),
            credential_ref=str(plan["credential_ref"]),
            privacy_policy=plan.get("privacy_policy") or {},
            free_policy=plan.get("free_policy") or {},
            external_processing_authorized=True,
            context_limit=int(plan["context_limit"]),
            output_limit=int(plan["output_limit"]),
        )

        try:
            self.db.begin_online_inference(req_id, self.worker_id, rendered.input_hash)
        except GatewayDBError as exc:
            if exc.code in _PRE_SEND_ABORT_CODES:
                try:
                    self.db.release_online_reservation_pre_send(
                        req_id, self.worker_id, rendered.input_hash, "PRE_SEND_POLICY_CHANGED"
                    )
                except Exception:
                    self._safe_mark_online_reconciling(req_id, "INFERENCE_COMPLETION_UNCERTAIN")
                return {
                    "status": "RELEASED_PRE_SEND",
                    "request_id": req_id,
                    "provider_id": provider_id,
                    "reason": exc.code,
                    "inference_called": False,
                }
            self._safe_mark_online_reconciling(req_id, "INFERENCE_COMPLETION_UNCERTAIN")
            return {
                "status": "INFERENCE_RECONCILING",
                "request_id": req_id,
                "provider_id": provider_id,
                "reason": exc.code,
                "inference_called": False,
            }

        hb = _LeaseHeartbeat(self.db, req_id, self.worker_id, self.heartbeat_interval_seconds)
        hb.start()
        try:
            result = self._online_generator(
                config=config,
                system_prompt=rendered.system_prompt,
                user_prompt=rendered.user_prompt,
                response_model=rendered.response_model,
                schema_name=rendered.schema_name,
                input_budget=llm_req.input_budget,
                output_budget=llm_req.output_budget,
            )
        except ProviderCallError as exc:
            hb.stop()
            if exc.code == "PROVIDER_RATE_LIMITED_429":
                window_id = _pick_rate_limit_window_id(list(plan.get("reservations") or []))
                if window_id is not None:
                    try:
                        self.db.record_provider_rate_limit_429(
                            req_id,
                            self.worker_id,
                            window_id,
                            retry_after_seconds=exc.retry_after_seconds,
                            quota_confirmed_unconsumed=False,
                        )
                    except Exception:
                        self._safe_mark_online_reconciling(req_id, "PROVIDER_RATE_LIMITED_429")
                else:
                    self._safe_mark_online_reconciling(req_id, "PROVIDER_RATE_LIMITED_429")
                return {
                    "status": "RATE_LIMITED_RECONCILING",
                    "request_id": req_id,
                    "provider_id": provider_id,
                    "reason": "PROVIDER_RATE_LIMITED_429",
                    "retry_after_seconds": exc.retry_after_seconds,
                    "inference_called": True,
                }

            is_security = exc.code in _SECURITY_ONLINE_ERRORS
            mapped_code = (
                exc.code
                if exc.code in _ONLINE_RECONCILING_CODES
                else "INFERENCE_COMPLETION_UNCERTAIN"
            )
            self._safe_mark_online_reconciling(req_id, mapped_code)
            self._safe_record_circuit(
                req_id,
                False,
                error_code=exc.code,
                security_failure=is_security,
            )
            return {
                "status": "INFERENCE_RECONCILING",
                "request_id": req_id,
                "provider_id": provider_id,
                "reason": exc.code,
                "inference_called": True,
            }
        except Exception:
            hb.stop()
            self._safe_mark_online_reconciling(req_id, "INFERENCE_TRANSPORT_ERROR")
            self._safe_record_circuit(req_id, False, error_code="INFERENCE_TRANSPORT_ERROR")
            return {
                "status": "INFERENCE_RECONCILING",
                "request_id": req_id,
                "provider_id": provider_id,
                "reason": "INFERENCE_TRANSPORT_ERROR",
                "inference_called": True,
            }
        finally:
            hb.stop()

        if hb.failed.is_set():
            self._safe_mark_online_reconciling(req_id, "INFERENCE_HEARTBEAT_FAILED")
            self._safe_record_circuit(req_id, False, error_code="INFERENCE_HEARTBEAT_FAILED")
            return {
                "status": "INFERENCE_RECONCILING",
                "request_id": req_id,
                "provider_id": provider_id,
                "reason": "INFERENCE_HEARTBEAT_FAILED",
                "inference_called": True,
            }

        try:
            validated = rendered.response_model.model_validate(result["output"]).model_dump(mode="json")
            usage = result["usage"]
            duration_ms = int(result["duration_ms"])
            metadata = self._artifact_storer(
                str(llm_req.project_id),
                req_id,
                _canonical_json_bytes(validated),
            )
            comp = self.db.complete_online_inference(
                req_id,
                self.worker_id,
                rendered.input_hash,
                str(plan["model_version"]),
                metadata,
                int(usage["input_tokens"]),
                int(usage["output_tokens"]),
                duration_ms,
            )
        except Exception:
            self._safe_mark_online_reconciling(req_id, "INFERENCE_COMPLETION_UNCERTAIN")
            return {
                "status": "INFERENCE_RECONCILING",
                "request_id": req_id,
                "provider_id": provider_id,
                "reason": "INFERENCE_COMPLETION_UNCERTAIN",
                "inference_called": True,
            }

        self._safe_record_circuit(req_id, True)
        return {
            "status": "INFERENCE_COMPLETED",
            "request_id": req_id,
            "provider_id": provider_id,
            "artifact_id": comp.get("artifact_id"),
            "cache_hit": False,
            "input_tokens": int(usage["input_tokens"]),
            "output_tokens": int(usage["output_tokens"]),
            "over_estimate": comp.get("over_estimate"),
            "duration_ms": duration_ms,
            "inference_called": True,
            "output": validated,
        }