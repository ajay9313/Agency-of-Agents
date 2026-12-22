import pytest

from backend.llm_gateway.token_budget import (
    validate_local_budget,
    validate_reported_usage
)


def test_valid_budget():
    budget = validate_local_budget("Hello", 512, 256)

    assert budget.estimated_input_tokens == 69
    assert budget.max_output_tokens == 256


def test_large_input_rejected():
    with pytest.raises(
        ValueError, match="INPUT_TOKEN_BUDGET_EXCEEDED"
    ):
        validate_local_budget("A" * 500, 256, 128)


def test_output_limit():
    with pytest.raises(
        ValueError, match="MODEL_OUTPUT_LIMIT_EXCEEDED"
    ):
        validate_local_budget("Hello", 2048, 1025)


def test_context_limit():
    with pytest.raises(
        ValueError, match="MODEL_CONTEXT_LIMIT_EXCEEDED"
    ):
        validate_local_budget("Hello", 4096, 1024)


def test_empty_prompt():
    with pytest.raises(ValueError, match="INVALID_PROMPT"):
        validate_local_budget(" ", 512, 256)


def test_invalid_budget():
    with pytest.raises(
        ValueError, match="INVALID_TOKEN_BUDGET"
    ):
        validate_local_budget("Hello", True, 256)


def test_reported_usage():
    budget = validate_local_budget("Hello", 512, 256)

    result = validate_reported_usage(budget, 10, 20)

    assert result["total_tokens"] == 30
    assert result["is_estimated"] is False


def test_actual_output_limit():
    budget = validate_local_budget("Hello", 512, 256)

    with pytest.raises(
        ValueError, match="ACTUAL_OUTPUT_LIMIT_EXCEEDED"
    ):
        validate_reported_usage(budget, 10, 257)


def test_underestimated_input():
    budget = validate_local_budget("Hello", 512, 256)

    with pytest.raises(
        ValueError, match="TOKEN_ESTIMATE_UNDERESTIMATED"
    ):
        validate_reported_usage(budget, 70, 20)
