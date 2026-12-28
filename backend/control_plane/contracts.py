from datetime import date
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


# ---- Auth ----
class LoginRequestBody(BaseModel):
    username: str = Field(..., min_length=1, max_length=100)
    password: str = Field(..., min_length=1, max_length=256)
    ttl_hours: int = Field(default=12, ge=1, le=720)


# ---- Dispatch ----
class DispatchToggleRequest(BaseModel):
    enabled: bool
    reason: str = Field(..., min_length=1, max_length=500)


# ---- Projects, Requests, Requirements, Milestones, Tasks ----
class CreateProjectBody(BaseModel):
    name: str = Field(..., min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    workspace_path: str | None = Field(default=None, max_length=500)
    repository_path: str | None = Field(default=None, max_length=500)


class UpdateProjectBody(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    status: Literal["CREATED", "ACTIVE", "PAUSED", "COMPLETED", "ARCHIVED"] | None = None
    workspace_path: str | None = Field(default=None, max_length=500)
    repository_path: str | None = Field(default=None, max_length=500)


class CreateProjectRequestBody(BaseModel):
    request_type: Literal["FEATURE", "BUGFIX", "REFACTOR", "SECURITY", "INFRA", "RESEARCH", "GENERAL"] = "FEATURE"
    request_content: str = Field(..., min_length=3, max_length=10000)
    source_channel: str = Field(default="WEB_UI", min_length=1, max_length=50)
    idempotency_key: str | None = Field(default=None, max_length=200)


class CreateRequirementBody(BaseModel):
    requirement_code: str = Field(..., min_length=2, max_length=50)
    title: str = Field(..., min_length=2, max_length=200)
    description: str = Field(..., min_length=2, max_length=10000)
    acceptance_criteria: str | None = Field(default=None, max_length=10000)
    request_id: UUID | None = None


class CreateMilestoneBody(BaseModel):
    title: str = Field(..., min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    target_date: date | None = None


class UpdateMilestoneBody(BaseModel):
    status: Literal["PENDING", "IN_PROGRESS", "COMPLETED", "CANCELLED"]


class CreateTaskBody(BaseModel):
    assigned_role_code: str = Field(..., min_length=2, max_length=20)
    title: str = Field(..., min_length=2, max_length=250)
    instruction: str = Field(..., min_length=3, max_length=20000)
    priority: Literal[25, 50, 75, 100] = 50
    request_id: UUID | None = None
    parent_task_id: UUID | None = None
    enqueue_immediately: bool = False


# ---- Human Approval Gates ----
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


# ---- Recovery, Retries, Safe Cancellation ----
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
