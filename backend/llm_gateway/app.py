from contextlib import asynccontextmanager
import json
import os
from typing import Any, Callable, Mapping
from uuid import UUID

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from backend.llm_gateway.auth import (
    GatewayAuthError,
    authenticate_agent_request,
    verify_caller_matches_role,
)
from backend.llm_gateway.cache_storage import read_verified_result
from backend.llm_gateway.contracts import LLMRequest
from backend.llm_gateway.db import GatewayDB, GatewayDBError
from backend.llm_gateway.prompt_registry import PROMPT_REGISTRY
from backend.llm_gateway.worker import GatewayWorker


_MAX_REQUEST_BYTES = 65536
_TRUTHY = frozenset({"1", "true", "yes"})


def _env_flag(environ: Mapping[str, str], name: str) -> bool:
    return environ.get(name, "").strip().lower() in _TRUTHY


def _map_db_error_status(exc: GatewayDBError) -> int:
    code = exc.code
    if code in ("DATABASE_UNAVAILABLE", "DB_CREDENTIAL_MISSING"):
        return 503
    if "DISABLED" in code:
        return 503
    if "NOT_FOUND" in code:
        return 404
    if "CONFLICT" in code:
        return 409
    if any(
        marker in code
        for marker in ("UNAUTH", "NOT_AUTH", "FORBIDDEN", "DENIED", "MISMATCH", "PRINCIPAL")
    ):
        return 403
    return 400


