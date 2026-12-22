import json
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


TASK_CONTEXT_LIMITS = {
    "CLASSIFICATION": 2048,
    "ROUTINE": 4096,
    "CODING": 8192,
    "COMPLEX_DESIGN": 16384,
}


class LLMRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"]
    request_id: UUID
    project_id: UUID
    task_id: UUID
    execution_id: UUID
    lease_epoch: int = Field(strict=True, ge=1, le=9223372036854775807)
    role_id: str = Field(pattern=r"^[A-Z][A-Z0-9-]{0,49}$")
    attempt: int = Field(strict=True, ge=1)
    correlation_id: UUID

    idempotency_key: str = Field(
        pattern=r"^[A-Za-z0-9._:-]{1,255}$"
    )

    prompt_version: str = Field(
        pattern=r"^[A-Za-z0-9._:-]{1,100}$"
    )

    context_refs: list[UUID] = Field(max_length=100)

    output_schema_id: str = Field(
        pattern=r"^[A-Za-z0-9._:-]{1,100}$"
    )

    task_class: Literal[
        "CLASSIFICATION",
        "ROUTINE",
        "CODING",
        "COMPLEX_DESIGN"
    ]

    input_budget: int = Field(strict=True, ge=1, le=16384)
    output_budget: int = Field(strict=True, ge=1, le=16384)

    @model_validator(mode="after")
    def validate_request(self):
        limit = TASK_CONTEXT_LIMITS[self.task_class]

        if self.input_budget + self.output_budget > limit:
            raise ValueError("TOKEN_BUDGET_EXCEEDED")

        if len(self.context_refs) != len(set(self.context_refs)):
            raise ValueError("DUPLICATE_CONTEXT_REFERENCE")

        return self


if __name__ == "__main__":
    path = (
        Path(__file__).resolve().parents[2]
        / "contracts"
        / "llm-request-v1.json"
    )

    path.write_text(
        json.dumps(LLMRequest.model_json_schema(), indent=2),
        encoding="utf-8"
    )

    print("Created:", path)
