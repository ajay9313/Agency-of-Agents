import json

from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class BaseMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"]
    message_id: UUID
    project_id: UUID
    task_id: UUID
    parent_task_id: UUID | None
    correlation_id: UUID
    execution_id: UUID
    lease_epoch: int = Field(strict=True, ge=1)
    sender: str = Field(min_length=1, max_length=50)
    recipient: str = Field(min_length=1, max_length=50)
    attempt: int = Field(strict=True, ge=1)

    @model_validator(mode="after")
    def validate_identifiers(self):
        if self.parent_task_id == self.task_id:
            raise ValueError("Task cannot be its own parent")

        if self.sender == self.recipient:
            raise ValueError("Sender and recipient must differ")

        return self


class TaskAssignment(BaseMessage):
    message_type: Literal["TASK_ASSIGNMENT"]
    instruction: str = Field(min_length=1)
    priority: int = Field(strict=True, json_schema_extra={"enum": [25, 50, 75, 100]})
    context_refs: list[str]
    dependencies: list[UUID]
    idempotency_key: str = Field(
        min_length=1, max_length=255
    )

    @model_validator(mode="after")
    def validate_assignment(self):
        if self.priority not in (25, 50, 75, 100):
            raise ValueError("Invalid priority")

        if self.sender != "WF-00":
            raise ValueError("Only WF-00 may assign tasks")

        if self.recipient in ("WF-00", "WF-13"):
            raise ValueError("Invalid agent recipient")

        if not self.instruction.strip():
            raise ValueError("Instruction cannot be empty")

        if self.task_id in self.dependencies:
            raise ValueError("Self-dependency prohibited")

        if len(set(self.dependencies)) != len(self.dependencies):
            raise ValueError("Duplicate dependencies")

        return self


class ErrorDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1)
    retryable: bool = Field(strict=True)


class TaskResult(BaseMessage):
    message_type: Literal["TASK_RESULT"]

    status: Literal[
        "SUCCESS",
        "DELEGATION_REQUIRED",
        "CLARIFICATION_REQUIRED",
        "APPROVAL_REQUIRED",
        "FAILED",
        "BLOCKED"
    ]

    result: dict
    artifacts: list[UUID]
    errors: list[ErrorDetail]

    @model_validator(mode="after")
    def validate_result(self):
        if self.recipient != "WF-00":
            raise ValueError("Results must return to WF-00")

        if self.sender in ("WF-00", "WF-13"):
            raise ValueError("Invalid agent sender")

        if self.status == "FAILED" and not self.errors:
            raise ValueError("Failure requires error details")

        if self.status == "SUCCESS" and self.errors:
            raise ValueError("Successful result contains errors")

        return self


def export_schemas():
    root = Path(__file__).resolve().parents[1]
    directory = root / "contracts"

    directory.mkdir(exist_ok=True)

    contracts = {
        "task-assignment-v1.json": TaskAssignment,
        "task-result-v1.json": TaskResult
    }

    for filename, model in contracts.items():
        path = directory / filename

        path.write_text(
            json.dumps(model.model_json_schema(), indent=4),
            encoding="utf-8"
        )

        print(f"Created: {path}")


if __name__ == "__main__":
    export_schemas()
