import json
import os
from pathlib import Path
from typing import Callable, Mapping

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from backend.llm_gateway.auth import (
    GatewayAuthError,
    authenticate_agent_request,
    verify_caller_matches_role,
)
from backend.tool_executor.db import (
    ToolDBConfig,
    ToolExecutorDBClient,
    ToolExecutorDBError,
    ToolExecutorDBProtocol,
)
from backend.tool_executor.service import (
    AuditedToolService,
    ToolOperationRequest,
    ToolServiceInputError,
)


_MAX_BODY_BYTES = 524_288


def _env_flag(environ: Mapping[str, str], name: str) -> bool:
    return environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _error_response(status_code: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": code})


def _map_db_error_status(exc: ToolExecutorDBError) -> int:
    code = exc.code
    if code == "TOOL_OPERATION_CONFLICT":
        return 409
    if code in ("EXECUTION_LEASE_NOT_FOUND", "TOOL_OPERATION_NOT_FOUND"):
        return 404
    if code in (
        "TOOL_NOT_AUTHORIZED",
        "TOOL_NOT_ENABLED",
        "ROLE_NOT_ENABLED",
        "TOOL_APPROVAL_REQUIRED",
        "AGENT_EXECUTION_NOT_AUTHORIZED",
        "LEASE_SCOPE_MISMATCH",
        "EXECUTION_LEASE_NOT_ACTIVE",
        "TASK_NOT_IN_PROGRESS",
        "TOOL_DB_INSUFFICIENT_PRIVILEGE",
    ):
        return 403
    if code.startswith("INVALID_"):
        return 400
    if code in ("TOOL_DB_UNAVAILABLE", "TOOL_DB_CONFIG_MISSING", "TOOL_DB_CONFIG_INVALID"):
        return 503
    return 500


def create_app(
    *,
    db: ToolExecutorDBProtocol,
    api_enabled: bool = False,
    storage_root: Path | None = None,
    min_free_disk_percent: float | None = None,
    secret_loader: Callable[[str], str | None] | None = None,
    environ: Mapping[str, str] | None = None,
) -> FastAPI:
    service = AuditedToolService(
        db,
        storage_root=storage_root,
        min_free_disk_percent=min_free_disk_percent,
        environ=environ,
    )

    app = FastAPI(
        title="Agency Tool Executor",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.get("/health")
    def health():
        try:
            policies = service.list_policies(None)
            tool_codes = {p.get("tool_code") for p in policies if isinstance(p, dict)}
        except ToolExecutorDBError as exc:
            return _error_response(503, exc.code)
        return {
            "service": "agency-tool-executor",
            "status": "alive",
            "api_enabled": api_enabled,
            "enabled_tool_count": len(tool_codes),
            "role_grant_count": len(policies),
        }

    if api_enabled:

        @app.get("/internal/v1/tools/policies")
        def get_role_policies(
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
                policies = service.list_policies(caller.role_id)
            except ToolExecutorDBError as exc:
                return _error_response(_map_db_error_status(exc), exc.code)

            return {"role_code": caller.role_id, "policies": policies}

        @app.post("/internal/v1/tools/execute")
        async def execute_tool(
            request: Request,
            authorization: str | None = Header(default=None),
            x_agency_role: str | None = Header(default=None),
            x_agency_execution_id: str | None = Header(default=None),
        ):
            # Authenticate BEFORE reading or validating the request body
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
            if len(raw_body) > _MAX_BODY_BYTES:
                return _error_response(413, "REQUEST_BODY_TOO_LARGE")

            try:
                payload = json.loads(raw_body.decode("utf-8"))
                tool_req = ToolOperationRequest.model_validate(payload)
            except (UnicodeDecodeError, json.JSONDecodeError, ValidationError):
                return _error_response(422, "INVALID_REQUEST_PAYLOAD")

            try:
                verify_caller_matches_role(caller, tool_req.role_code)
            except GatewayAuthError as exc:
                return _error_response(exc.status_code, exc.code)

            try:
                resp = service.execute_operation(
                    tool_req,
                    agent_execution_id=caller.agent_execution_id,
                )
            except ToolServiceInputError as exc:
                status = 403 if exc.code == "TOOL_NOT_REGISTERED" else 422
                return _error_response(status, exc.code)
            except ToolExecutorDBError as exc:
                return _error_response(_map_db_error_status(exc), exc.code)
            except Exception:
                return _error_response(500, "TOOL_EXECUTOR_INTERNAL_ERROR")

            return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    return app


def create_runtime_app(environ: Mapping[str, str] | None = None) -> FastAPI:
    env = os.environ if environ is None else environ
    api_enabled = _env_flag(env, "AGENCY_TOOL_API_ENABLED")
    db_client = ToolExecutorDBClient(ToolDBConfig.from_env(env))
    return create_app(
        db=db_client,
        api_enabled=api_enabled,
        secret_loader=env.get,
        environ=env,
    )