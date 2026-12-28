import csv
import io
import json
import os
from typing import Any
from pathlib import Path
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.control_plane.contracts import (
    ApprovalConsumeBody,
    ApprovalDecisionBody,
    ApprovalRequestBody,
    ApprovalRevokeBody,
    CancelTaskBody,
    CloseFailureBody,
    CreateMilestoneBody,
    CreateProjectBody,
    CreateProjectRequestBody,
    CreateRequirementBody,
    CreateTaskBody,
    DispatchToggleRequest,
    FinalizeCancelBody,
    LoginRequestBody,
    RecoverExecutionBody,
    RetryTaskBody,
    UpdateMilestoneBody,
    UpdateProjectBody,
)
from backend.control_plane.db import ControlPlaneDB, ControlPlaneDBConfig, ControlPlaneDBError


_NOT_FOUND_CODES = {
    "PROJECT_NOT_FOUND",
    "REQUEST_NOT_FOUND",
    "MILESTONE_NOT_FOUND",
    "PARENT_TASK_NOT_FOUND",
    "TASK_NOT_FOUND",
    "APPROVAL_NOT_FOUND",
    "EXECUTION_LEASE_NOT_FOUND",
    "FAILURE_RECORD_NOT_FOUND",
    "TOOL_OPERATION_NOT_FOUND",
    "USER_NOT_FOUND",
}

_AUTH_CODES = {
    "INVALID_SESSION",
    "SESSION_EXPIRED",
    "OPERATOR_DISABLED",
    "INVALID_CREDENTIALS",
}

_CONFLICT_CODES = {
    "PROJECT_PATH_ALREADY_EXISTS",
    "SEPARATION_OF_DUTIES_VIOLATION",
    "APPROVAL_ALREADY_PENDING",
    "APPROVAL_NOT_PENDING",
    "APPROVAL_NOT_CONSUMABLE",
    "APPROVAL_NOT_REVOCABLE",
    "APPROVAL_EXPIRED",
    "APPROVAL_TARGET_MISMATCH",
    "CANNOT_CANCEL_COMPLETED_TASK",
    "TASK_NOT_CANCELLED",
    "TASK_NOT_ELIGIBLE_FOR_APPROVAL",
    "TASK_NOT_ELIGIBLE_FOR_RETRY",
    "EXECUTION_NOT_SAFELY_RELEASED",
    "VERIFIED_RELEASE_REQUIRED",
    "RETRY_LIMIT_REACHED",
    "RETRY_EXCEEDS_TASK_DEADLINE",
    "FAILURE_NOT_CLOSABLE",
    "EXECUTION_NOT_READY_FOR_VERIFICATION",
    "EXECUTION_NOT_READY_FOR_RELEASE",
}


def _map_db_error(exc: ControlPlaneDBError) -> HTTPException:
    code = exc.code
    if code == "ACCOUNT_LOCKED":
        return HTTPException(status_code=423, detail={"error_code": code})
    if code in _AUTH_CODES:
        return HTTPException(status_code=401, detail={"error_code": code})
    if code in ("CONTROL_DB_INSUFFICIENT_PRIVILEGE", "ADMIN_REQUIRED"):
        return HTTPException(status_code=403, detail={"error_code": code})
    if code in _NOT_FOUND_CODES:
        return HTTPException(status_code=404, detail={"error_code": code})
    if code in _CONFLICT_CODES:
        return HTTPException(status_code=409, detail={"error_code": code})
    if code == "CONTROL_DB_UNAVAILABLE":
        return HTTPException(status_code=503, detail={"error_code": code})
    if code.startswith("INVALID_") or code.endswith("_REQUIRED"):
        return HTTPException(status_code=400, detail={"error_code": code})
    return HTTPException(status_code=500, detail={"error_code": code})


def _extract_bearer(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail={"error_code": "MISSING_BEARER_TOKEN"})
    raw_token = authorization[len("Bearer "):].strip()
    if not raw_token:
        raise HTTPException(status_code=401, detail={"error_code": "MISSING_BEARER_TOKEN"})
    return raw_token


