import hashlib
import json
from pathlib import Path
from typing import Any, Literal, Mapping
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.tool_executor.contracts import (
    RoleToolGrant,
    TOOL_REGISTRY_SPECS,
    ToolInvocation,
    ToolResult,
)
from backend.tool_executor.db import ToolExecutorDBProtocol
from backend.tool_executor.executor import TrustedToolExecutor


class ToolServiceInputError(ValueError):
    """Sanitized input validation error raised prior to DB operation creation."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ToolOperationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    task_id: UUID
    execution_id: UUID
    lease_epoch: int = Field(strict=True, ge=1)
    role_code: str = Field(pattern=r"^[A-Z][A-Z0-9-]{0,49}$")
    tool_code: str = Field(min_length=3, max_length=100)
    operation_key: str = Field(min_length=1, max_length=255)
    arguments: dict[str, Any] = Field(default_factory=dict)
    approval_ref: str | None = Field(default=None, min_length=1, max_length=200)


class ToolOperationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: UUID
    operation_status: Literal["PLANNED", "IN_PROGRESS", "VERIFIED", "FAILED", "UNCERTAIN", "RECONCILING", "COMPENSATED", "CANCELLED"]
    idempotent_replay: bool
    result_ref: str | None = None
    result: ToolResult | None = None


def compute_input_hash(tool_code: str, validated_args: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"tool_code": tool_code, "arguments": validated_args},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def derive_target_ref(tool_code: str, validated_args: dict[str, Any]) -> str:
    if tool_code.startswith("workspace."):
        subdir = str(validated_args.get("subdir", "repository"))
        rel = str(validated_args.get("relative_path", "")).strip()
        return f"{subdir}/{rel}" if rel else subdir
    worktree = validated_args.get("worktree_name")
    base = f"worktrees/{worktree}" if worktree else "repository"
    if tool_code == "git.commit":
        paths = validated_args.get("paths") or []
        return f"{base}:{','.join(paths[:5])}"[:1024]
    if tool_code == "pytest.run":
        targets = validated_args.get("target_paths") or []
        return f"{base}:{','.join(targets[:5])}"[:1024] if targets else base
    return base


def _derive_result_ref(tool_code: str, result: ToolResult) -> str | None:
    out = result.output or {}
    if tool_code in ("workspace.read_file", "workspace.write_file"):
        subdir = out.get("subdir")
        rel = out.get("relative_path")
        if subdir and rel:
            return f"{subdir}/{rel}"
    elif tool_code == "workspace.list_files":
        subdir = out.get("subdir")
        if subdir:
            return f"{subdir}:count={out.get('count', 0)}"
    elif tool_code == "git.commit":
        sha = out.get("commit_sha")
        if sha:
            return f"commit:{sha}"
    elif tool_code == "git.status":
        return "git:clean" if out.get("clean") else f"git:dirty:{len(out.get('entries') or [])}"
    elif tool_code == "git.diff":
        return "git:diff:staged" if out.get("staged") else "git:diff:unstaged"
    elif tool_code == "pytest.run":
        return f"pytest:exit={out.get('exit_code')}"
    return None


def _build_audit_evidence(tool_code: str, result: ToolResult) -> dict[str, Any]:
    """Build compact, non-sensitive metadata for execution.operations.verification_evidence."""
    out = result.output or {}
    evidence: dict[str, Any] = {
        "executor_status": result.status,
        "duration_ms": result.duration_ms,
        "truncated": result.truncated,
    }
    if tool_code in ("workspace.read_file", "workspace.write_file"):
        if "sha256" in out:
            evidence["sha256"] = out["sha256"]
        if "size_bytes" in out:
            evidence["size_bytes"] = out["size_bytes"]
    elif tool_code == "workspace.list_files":
        if "count" in out:
            evidence["entry_count"] = out["count"]
    elif tool_code == "git.commit":
        if "commit_sha" in out:
            evidence["commit_sha"] = out["commit_sha"]
        if "paths" in out:
            evidence["path_count"] = len(out["paths"])
    elif tool_code == "git.status":
        evidence["clean"] = bool(out.get("clean"))
        evidence["entry_count"] = len(out.get("entries") or [])
    elif tool_code == "pytest.run":
        evidence["exit_code"] = out.get("exit_code")
        evidence["passed"] = bool(out.get("passed"))
    return evidence


class AuditedToolService:
    """Coordinates PostgreSQL authorization/audit records with TrustedToolExecutor."""

    def __init__(
        self,
        db: ToolExecutorDBProtocol,
        *,
        storage_root: Path | None = None,
        min_free_disk_percent: float | None = None,
        environ: Mapping[str, str] | None = None,
    ):
        self._db = db
        self._storage_root = storage_root
        self._min_free_disk_percent = min_free_disk_percent
        self._environ = environ

    def list_policies(self, role_code: str | None = None) -> list[dict[str, Any]]:
        return self._db.list_role_tool_policies(role_code)

    def execute_operation(
        self,
        request: ToolOperationRequest,
        *,
        agent_execution_id: str,
    ) -> ToolOperationResponse:
        spec = TOOL_REGISTRY_SPECS.get(request.tool_code)
        if spec is None:
            raise ToolServiceInputError("TOOL_NOT_REGISTERED")

        try:
            validated_model = spec.input_model.model_validate(request.arguments)
        except ValidationError:
            raise ToolServiceInputError("INVALID_TOOL_ARGUMENTS") from None

        validated_args = validated_model.model_dump(mode="json")
        input_hash = compute_input_hash(request.tool_code, validated_args)
        target_ref = derive_target_ref(request.tool_code, validated_args)

        begin = self._db.begin_tool_operation(
            project_id=request.project_id,
            task_id=request.task_id,
            execution_id=request.execution_id,
            lease_epoch=request.lease_epoch,
            role_code=request.role_code,
            agent_execution_id=agent_execution_id,
            tool_code=request.tool_code,
            operation_key=request.operation_key,
            target_ref=target_ref,
            input_hash=input_hash,
            approval_ref=request.approval_ref,
        )

        op_id = UUID(str(begin["operation_id"]))
        if begin.get("status") == "OPERATION_ALREADY_EXISTS":
            return ToolOperationResponse(
                operation_id=op_id,
                operation_status=begin["operation_status"],
                idempotent_replay=True,
                result_ref=begin.get("result_ref"),
                result=None,
            )

        restrictions = begin.get("restrictions")
        if not isinstance(restrictions, dict):
            restrictions = {}

        scoped_grants = {
            request.role_code: {
                request.tool_code: RoleToolGrant(is_allowed=True, restrictions=restrictions)
            }
        }
        executor = TrustedToolExecutor(
            storage_root=self._storage_root,
            role_policies=scoped_grants,
            enabled_tools=frozenset({request.tool_code}),
            min_free_disk_percent=self._min_free_disk_percent,
            environ=self._environ,
        )

        invocation = ToolInvocation(
            project_id=request.project_id,
            task_id=request.task_id,
            execution_id=request.execution_id,
            lease_epoch=request.lease_epoch,
            role_code=request.role_code,
            tool_code=request.tool_code,
            arguments=validated_args,
            approval_ref=request.approval_ref,
        )

        try:
            result = executor.execute(invocation)
        except Exception:
            self._db.complete_tool_operation(
                operation_id=op_id,
                execution_id=request.execution_id,
                lease_epoch=request.lease_epoch,
                outcome="UNCERTAIN",
                result_ref=None,
                evidence={"executor_status": "UNHANDLED_EXCEPTION"},
                error_code="TOOL_EXECUTOR_EXCEPTION",
            )
            raise

        if result.status == "SUCCESS":
            outcome = "VERIFIED"
            result_ref = _derive_result_ref(request.tool_code, result)
            err_code = None
        elif result.status == "TIMEOUT":
            outcome = "UNCERTAIN"
            result_ref = None
            err_code = result.error_code or "TOOL_TIMEOUT"
        else:
            outcome = "FAILED"
            result_ref = None
            err_code = result.error_code or "TOOL_EXECUTION_FAILED"

        evidence = _build_audit_evidence(request.tool_code, result)
        completed = self._db.complete_tool_operation(
            operation_id=op_id,
            execution_id=request.execution_id,
            lease_epoch=request.lease_epoch,
            outcome=outcome,
            result_ref=result_ref,
            evidence=evidence,
            error_code=err_code,
        )

        return ToolOperationResponse(
            operation_id=op_id,
            operation_status=completed["operation_status"],
            idempotent_replay=False,
            result_ref=result_ref,
            result=result,
        )