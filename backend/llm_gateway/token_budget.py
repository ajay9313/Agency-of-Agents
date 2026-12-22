from dataclasses import dataclass


@dataclass(frozen=True)
class TokenBudget:
    estimated_input_tokens: int
    input_budget: int
    max_output_tokens: int
    context_limit: int


def estimate_local_input_tokens(prompt: str) -> int:
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("INVALID_PROMPT")

    return len(prompt.encode("utf-8")) + 64


def validate_local_budget(
    prompt: str,
    input_budget: int,
    output_budget: int,
    context_limit: int = 4096,
    output_limit: int = 1024
) -> TokenBudget:

    for value in (
        input_budget,
        output_budget,
        context_limit,
        output_limit
    ):
        if type(value) is not int or value < 1:
            raise ValueError("INVALID_TOKEN_BUDGET")

    if output_budget > output_limit:
        raise ValueError("MODEL_OUTPUT_LIMIT_EXCEEDED")

    if input_budget + output_budget > context_limit:
        raise ValueError("MODEL_CONTEXT_LIMIT_EXCEEDED")

    estimated_input = estimate_local_input_tokens(prompt)

    if estimated_input > input_budget:
        raise ValueError("INPUT_TOKEN_BUDGET_EXCEEDED")

    return TokenBudget(
        estimated_input_tokens=estimated_input,
        input_budget=input_budget,
        max_output_tokens=output_budget,
        context_limit=context_limit
    )


def validate_reported_usage(
    budget: TokenBudget,
    actual_input: int,
    actual_output: int
):
    for value in (actual_input, actual_output):
        if type(value) is not int or value < 0:
            raise ValueError("INVALID_REPORTED_TOKEN_USAGE")

    if actual_input > budget.input_budget:
        raise ValueError("ACTUAL_INPUT_LIMIT_EXCEEDED")

    if actual_input > budget.estimated_input_tokens:
        raise ValueError("TOKEN_ESTIMATE_UNDERESTIMATED")

    if actual_output > budget.max_output_tokens:
        raise ValueError("ACTUAL_OUTPUT_LIMIT_EXCEEDED")

    if actual_input + actual_output > budget.context_limit:
        raise ValueError("ACTUAL_CONTEXT_LIMIT_EXCEEDED")

    return {
        "input_tokens": actual_input,
        "output_tokens": actual_output,
        "total_tokens": actual_input + actual_output,
        "is_estimated": False
    }