def create_app(db: ControlPlaneDB) -> FastAPI:
    app = FastAPI(title="Agency Control Plane & Project Management API", version="1.1.0")

    raw_origins = os.environ.get(
        "AGENCY_CORS_ORIGINS",
        "http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:4173,http://localhost:4173",
    )
    origins = [o.strip() for o in raw_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        expose_headers=["Content-Disposition"],
    )

    def require_operator(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        raw_token = _extract_bearer(authorization)
        try:
            return db.authenticate_token(raw_token)
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    def require_admin(operator: dict[str, Any] = Depends(require_operator)) -> dict[str, Any]:
        if not operator.get("is_admin"):
            raise HTTPException(status_code=403, detail={"error_code": "ADMIN_REQUIRED"})
        return operator

    @app.get("/health")
    def health() -> dict[str, Any]:
        try:
            return db.get_health_summary()
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    # ---- Auth ----
    @app.post("/v1/auth/login")
    def login(body: LoginRequestBody) -> dict[str, Any]:
        try:
            return db.login_with_password(body.username, body.password, body.ttl_hours)
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/auth/logout")
    def logout(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        raw_token = _extract_bearer(authorization)
        try:
            return db.logout_token(raw_token)
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.get("/v1/auth/me")
    def me(op: dict[str, Any] = Depends(require_operator)) -> dict[str, Any]:
        return {
            "session_id": op["session_id"],
            "expires_at": op["expires_at"],
            "user": {
                "user_id": op["user_id"],
                "username": op["username"],
                "is_admin": op["is_admin"],
            },
        }

    # ---- Status, Dispatch & Roles ----
    @app.get("/v1/status")
    def status(_op: dict[str, Any] = Depends(require_operator)) -> dict[str, Any]:
        try:
            return db.get_status()
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/dispatch")
    def set_dispatch(body: DispatchToggleRequest, op: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        try:
            return db.set_dispatch_enabled(body.enabled, body.reason, UUID(op["user_id"]))
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.get("/v1/roles")
    def list_roles(_op: dict[str, Any] = Depends(require_operator)) -> dict[str, Any]:
        try:
            roles = db.list_roles()
            return {"count": len(roles), "roles": roles}
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    # ---- Project Management ----
    @app.get("/v1/projects")
    def list_projects(
        status_filter: str | None = Query(default=None, alias="status"),
        search: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=200),
        _op: dict[str, Any] = Depends(require_operator),
    ) -> dict[str, Any]:
        try:
            rows = db.list_projects(status=status_filter, search=search, limit=limit)
            return {"count": len(rows), "projects": rows}
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/projects", status_code=201)
    def create_project(body: CreateProjectBody, op: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        try:
            return db.create_project(
                name=body.name,
                description=body.description,
                workspace_path=body.workspace_path,
                repository_path=body.repository_path,
                actor_id=UUID(op["user_id"]),
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.get("/v1/projects/{project_id}")
    def get_project(project_id: UUID, _op: dict[str, Any] = Depends(require_operator)) -> dict[str, Any]:
        try:
            return db.get_project_detail(project_id)
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.patch("/v1/projects/{project_id}")
    def update_project(
        project_id: UUID,
        body: UpdateProjectBody,
        op: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            return db.update_project(
                project_id=project_id,
                name=body.name,
                description=body.description,
                status=body.status,
                workspace_path=body.workspace_path,
                repository_path=body.repository_path,
                actor_id=UUID(op["user_id"]),
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/projects/{project_id}/requests", status_code=201)
    def create_project_request(
        project_id: UUID,
        body: CreateProjectRequestBody,
        op: dict[str, Any] = Depends(require_operator),
    ) -> dict[str, Any]:
        try:
            return db.create_project_request(
                project_id=project_id,
                request_type=body.request_type,
                request_content=body.request_content,
                source_channel=body.source_channel,
                idempotency_key=body.idempotency_key,
                actor_id=UUID(op["user_id"]),
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/projects/{project_id}/requirements", status_code=201)
    def create_requirement(
        project_id: UUID,
        body: CreateRequirementBody,
        op: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            return db.create_requirement(
                project_id=project_id,
                requirement_code=body.requirement_code,
                title=body.title,
                description=body.description,
                acceptance_criteria=body.acceptance_criteria,
                request_id=body.request_id,
                actor_id=UUID(op["user_id"]),
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/projects/{project_id}/milestones", status_code=201)
    def create_milestone(
        project_id: UUID,
        body: CreateMilestoneBody,
        op: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            return db.create_milestone(
                project_id=project_id,
                title=body.title,
                description=body.description,
                target_date=body.target_date,
                actor_id=UUID(op["user_id"]),
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.patch("/v1/milestones/{milestone_id}")
    def update_milestone(
        milestone_id: UUID,
        body: UpdateMilestoneBody,
        op: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            return db.update_milestone_status(
                milestone_id=milestone_id,
                status=body.status,
                actor_id=UUID(op["user_id"]),
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/projects/{project_id}/tasks", status_code=201)
    def create_task(
        project_id: UUID,
        body: CreateTaskBody,
        op: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            return db.create_task(
                project_id=project_id,
                assigned_role_code=body.assigned_role_code,
                title=body.title,
                instruction=body.instruction,
                priority=body.priority,
                request_id=body.request_id,
                parent_task_id=body.parent_task_id,
                enqueue_immediately=body.enqueue_immediately,
                actor_id=UUID(op["user_id"]),
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    # ---- Human Approval Gates ----
    @app.get("/v1/approvals")
    def list_approvals(
        status_filter: str | None = Query(default=None, alias="status"),
        project_id: UUID | None = Query(default=None),
        task_id: UUID | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        _op: dict[str, Any] = Depends(require_operator),
    ) -> dict[str, Any]:
        try:
            rows = db.list_approvals(status=status_filter, project_id=project_id, task_id=task_id, limit=limit)
            return {"count": len(rows), "approvals": rows}
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/approvals/request")
    def request_approval(body: ApprovalRequestBody, op: dict[str, Any] = Depends(require_operator)) -> dict[str, Any]:
        try:
            return db.request_approval(
                project_id=body.project_id,
                task_id=body.task_id,
                gate_code=body.gate_code,
                operation_key=body.operation_key,
                target_version=body.target_version,
                target_hash=body.target_hash,
                requested_by=UUID(op["user_id"]),
                artifact_id=body.artifact_id,
                evidence=body.evidence,
                expires_in_minutes=body.expires_in_minutes,
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/approvals/{approval_id}/decide")
    def decide_approval(
        approval_id: UUID,
        body: ApprovalDecisionBody,
        op: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            return db.decide_approval(
                approval_id=approval_id,
                reviewer_id=UUID(op["user_id"]),
                decision=body.decision,
                reason=body.reason,
                next_task_state=body.next_task_state,
                consume_immediately=body.consume_immediately,
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/approvals/{approval_id}/consume")
    def consume_approval(
        approval_id: UUID,
        body: ApprovalConsumeBody,
        _op: dict[str, Any] = Depends(require_operator),
    ) -> dict[str, Any]:
        try:
            return db.consume_approval(
                approval_id=approval_id,
                operation_key=body.operation_key,
                target_hash=body.target_hash,
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/approvals/{approval_id}/revoke")
    def revoke_approval(
        approval_id: UUID,
        body: ApprovalRevokeBody,
        op: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            return db.revoke_approval(
                approval_id=approval_id,
                actor_id=UUID(op["user_id"]),
                reason=body.reason,
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/approvals/expire")
    def expire_approvals(_op: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        try:
            return db.expire_stale_approvals()
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    # ---- Task Recovery ----
    @app.get("/v1/executions/open")
    def open_executions(_op: dict[str, Any] = Depends(require_operator)) -> dict[str, Any]:
        try:
            rows = db.list_open_executions()
            return {"count": len(rows), "executions": rows}
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/recovery/sweep")
    def sweep_leases(_op: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        try:
            return db.sweep_expired_leases()
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/recovery/executions/{execution_id}/recover")
    def recover_execution(
        execution_id: UUID,
        body: RecoverExecutionBody,
        op: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            return db.recover_execution(
                execution_id=execution_id,
                lease_epoch=body.lease_epoch,
                evidence_ref=body.evidence_ref,
                stopped_at=body.stopped_at,
                llm_resolution=body.llm_resolution,
                op_resolution=body.op_resolution,
                actor_id=UUID(op["user_id"]),
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    # ---- Retries & Failures ----
    @app.get("/v1/failures")
    def list_failures(
        only_open: bool = Query(default=True),
        limit: int = Query(default=50, ge=1, le=200),
        _op: dict[str, Any] = Depends(require_operator),
    ) -> dict[str, Any]:
        try:
            rows = db.list_failures(only_open=only_open, limit=limit)
            return {"count": len(rows), "failures": rows}
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/tasks/{task_id}/retry")
    def retry_task(
        task_id: UUID,
        body: RetryTaskBody,
        op: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            return db.retry_task(
                task_id=task_id,
                reason=body.reason,
                actor_id=UUID(op["user_id"]),
                delay_seconds=body.delay_seconds,
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/failures/{failure_id}/close")
    def close_failure(
        failure_id: UUID,
        body: CloseFailureBody,
        op: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            return db.close_failure(
                failure_id=failure_id,
                reason=body.reason,
                actor_id=UUID(op["user_id"]),
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/retries/enqueue")
    def enqueue_retries(_op: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        try:
            return db.enqueue_authorized_retries()
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    # ---- Safe Cancellation ----
    @app.post("/v1/tasks/{task_id}/cancel")
    def cancel_task(
        task_id: UUID,
        body: CancelTaskBody,
        op: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            return db.request_task_cancellation(
                task_id=task_id,
                reason=body.reason,
                actor_id=UUID(op["user_id"]),
                cascade_children=body.cascade_children,
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.post("/v1/executions/{execution_id}/cancel/finalize")
    def finalize_cancel(
        execution_id: UUID,
        body: FinalizeCancelBody,
        op: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            return db.finalize_task_cancellation(
                execution_id=execution_id,
                lease_epoch=body.lease_epoch,
                evidence_ref=body.evidence_ref,
                stopped_at=body.stopped_at,
                actor_id=UUID(op["user_id"]),
            )
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None


    # ---- Global Task Monitoring ----
    @app.get("/v1/tasks")
    def list_tasks(
        project_id: UUID | None = Query(default=None),
        status_filter: str | None = Query(default=None, alias="status"),
        role_code: str | None = Query(default=None),
        search: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=300),
        _op: dict[str, Any] = Depends(require_operator),
    ) -> dict[str, Any]:
        try:
            rows = db.list_tasks(
                project_id=project_id,
                status=status_filter,
                role_code=role_code,
                search=search,
                limit=limit,
            )
            return {"count": len(rows), "tasks": rows}
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.get("/v1/tasks/{task_id}/history")
    def task_history(task_id: UUID, _op: dict[str, Any] = Depends(require_operator)) -> dict[str, Any]:
        try:
            return db.get_task_history(task_id)
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    # ---- Reports & Exports ----
    @app.get("/v1/reports/summary")
    def report_summary(
        project_id: UUID | None = Query(default=None),
        days: int = Query(default=14, ge=1, le=365),
        _op: dict[str, Any] = Depends(require_operator),
    ) -> dict[str, Any]:
        try:
            return db.get_report_summary(project_id=project_id, days=days)
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.get("/v1/reports/export")
    def report_export(
        dataset: str = Query(default="tasks"),
        fmt: str = Query(default="csv", alias="format"),
        project_id: UUID | None = Query(default=None),
        limit: int = Query(default=500, ge=1, le=500),
        _op: dict[str, Any] = Depends(require_operator),
    ) -> Response:
        ds = dataset.lower().strip()
        f = fmt.lower().strip()
        if f not in ("csv", "json"):
            raise HTTPException(status_code=400, detail={"error_code": "INVALID_EXPORT_FORMAT"})
        try:
            if ds == "projects":
                rows = db.list_projects(limit=min(limit, 200))
                if project_id:
                    rows = [r for r in rows if str(r["project_id"]) == str(project_id)]
            elif ds == "tasks":
                rows = db.list_tasks(project_id=project_id, limit=min(limit, 300))
            elif ds == "approvals":
                rows = db.list_approvals(project_id=project_id, limit=min(limit, 200))
            elif ds == "audit_logs":
                rows = db.list_audit_logs(project_id=project_id, limit=limit)
            elif ds == "errors":
                rows = db.list_error_logs(project_id=project_id, limit=limit)
            else:
                raise HTTPException(status_code=400, detail={"error_code": "INVALID_EXPORT_DATASET"})
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

        filename = f"agency-{ds}.{f}"
        if f == "json":
            body = json.dumps({"dataset": ds, "count": len(rows), "rows": rows}, default=str, indent=2)
            return Response(
                content=body,
                media_type="application/json",
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )

        buf = io.StringIO()
        if rows:
            fieldnames = list(rows[0].keys())
            writer = csv.DictWriter(buf, fieldnames=fieldnames)
            writer.writeheader()
            for r in rows:
                flat = {
                    k: (json.dumps(v, default=str) if isinstance(v, (dict, list)) else ("" if v is None else str(v)))
                    for k, v in r.items()
                }
                writer.writerow(flat)
        return Response(
            content=buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ---- Audit & Error Logs ----
    @app.get("/v1/logs/audit")
    def audit_logs(
        project_id: UUID | None = Query(default=None),
        action: str | None = Query(default=None),
        resource_type: str | None = Query(default=None),
        outcome: str | None = Query(default=None),
        search: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
        _op: dict[str, Any] = Depends(require_operator),
    ) -> dict[str, Any]:
        try:
            rows = db.list_audit_logs(
                project_id=project_id,
                action=action,
                resource_type=resource_type,
                outcome=outcome,
                search=search,
                limit=limit,
            )
            return {"count": len(rows), "logs": rows}
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    @app.get("/v1/logs/errors")
    def error_logs(
        project_id: UUID | None = Query(default=None),
        task_id: UUID | None = Query(default=None),
        category: str | None = Query(default=None),
        unresolved_only: bool = Query(default=False),
        search: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
        _op: dict[str, Any] = Depends(require_operator),
    ) -> dict[str, Any]:
        try:
            rows = db.list_error_logs(
                project_id=project_id,
                task_id=task_id,
                category=category,
                unresolved_only=unresolved_only,
                search=search,
                limit=limit,
            )
            return {"count": len(rows), "errors": rows}
        except ControlPlaneDBError as exc:
            raise _map_db_error(exc) from None

    frontend_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if (frontend_dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend-ui")

    return app


def create_runtime_app() -> FastAPI:
    return create_app(ControlPlaneDB(ControlPlaneDBConfig.from_env()))
