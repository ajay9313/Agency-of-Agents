from typing import Any
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query

from backend.control_plane.contracts import (
    ApprovalConsumeBody,
    ApprovalDecisionBody,
    ApprovalRequestBody,
    ApprovalRevokeBody,
    CancelTaskBody,
    CloseFailureBody,
    DispatchToggleRequest,
    FinalizeCancelBody,
    RecoverExecutionBody,
    RetryTaskBody,
)
from backend.control_plane.db import ControlPlaneDB, ControlPlaneDBConfig, ControlPlaneDBError


_NOT_FOUND_CODES = {
    "TASK_NOT_FOUND",
    "APPROVAL_NOT_FOUND",
    "EXECUTION_LEASE_NOT_FOUND",
    "FAILURE_RECORD_NOT_FOUND",
    "TOOL_OPERATION_NOT_FOUND",
}

_AUTH_CODES = {
    "INVALID_SESSION",
    "SESSION_EXPIRED",
    "OPERATOR_DISABLED",
}

_CONFLICT_CODES = {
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


def create_app(db: ControlPlaneDB) -> FastAPI:
    app = FastAPI(title="Agency Control Plane", version="1.0.0")

    def require_operator(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail={"error_code": "MISSING_BEARER_TOKEN"})
        raw_token = authorization[len("Bearer "):].strip()
        if not raw_token:
            raise HTTPException(status_code=401, detail={"error_code": "MISSING_BEARER_TOKEN"})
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

    return app


def create_runtime_app() -> FastAPI:
    return create_app(ControlPlaneDB(ControlPlaneDBConfig.from_env()))
