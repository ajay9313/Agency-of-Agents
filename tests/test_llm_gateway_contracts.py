from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.llm_gateway.app import app
from backend.llm_gateway.contracts import LLMRequest


def valid_request():
    return {
        "schema_version": "1.0",
        "request_id": uuid4(),
        "project_id": uuid4(),
        "task_id": uuid4(),
        "execution_id": uuid4(),
        "lease_epoch": 1,
        "role_id": "PM",
        "attempt": 1,
        "correlation_id": uuid4(),
        "idempotency_key": "test-request-001",
        "prompt_version": "pm-v1",
        "context_refs": [],
        "output_schema_id": "pm-result-v1",
        "task_class": "ROUTINE",
        "input_budget": 3072,
        "output_budget": 1024
    }


def test_valid_request():
    LLMRequest.model_validate(valid_request())


def test_excess_token_budget():
    request = valid_request()
    request["output_budget"] = 1025

    with pytest.raises(
        ValidationError, match="TOKEN_BUDGET_EXCEEDED"
    ):
        LLMRequest.model_validate(request)


def test_invalid_lease_epoch():
    request = valid_request()
    request["lease_epoch"] = 0

    with pytest.raises(ValidationError):
        LLMRequest.model_validate(request)


def test_unknown_fields():
    request = valid_request()
    request["provider_override"] = "unapproved-provider"

    with pytest.raises(ValidationError):
        LLMRequest.model_validate(request)


def test_duplicate_context():
    request = valid_request()
    reference = uuid4()
    request["context_refs"] = [reference, reference]

    with pytest.raises(
        ValidationError, match="DUPLICATE_CONTEXT_REFERENCE"
    ):
        LLMRequest.model_validate(request)


def test_gateway_health():
    client = TestClient(app)
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["inference_enabled"] is False


def test_inference_not_exposed():
    client = TestClient(app)

    response = client.post("/internal/v1/llm/requests", json={})

    assert response.status_code == 404
