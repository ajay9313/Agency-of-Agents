from uuid import uuid4

import pytest

from backend.llm_gateway.contracts import LLMRequest
from backend.llm_gateway.cache_keys import build_local_cache_key


@pytest.fixture
def request_data():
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
        "idempotency_key": "cache-test",
        "prompt_version": "pm-v1",
        "context_refs": [],
        "output_schema_id": "pm-result-v1",
        "task_class": "ROUTINE",
        "input_budget": 512,
        "output_budget": 128
    }


@pytest.fixture
def key_builder(request_data):
    defaults = {
        "prompt": "Return a JSON answer.",
        "response_schema": {
            "type": "object",
            "properties": {
                "answer": {"type": "integer"}
            }
        },
        "model_id": uuid4(),
        "model_version": "a" * 64,
        "policy_version": 1,
        "provider_policy_version": 1
    }

    def build(data=None, **overrides):
        return build_local_cache_key(
            request=LLMRequest.model_validate(
                request_data if data is None else data
            ),
            **(defaults | overrides)
        )

    return build


def test_identical_requests(key_builder):
    assert key_builder() == key_builder()
    assert len(key_builder()) == 64


@pytest.mark.parametrize("field", [
    "project_id",
    "task_id"
])
def test_scope_isolation(key_builder, request_data, field):
    original = key_builder()
    request_data[field] = uuid4()

    assert key_builder(request_data) != original


def test_agent_isolation(key_builder, request_data):
    original = key_builder()
    request_data["role_id"] = "FE"

    assert key_builder(request_data) != original


def test_reuse_across_attempts(key_builder, request_data):
    original = key_builder()

    request_data.update(
        request_id=uuid4(),
        execution_id=uuid4(),
        lease_epoch=2,
        attempt=2,
        idempotency_key="second-attempt"
    )

    assert key_builder(request_data) == original


def test_changed_prompt(key_builder):
    assert key_builder(prompt="Different prompt") != key_builder()


def test_changed_model(key_builder):
    assert key_builder(model_version="b" * 64) != key_builder()


def test_changed_policy(key_builder):
    assert key_builder(policy_version=2) != key_builder()


def test_changed_provider_policy(key_builder):
    assert key_builder(provider_policy_version=2) != key_builder()


def test_changed_schema(key_builder):
    assert key_builder(
        response_schema={"type": "string"}
    ) != key_builder()


def test_changed_budget(key_builder, request_data):
    original = key_builder()
    request_data["output_budget"] = 64

    assert key_builder(request_data) != original


def test_unresolved_context_rejected(key_builder, request_data):
    request_data["context_refs"] = [uuid4()]

    with pytest.raises(
        ValueError,
        match="CACHE_CONTEXT_NOT_SUPPORTED"
    ):
        key_builder(request_data)
