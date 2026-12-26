from dataclasses import dataclass
import hashlib
import json
from typing import Any, Mapping, Sequence

from pydantic import BaseModel, ConfigDict

from backend.agents.wave1_contracts import WAVE1_AGENT_DEFINITIONS
from backend.agents.wave2_contracts import WAVE2_AGENT_DEFINITIONS
from backend.agents.mobile_devops_contracts import MOBILE_DEVOPS_AGENT_DEFINITIONS
from backend.agents.security_rca_contracts import SECURITY_RCA_AGENT_DEFINITIONS
from backend.llm_gateway.contracts import TASK_CONTEXT_LIMITS


_MAX_DYNAMIC_INSTRUCTION_CHARS = 4000


class PromptRegistryError(ValueError):
    """Sanitized validation error raised by the trusted prompt registry."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class GatewaySmokeResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    answer: int


@dataclass(frozen=True)
class PromptSpec:
    prompt_version: str
    output_schema_id: str
    schema_name: str
    task_class: str
    allowed_roles: frozenset[str]
    allowed_instruction: str | None
    system_prompt: str
    user_prompt: str
    response_model: type[BaseModel]
    cache_eligible: bool


@dataclass(frozen=True)
class RenderedPrompt:
    prompt_version: str
    output_schema_id: str
    schema_name: str
    schema_hash: str
    role_id: str
    task_class: str
    system_prompt: str
    user_prompt: str
    local_prompt: str
    response_model: type[BaseModel]
    response_schema: dict[str, Any]
    input_hash: str
    cache_eligible: bool


def _build_prompt_registry() -> dict[tuple[str, str], PromptSpec]:
    registry: dict[tuple[str, str], PromptSpec] = {
        ("gateway-smoke-v1", "gateway-smoke-result-v1"): PromptSpec(
            prompt_version="gateway-smoke-v1",
            output_schema_id="gateway-smoke-result-v1",
            schema_name="gateway_smoke_result_v1",
            task_class="CLASSIFICATION",
            allowed_roles=frozenset({"PM"}),
            allowed_instruction="AGENCY_LLM_GATEWAY_SMOKE_TEST",
            system_prompt="Return only a JSON object containing an integer answer.",
            user_prompt="What is 17 plus 25?",
            response_model=GatewaySmokeResult,
            cache_eligible=True,
        ),
    }

    for role_code, defn in (
        *WAVE1_AGENT_DEFINITIONS.items(),
        *WAVE2_AGENT_DEFINITIONS.items(),
        *MOBILE_DEVOPS_AGENT_DEFINITIONS.items(),
        *SECURITY_RCA_AGENT_DEFINITIONS.items(),
    ):
        registry[(defn.prompt_version, defn.output_schema_id)] = PromptSpec(
            prompt_version=defn.prompt_version,
            output_schema_id=defn.output_schema_id,
            schema_name=defn.schema_name,
            task_class="ROUTINE",
            allowed_roles=frozenset({role_code}),
            allowed_instruction=None,
            system_prompt=defn.system_prompt,
            user_prompt=defn.user_prompt_template,
            response_model=defn.response_model,
            cache_eligible=defn.cache_eligible,
        )

    return registry


PROMPT_REGISTRY: dict[tuple[str, str], PromptSpec] = _build_prompt_registry()


def canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_qwen_chat_prompt(system_prompt: str, user_prompt: str) -> str:
    return (
        "<|im_start|>system\n"
        f"{system_prompt}"
        "<|im_end|>\n"
        "<|im_start|>user\n"
        f"{user_prompt}"
        "<|im_end|>\n"
        "<|im_start|>assistant\n"
    )


def _render_user_prompt(spec: PromptSpec, instruction: str) -> str:
    if spec.allowed_instruction is not None:
        if instruction != spec.allowed_instruction:
            raise PromptRegistryError("PROMPT_INSTRUCTION_NOT_ALLOWED")
        return spec.user_prompt

    cleaned = instruction.strip()
    if (
        not cleaned
        or len(cleaned) > _MAX_DYNAMIC_INSTRUCTION_CHARS
        or "\x00" in cleaned
        or "<|im_start|>" in cleaned
        or "<|im_end|>" in cleaned
    ):
        raise PromptRegistryError("PROMPT_INSTRUCTION_NOT_ALLOWED")

    return spec.user_prompt.replace("{{INSTRUCTION}}", cleaned)


def render_trusted_prompt(
    *,
    role_id: str,
    instruction: str,
    prompt_version: str,
    output_schema_id: str,
    task_class: str,
    input_budget: int,
    output_budget: int,
    context_refs: Sequence[Any] = (),
) -> RenderedPrompt:
    if isinstance(context_refs, (str, bytes)) or not isinstance(context_refs, Sequence):
        raise PromptRegistryError("CONTEXT_REFS_NOT_SUPPORTED")

    if len(context_refs) != 0:
        raise PromptRegistryError("CONTEXT_REFS_NOT_SUPPORTED")

    if (
        type(input_budget) is not int
        or type(output_budget) is not int
        or input_budget < 1
        or output_budget < 1
    ):
        raise PromptRegistryError("INVALID_PROMPT_BUDGET")

    spec = PROMPT_REGISTRY.get((prompt_version, output_schema_id))
    if spec is None:
        raise PromptRegistryError("UNKNOWN_PROMPT_SPEC")

    if not isinstance(role_id, str) or role_id not in spec.allowed_roles:
        raise PromptRegistryError("PROMPT_ROLE_NOT_ALLOWED")

    if task_class != spec.task_class:
        raise PromptRegistryError("PROMPT_TASK_CLASS_MISMATCH")

    if not isinstance(instruction, str):
        raise PromptRegistryError("PROMPT_INSTRUCTION_NOT_ALLOWED")

    rendered_user_prompt = _render_user_prompt(spec, instruction)

    class_limit = TASK_CONTEXT_LIMITS.get(task_class)
    if class_limit is None or input_budget + output_budget > class_limit:
        raise PromptRegistryError("TOKEN_BUDGET_EXCEEDED")

    local_prompt = build_qwen_chat_prompt(spec.system_prompt, rendered_user_prompt)
    response_schema = spec.response_model.model_json_schema()
    schema_hash = canonical_sha256(response_schema)
    input_hash = canonical_sha256({
        "role_id": role_id,
        "instruction": instruction,
        "prompt_version": spec.prompt_version,
        "output_schema_id": spec.output_schema_id,
        "schema_hash": schema_hash,
        "task_class": spec.task_class,
        "system_prompt": spec.system_prompt,
        "user_prompt": rendered_user_prompt,
        "local_prompt": local_prompt,
        "input_budget": input_budget,
        "output_budget": output_budget,
        "context_refs": [],
    })

    return RenderedPrompt(
        prompt_version=spec.prompt_version,
        output_schema_id=spec.output_schema_id,
        schema_name=spec.schema_name,
        schema_hash=schema_hash,
        role_id=role_id,
        task_class=spec.task_class,
        system_prompt=spec.system_prompt,
        user_prompt=rendered_user_prompt,
        local_prompt=local_prompt,
        response_model=spec.response_model,
        response_schema=response_schema,
        input_hash=input_hash,
        cache_eligible=spec.cache_eligible,
    )


def render_from_eligible_request(item: Mapping[str, Any]) -> RenderedPrompt:
    if not isinstance(item, Mapping):
        raise PromptRegistryError("INVALID_ELIGIBLE_REQUEST")

    return render_trusted_prompt(
        role_id=item.get("role_id"),
        instruction=item.get("instruction"),
        prompt_version=item.get("prompt_version"),
        output_schema_id=item.get("output_schema_id"),
        task_class=item.get("task_class"),
        input_budget=item.get("input_budget"),
        output_budget=item.get("output_budget"),
        context_refs=item.get("context_refs"),
    )