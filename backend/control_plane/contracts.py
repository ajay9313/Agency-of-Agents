from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class DispatchToggleRequest(BaseModel):
    enabled: bool
    reason: str = Field(..., min_length=1, max_length=500)


class ApprovalRequestBody(BaseModel):
    project_id: UUID
    task_id: UUID
    gate_code: Literal["AG01", "AG02", "AG03", "AG04", "AG05", "AG06", "AG07"]
    operation_key: str = Field(..., min_length=1, max_length=200)
    target_version: str = Field(..., min_length=1, max_length=200)
    target_hash: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    artifact_id: UUID | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    expires_in_minutes: int = Field(default=1440, ge=1, le=43200)


class ApprovalDecisionBody(BaseModel):
    decision: Literal["APPROVED", "REJECTED"]
    reason: str = Field(..., min_length=1, max_length=1000)
    next_task_state: Literal["COMPLETED", "PENDING", "REJECTED", "BLOCKED", "CANCELLED"] | None = None
    consume_immediately: bool = False


class ApprovalConsumeBody(BaseModel):
    operation_key: str = Field(..., min_length=1, max_length=200)
    target_hash: str = Field(..., pattern=r"^[a-f0-9]{64}$")


class ApprovalRevokeBody(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)


class RecoverExecutionBody(BaseModel):
    lease_epoch: int = Field(..., ge=1)
    evidence_ref: str = Field(..., min_length=1, max_length=1000)
    stopped_at: str | None = None
    llm_resolution: Literal["CONFIRMED_NOT_SENT", "CONFIRMED_CONSUMED"] = "CONFIRMED_CONSUMED"
    op_resolution: Literal["VERIFIED", "FAILED", "COMPENSATED"] = "FAILED"


class RetryTaskBody(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500)
    delay_seconds: int | None = Field(default=None, ge=0, le=86400)


class CloseFailureBody(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500)


class CancelTaskBody(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)
    cascade_children: bool = False


class FinalizeCancelBody(BaseModel):
    lease_epoch: int = Field(..., ge=1)
    evidence_ref: str = Field(..., min_length=1, max_length=1000)
    stopped_at: str | None = None
