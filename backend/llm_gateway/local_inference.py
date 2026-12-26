import json
import time

import httpx
from pydantic import BaseModel, ConfigDict

from backend.llm_gateway.ollama_adapter import (
    OLLAMA_URL,
    LOCAL_MODEL,
    discover_local_model
)

from backend.llm_gateway.token_budget import (
    validate_local_budget,
    validate_reported_usage
)


def generate_local_json(
    prompt,
    response_model,
    expected_digest,
    input_budget,
    output_budget
):
    model = discover_local_model()

    if model["model_version"] != expected_digest:
        raise ValueError("LOCAL_MODEL_VERSION_CHANGED")

    budget = validate_local_budget(
        prompt,
        input_budget,
        output_budget,
        model["configured_context_limit"],
        model["configured_output_limit"]
    )

    started = time.perf_counter()

    with httpx.Client(
        base_url=OLLAMA_URL,
        timeout=httpx.Timeout(180.0, connect=5.0),
        follow_redirects=False,
        trust_env=False
    ) as client:

        response = client.post(
            "/api/generate",
            json={
                "model": LOCAL_MODEL,
                "prompt": prompt,
                "stream": False,
                "raw": True,
                "think": False,
                "format": response_model.model_json_schema(),
                "keep_alive": 0,
                "options": {
                    "num_ctx": budget.context_limit,
                    "num_predict": budget.max_output_tokens,
                    "temperature": 0,
                    "repeat_penalty": 1.15
                }
            }
        )

        response.raise_for_status()
        result = response.json()

    duration_ms = round(
        (time.perf_counter() - started) * 1000
    )

    if (
        result.get("model") != LOCAL_MODEL
        or result.get("done") is not True
        or result.get("done_reason") != "stop"
    ):
        raise ValueError("INCOMPLETE_OR_INVALID_INFERENCE")

    usage = validate_reported_usage(
        budget,
        result["prompt_eval_count"],
        result["eval_count"]
    )

    output = response_model.model_validate_json(
        result["response"]
    )

    if discover_local_model()["model_version"] != expected_digest:
        raise ValueError("LOCAL_MODEL_VERSION_CHANGED")

    return {
        "provider": "OLLAMA",
        "model": LOCAL_MODEL,
        "model_version": expected_digest,
        "output": output.model_dump(mode="json"),
        "usage": usage,
        "estimated_input_tokens": budget.estimated_input_tokens,
        "duration_ms": duration_ms
    }


class BenchmarkResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    answer: int


if __name__ == "__main__":
    prompt = (
        "<|im_start|>system\n"
        "Return only a JSON object containing an integer answer."
        "<|im_end|>\n"
        "<|im_start|>user\n"
        "What is 17 plus 25?"
        "<|im_end|>\n"
        "<|im_start|>assistant\n"
    )

    result = generate_local_json(
        prompt=prompt,
        response_model=BenchmarkResult,
        expected_digest="0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0",
        input_budget=512,
        output_budget=64
    )

    if result["output"]["answer"] != 42:
        raise ValueError("BENCHMARK_QUALITY_CHECK_FAILED")

    result["benchmark_status"] = "PASSED"

    print(json.dumps(result, indent=2))