def _error_response(status_code: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": code})


def _resolve_verified_result(
    status_payload: Mapping[str, Any],
    cache_reader: Callable[..., dict[str, Any]],
) -> dict[str, Any] | None:
    artifact = status_payload.get("artifact")
    if status_payload.get("status") != "COMPLETED" or not isinstance(artifact, Mapping):
        return None

    spec = PROMPT_REGISTRY.get(
        (status_payload.get("prompt_version"), status_payload.get("output_schema_id"))
    )
    if spec is None:
        return None

    verified = cache_reader(
        dict(artifact),
        str(status_payload["project_id"]),
        spec.response_model,
    )
    return verified["output"]


def create_app(
    *,
    db: GatewayDB | None = None,
    worker: GatewayWorker | None = None,
    inference_enabled: bool = False,
    worker_enabled: bool = False,
    secret_loader: Callable[[str], str | None] | None = None,
    cache_reader: Callable[..., dict[str, Any]] = read_verified_result,
) -> FastAPI:
    if inference_enabled and db is None:
        raise ValueError("GATEWAY_DB_REQUIRED")
    if worker_enabled and worker is None:
        raise ValueError("GATEWAY_WORKER_REQUIRED")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if worker_enabled and worker is not None:
            worker.start()
        try:
            yield
        finally:
            if worker_enabled and worker is not None:
                worker.stop(timeout=10.0)

    service = FastAPI(
        title="Agency of Agents LLM Gateway",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @service.get("/health")
    def health():
        if not inference_enabled or db is None:
            return {
                "service": "agency-llm-gateway",
                "status": "alive",
                "inference_enabled": False,
            }

        try:
            db_status = db.get_gateway_status()
        except GatewayDBError as exc:
            return JSONResponse(
                status_code=503,
                content={
                    "service": "agency-llm-gateway",
                    "status": "degraded",
                    "inference_enabled": False,
                    "detail": exc.code,
                },
            )

        gw_enabled = bool(db_status.get("gateway_enabled", False))
        return {
            "service": "agency-llm-gateway",
            "status": "alive",
            "inference_enabled": gw_enabled,
            "online_enabled": bool(db_status.get("online_enabled", False)),
            "dispatch_enabled": bool(db_status.get("dispatch_enabled", False)),
            "policy_version": db_status.get("policy_version", 1),
            "worker_enabled": bool(worker_enabled),
            "slots": db_status.get("slots", {}),
        }

    if inference_enabled and db is not None:
        @service.post("/internal/v1/llm/requests")
        async def submit_request(
            request: Request,
            authorization: str | None = Header(default=None),
            x_agency_role: str | None = Header(default=None),
            x_agency_execution_id: str | None = Header(default=None),
        ):
            try:
                caller = authenticate_agent_request(
                    authorization,
                    x_agency_role,
                    x_agency_execution_id,
                    secret_loader=secret_loader,
                )
            except GatewayAuthError as exc:
                return _error_response(exc.status_code, exc.code)

            raw_body = await request.body()
            if len(raw_body) > _MAX_REQUEST_BYTES:
                return _error_response(413, "REQUEST_BODY_TOO_LARGE")

            try:
                parsed = json.loads(raw_body)
            except (UnicodeDecodeError, json.JSONDecodeError):
                return _error_response(400, "INVALID_JSON_BODY")

            if not isinstance(parsed, dict):
                return _error_response(422, "INVALID_REQUEST_PAYLOAD")

            try:
                llm_req = LLMRequest.model_validate(parsed)
            except ValidationError:
                return _error_response(422, "INVALID_REQUEST_PAYLOAD")

            try:
                verify_caller_matches_role(caller, llm_req.role_id)
            except GatewayAuthError as exc:
                return _error_response(exc.status_code, exc.code)

            try:
                outcome = db.create_inference_request(
                    llm_req.model_dump(mode="json"),
                    caller.role_id,
                    caller.agent_execution_id,
                )
            except GatewayDBError as exc:
                return _error_response(_map_db_error_status(exc), exc.code)

            status_value = outcome.get("status")
            if status_value == "REQUEST_CREATED":
                return JSONResponse(status_code=202, content=outcome)
            if status_value == "REQUEST_ALREADY_EXISTS":
                return JSONResponse(status_code=200, content=outcome)
            if status_value == "CONFLICTING_LLM_REQUEST":
                return _error_response(409, "CONFLICTING_LLM_REQUEST")

            return JSONResponse(status_code=202, content=outcome)

        @service.get("/internal/v1/llm/requests/{request_id}")
        def get_request_status(
            request_id: str,
            authorization: str | None = Header(default=None),
            x_agency_role: str | None = Header(default=None),
            x_agency_execution_id: str | None = Header(default=None),
        ):
            try:
                caller = authenticate_agent_request(
                    authorization,
                    x_agency_role,
                    x_agency_execution_id,
                    secret_loader=secret_loader,
                )
            except GatewayAuthError as exc:
                return _error_response(exc.status_code, exc.code)

            try:
                parsed_id = UUID(request_id)
            except ValueError:
                return _error_response(400, "INVALID_REQUEST_ID")

            try:
                outcome = db.get_inference_request_status(
                    parsed_id,
                    caller.role_id,
                    caller.agent_execution_id,
                )
            except GatewayDBError as exc:
                return _error_response(_map_db_error_status(exc), exc.code)

            response_body = dict(outcome)
            if response_body.get("status") == "COMPLETED" and response_body.get("artifact") is not None:
                try:
                    verified_output = _resolve_verified_result(response_body, cache_reader)
                except Exception:
                    return _error_response(503, "ARTIFACT_VERIFICATION_FAILED")
                if verified_output is not None:
                    response_body["result"] = verified_output

            return JSONResponse(status_code=200, content=response_body)

    return service


def create_runtime_app(environ: Mapping[str, str] | None = None) -> FastAPI:
    env = os.environ if environ is None else environ
    api_enabled = _env_flag(env, "AGENCY_GATEWAY_API_ENABLED")
    worker_enabled = api_enabled and _env_flag(env, "AGENCY_GATEWAY_WORKER_ENABLED")
    if not api_enabled:
        return create_app(inference_enabled=False, worker_enabled=False)

    db = GatewayDB()
    worker_id = env.get("AGENCY_GATEWAY_WORKER_ID", "GW-WORKER-1").strip() or "GW-WORKER-1"
    worker = GatewayWorker(db, worker_id=worker_id) if worker_enabled else None
    return create_app(
        db=db,
        worker=worker,
        inference_enabled=True,
        worker_enabled=worker_enabled,
    )


# Default module-level app stays strictly disabled until explicitly launched via create_runtime_app.
app = create_app(inference_enabled=False, worker_enabled=False)