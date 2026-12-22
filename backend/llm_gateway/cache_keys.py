import hashlib
import json
import re
from uuid import UUID

from backend.llm_gateway.contracts import LLMRequest
from backend.llm_gateway.ollama_adapter import LOCAL_MODEL
from backend.llm_gateway.token_budget import validate_local_budget


def canonical_hash(value) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False
    ).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()


def build_local_cache_key(
    request: LLMRequest,
    prompt: str,
    response_schema: dict,
    model_id: UUID,
    model_version: str,
    policy_version: int,
    provider_policy_version: int
) -> str:

    if request.context_refs:
        raise ValueError("CACHE_CONTEXT_NOT_SUPPORTED")

    if not isinstance(model_id, UUID):
        raise ValueError("INVALID_MODEL_ID")

    if (
        not isinstance(model_version, str)
        or not re.fullmatch(r"[a-f0-9]{64}", model_version)
    ):
        raise ValueError("INVALID_MODEL_VERSION")

    if not isinstance(response_schema, dict) or not response_schema:
        raise ValueError("INVALID_RESPONSE_SCHEMA")

    for version in (policy_version, provider_policy_version):
        if type(version) is not int or version < 1:
            raise ValueError("INVALID_POLICY_VERSION")

    validate_local_budget(
        prompt,
        request.input_budget,
        request.output_budget
    )

    identity = {
        "cache_key_version": 1,
        "scope": {
            "project_id": str(request.project_id),
            "task_id": str(request.task_id),
            "role_id": request.role_id
        },
        "provider": "OLLAMA",
        "model_id": str(model_id),
        "model_name": LOCAL_MODEL,
        "model_version": model_version,
        "policy_version": policy_version,
        "provider_policy_version": provider_policy_version,
        "prompt_version": request.prompt_version,
        "output_schema_id": request.output_schema_id,
        "task_class": request.task_class,
        "prompt_hash": hashlib.sha256(
            prompt.encode("utf-8")
        ).hexdigest(),
        "response_schema_hash": canonical_hash(response_schema),
        "input_budget": request.input_budget,
        "output_budget": request.output_budget,
        "generation_settings": {
            "num_ctx": 4096,
            "num_predict": request.output_budget,
            "temperature": 0,
            "raw": True,
            "think": False
        }
    }

    return canonical_hash(identity)
