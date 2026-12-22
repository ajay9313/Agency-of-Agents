from dataclasses import dataclass
import json
import os
import re
import time
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from backend.llm_gateway.token_budget import (
    TokenBudget,
    estimate_local_input_tokens,
)


SUPPORTED_ONLINE_PROVIDERS = frozenset({
    "GROQ",
    "GEMINI",
    "OPENROUTER",
    "CLOUDFLARE",
})

_PINNED_ORIGINS = {
    "GROQ": ("api.groq.com", "/openai/v1"),
    "GEMINI": ("generativelanguage.googleapis.com", "/v1beta"),
    "OPENROUTER": ("openrouter.ai", "/api/v1"),
    "CLOUDFLARE": ("api.cloudflare.com", "/client/v4/accounts/"),
}

_MODEL_NAME_RE = {
    "GROQ": re.compile(r"^[A-Za-z0-9._:/-]{2,128}$"),
    "GEMINI": re.compile(r"^[A-Za-z0-9._-]{2,128}$"),
    "OPENROUTER": re.compile(r"^[A-Za-z0-9._:/-]{2,160}$"),
    "CLOUDFLARE": re.compile(r"^@[a-z0-9-]+/[a-z0-9._-]+/[a-z0-9._-]+$"),
}

_CRED_REF_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,99}$")
_CF_BASE_PATH_RE = re.compile(r"^/client/v4/accounts/([a-f0-9]{32})/ai/run/?$")
_DURATION_PART_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")


class ProviderCallError(RuntimeError):
    """Sanitized online provider error with consumption-uncertainty metadata."""

    def __init__(
        self,
        code: str,
        provider: str,
        *,
        retryable: bool = False,
        uncertain_consumption: bool = False,
        http_status: int | None = None,
        retry_after_seconds: int | None = None,
        rate_limit_headers: dict[str, Any] | None = None,
    ):
        super().__init__(code)
        self.code = code
        self.provider = provider
        self.retryable = retryable
        self.uncertain_consumption = uncertain_consumption
        self.http_status = http_status
        self.retry_after_seconds = retry_after_seconds
        self.rate_limit_headers = rate_limit_headers or {}


@dataclass(frozen=True)
class OnlineProviderConfig:
    provider_id: str
    base_url: str
    model_name: str
    model_version: str
    credential_ref: str
    privacy_policy: Mapping[str, Any]
    free_policy: Mapping[str, Any]
    external_processing_authorized: bool
    context_limit: int
    output_limit: int
    timeout_seconds: float = 60.0


def _validate_policy_and_url(config: OnlineProviderConfig) -> tuple[str, str]:
    pid = config.provider_id
    if pid not in SUPPORTED_ONLINE_PROVIDERS:
        raise ProviderCallError("UNSUPPORTED_ONLINE_PROVIDER", str(pid))

    if config.external_processing_authorized is not True:
        raise ProviderCallError("EXTERNAL_PROCESSING_NOT_AUTHORIZED", pid)

    if config.privacy_policy.get("external_processing_allowed") is not True:
        raise ProviderCallError("EXTERNAL_PROCESSING_NOT_AUTHORIZED", pid)

    if config.free_policy.get("no_automatic_paid_usage") is not True:
        raise ProviderCallError("FREE_ONLY_ENFORCEMENT_NOT_VERIFIED", pid)

    if not isinstance(config.model_name, str) or not _MODEL_NAME_RE[pid].fullmatch(config.model_name):
        raise ProviderCallError("INVALID_ONLINE_MODEL_NAME", pid)

    if pid == "OPENROUTER" and not config.model_name.endswith(":free"):
        raise ProviderCallError("OPENROUTER_NON_FREE_MODEL_BLOCKED", pid)

    if not isinstance(config.model_version, str) or not config.model_version.strip():
        raise ProviderCallError("INVALID_ONLINE_MODEL_VERSION", pid)

    if not isinstance(config.credential_ref, str) or not _CRED_REF_RE.fullmatch(config.credential_ref):
        raise ProviderCallError("INVALID_CREDENTIAL_REF", pid)

    if (
        type(config.context_limit) is not int
        or type(config.output_limit) is not int
        or config.context_limit < 1
        or config.output_limit < 1
    ):
        raise ProviderCallError("INVALID_MODEL_LIMITS", pid)

    if not isinstance(config.timeout_seconds, (int, float)) or not (1.0 <= float(config.timeout_seconds) <= 600.0):
        raise ProviderCallError("INVALID_PROVIDER_TIMEOUT", pid)

    parts = urlsplit(config.base_url or "")
    expected_host, expected_prefix = _PINNED_ORIGINS[pid]
    normalized_path = parts.path.rstrip("/")

    if (
        parts.scheme != "https"
        or parts.hostname != expected_host
        or parts.port not in (None, 443)
        or parts.username is not None
        or parts.password is not None
        or parts.query != ""
        or parts.fragment != ""
        or ".." in normalized_path
    ):
        raise ProviderCallError("INVALID_ONLINE_PROVIDER_URL", pid)

    if pid == "CLOUDFLARE":
        if not _CF_BASE_PATH_RE.fullmatch(normalized_path):
            raise ProviderCallError("INVALID_ONLINE_PROVIDER_URL", pid)
        request_path = f"{normalized_path}/{config.model_name}"
    elif pid == "GEMINI":
        if normalized_path != expected_prefix:
            raise ProviderCallError("INVALID_ONLINE_PROVIDER_URL", pid)
        request_path = f"{normalized_path}/models/{config.model_name}:generateContent"
    else:
        if normalized_path != expected_prefix:
            raise ProviderCallError("INVALID_ONLINE_PROVIDER_URL", pid)
        request_path = f"{normalized_path}/chat/completions"

    return f"https://{expected_host}", request_path


def _load_credential(
    provider_id: str,
    credential_ref: str,
    secret_loader: Callable[[str], str | None] | None,
) -> str:
    loader = secret_loader if secret_loader is not None else os.environ.get
    secret = loader(credential_ref)
    if not isinstance(secret, str):
        raise ProviderCallError("PROVIDER_CREDENTIAL_MISSING", provider_id)
    cleaned = secret.strip()
    if len(cleaned) < 8 or any(ch.isspace() for ch in cleaned):
        raise ProviderCallError("PROVIDER_CREDENTIAL_INVALID", provider_id)
    return cleaned


def _validate_online_budget(
    system_prompt: str,
    user_prompt: str,
    input_budget: int,
    output_budget: int,
    context_limit: int,
    output_limit: int,
    provider_id: str,
) -> TokenBudget:
    for value in (input_budget, output_budget, context_limit, output_limit):
        if type(value) is not int or value < 1:
            raise ProviderCallError("INVALID_TOKEN_BUDGET", provider_id)

    if output_budget > output_limit:
        raise ProviderCallError("MODEL_OUTPUT_LIMIT_EXCEEDED", provider_id)

    if input_budget + output_budget > context_limit:
        raise ProviderCallError("MODEL_CONTEXT_LIMIT_EXCEEDED", provider_id)

    if not isinstance(system_prompt, str) or not isinstance(user_prompt, str) or not user_prompt.strip():
        raise ProviderCallError("INVALID_PROMPT", provider_id)

    combined = f"{system_prompt}\n{user_prompt}" if system_prompt.strip() else user_prompt
    estimated_input = estimate_local_input_tokens(combined)

    if estimated_input > input_budget:
        raise ProviderCallError("INPUT_TOKEN_BUDGET_EXCEEDED", provider_id)

    return TokenBudget(
        estimated_input_tokens=estimated_input,
        input_budget=input_budget,
        max_output_tokens=output_budget,
        context_limit=context_limit,
    )


def parse_provider_duration_seconds(raw_value: str | None) -> int | None:
    if not isinstance(raw_value, str):
        return None
    text = raw_value.strip().lower()
    if not text:
        return None
    if re.fullmatch(r"\d+", text):
        val = int(text)
        return val if 0 <= val <= 604800 else None

    total = 0.0
    pos = 0
    for match in _DURATION_PART_RE.finditer(text):
        if match.start() != pos:
            return None
        amount = float(match.group(1))
        unit = match.group(2)
        if unit == "h":
            total += amount * 3600.0
        elif unit == "m":
            total += amount * 60.0
        elif unit == "s":
            total += amount
        elif unit == "ms":
            total += amount / 1000.0
        pos = match.end()

    if pos != len(text):
        return None
    rounded = int(total) if total.is_integer() else int(total) + 1
    return rounded if 0 <= rounded <= 604800 else None


def _extract_rate_limit_headers(headers: httpx.Headers) -> tuple[int | None, dict[str, Any]]:
    retry_after = parse_provider_duration_seconds(headers.get("retry-after"))
    meta: dict[str, Any] = {}
    for key in (
        "x-ratelimit-limit-requests",
        "x-ratelimit-remaining-requests",
        "x-ratelimit-reset-requests",
        "x-ratelimit-limit-tokens",
        "x-ratelimit-remaining-tokens",
        "x-ratelimit-reset-tokens",
    ):
        value = headers.get(key)
        if value is not None and len(value) <= 64:
            meta[key] = value
    if retry_after is not None:
        meta["retry_after_seconds"] = retry_after
    return retry_after, meta


def _build_request_spec(
    config: OnlineProviderConfig,
    api_key: str,
    system_prompt: str,
    user_prompt: str,
    response_schema: dict[str, Any],
    schema_name: str,
    output_budget: int,
) -> tuple[dict[str, str], dict[str, Any]]:
    pid = config.provider_id
    messages: list[dict[str, str]] = []
    if system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": user_prompt})

    if pid == "GROQ":
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        body = {
            "model": config.model_name,
            "messages": messages,
            "max_completion_tokens": output_budget,
            "temperature": 0,
            "stream": False,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": True,
                    "schema": response_schema,
                },
            },
        }
        return headers, body

    if pid == "OPENROUTER":
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        body = {
            "model": config.model_name,
            "messages": messages,
            "max_completion_tokens": output_budget,
            "temperature": 0,
            "stream": False,
            "provider": {
                "allow_fallbacks": False,
                "max_price": {"prompt": 0, "completion": 0},
                "data_collection": "deny",
            },
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": True,
                    "schema": response_schema,
                },
            },
        }
        return headers, body

    if pid == "GEMINI":
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": user_prompt}],
                }
            ],
            "generationConfig": {
                "temperature": 0,
                "maxOutputTokens": output_budget,
                "responseMimeType": "application/json",
                "responseJsonSchema": response_schema,
            },
        }
        if system_prompt.strip():
            body["systemInstruction"] = {
                "parts": [{"text": system_prompt}],
            }
        return headers, body

    # CLOUDFLARE Workers AI
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    body = {
        "messages": messages,
        "max_tokens": output_budget,
        "temperature": 0,
        "stream": False,
        "response_format": {
            "type": "json_schema",
            "json_schema": response_schema,
        },
    }
    return headers, body


def _require_nonneg_int(value: Any, provider_id: str, code: str) -> int:
    if type(value) is not int or value < 0:
        raise ProviderCallError(code, provider_id, uncertain_consumption=True)
    return value


def _parse_provider_response(
    provider_id: str,
    payload: Any,
    response_model: type[BaseModel],
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ProviderCallError(
            "INFERENCE_RESULT_INVALID",
            provider_id,
            uncertain_consumption=True,
        )

    if provider_id in ("GROQ", "OPENROUTER"):
        choices = payload.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise ProviderCallError("INFERENCE_RESULT_INVALID", provider_id, uncertain_consumption=True)

        choice = choices[0]
        if choice.get("finish_reason") != "stop":
            raise ProviderCallError("INFERENCE_RESULT_INVALID", provider_id, uncertain_consumption=True)

        message = choice.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise ProviderCallError("INFERENCE_RESULT_INVALID", provider_id, uncertain_consumption=True)

        usage_obj = payload.get("usage")
        if not isinstance(usage_obj, dict):
            raise ProviderCallError("USAGE_METADATA_MISSING", provider_id, uncertain_consumption=True)

        if provider_id == "OPENROUTER" and "cost" in usage_obj and usage_obj["cost"] is not None:
            cost = usage_obj["cost"]
            if isinstance(cost, bool) or not isinstance(cost, (int, float)) or float(cost) > 0.0:
                raise ProviderCallError(
                    "UNEXPECTED_PAID_USAGE",
                    provider_id,
                    uncertain_consumption=True,
                )

        input_tokens = _require_nonneg_int(usage_obj.get("prompt_tokens"), provider_id, "USAGE_METADATA_MISSING")
        output_tokens = _require_nonneg_int(usage_obj.get("completion_tokens"), provider_id, "USAGE_METADATA_MISSING")
        raw_content = message["content"]
        try:
            validated = response_model.model_validate_json(raw_content)
        except Exception as exc:
            raise ProviderCallError(
                "INFERENCE_RESULT_INVALID",
                provider_id,
                uncertain_consumption=True,
            ) from exc

    elif provider_id == "GEMINI":
        candidates = payload.get("candidates")
        if not isinstance(candidates, list) or len(candidates) != 1 or not isinstance(candidates[0], dict):
            raise ProviderCallError("INFERENCE_RESULT_INVALID", provider_id, uncertain_consumption=True)

        candidate = candidates[0]
        if candidate.get("finishReason") != "STOP":
            raise ProviderCallError("INFERENCE_RESULT_INVALID", provider_id, uncertain_consumption=True)

        parts = candidate.get("content", {}).get("parts")
        if not isinstance(parts, list):
            raise ProviderCallError("INFERENCE_RESULT_INVALID", provider_id, uncertain_consumption=True)

        text_chunks = [
            part["text"]
            for part in parts
            if isinstance(part, dict) and not part.get("thought") and isinstance(part.get("text"), str)
        ]
        if not text_chunks:
            raise ProviderCallError("INFERENCE_RESULT_INVALID", provider_id, uncertain_consumption=True)

        usage_obj = payload.get("usageMetadata")
        if not isinstance(usage_obj, dict):
            raise ProviderCallError("USAGE_METADATA_MISSING", provider_id, uncertain_consumption=True)

        input_tokens = _require_nonneg_int(usage_obj.get("promptTokenCount"), provider_id, "USAGE_METADATA_MISSING")
        base_output = _require_nonneg_int(usage_obj.get("candidatesTokenCount"), provider_id, "USAGE_METADATA_MISSING")
        thought_tokens = usage_obj.get("thoughtsTokenCount", 0)
        if thought_tokens is None:
            thought_tokens = 0
        output_tokens = base_output + _require_nonneg_int(thought_tokens, provider_id, "USAGE_METADATA_MISSING")

        try:
            validated = response_model.model_validate_json("".join(text_chunks))
        except Exception as exc:
            raise ProviderCallError(
                "INFERENCE_RESULT_INVALID",
                provider_id,
                uncertain_consumption=True,
            ) from exc

    else:
        # CLOUDFLARE Workers AI
        if payload.get("success") is not True:
            raise ProviderCallError("INFERENCE_RESULT_INVALID", provider_id, uncertain_consumption=True)

        result_obj = payload.get("result")
        if not isinstance(result_obj, dict) or "response" not in result_obj:
            raise ProviderCallError("INFERENCE_RESULT_INVALID", provider_id, uncertain_consumption=True)

        usage_obj = result_obj.get("usage")
        if not isinstance(usage_obj, dict):
            raise ProviderCallError("USAGE_METADATA_MISSING", provider_id, uncertain_consumption=True)

        input_tokens = _require_nonneg_int(usage_obj.get("prompt_tokens"), provider_id, "USAGE_METADATA_MISSING")
        output_tokens = _require_nonneg_int(usage_obj.get("completion_tokens"), provider_id, "USAGE_METADATA_MISSING")

        raw_response = result_obj["response"]
        try:
            if isinstance(raw_response, dict):
                validated = response_model.model_validate(raw_response)
            elif isinstance(raw_response, str):
                validated = response_model.model_validate_json(raw_response)
            else:
                raise ValueError("INVALID_RESPONSE_TYPE")
        except Exception as exc:
            raise ProviderCallError(
                "INFERENCE_RESULT_INVALID",
                provider_id,
                uncertain_consumption=True,
            ) from exc

    usage = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "is_estimated": False,
    }
    return validated.model_dump(mode="json"), usage


def generate_online_json(
    config: OnlineProviderConfig,
    system_prompt: str,
    user_prompt: str,
    response_model: type[BaseModel],
    schema_name: str,
    input_budget: int,
    output_budget: int,
    *,
    transport: httpx.BaseTransport | None = None,
    secret_loader: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    if not isinstance(schema_name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", schema_name):
        raise ProviderCallError("INVALID_SCHEMA_NAME", config.provider_id)

    origin, request_path = _validate_policy_and_url(config)
    budget = _validate_online_budget(
        system_prompt,
        user_prompt,
        input_budget,
        output_budget,
        config.context_limit,
        config.output_limit,
        config.provider_id,
    )
    api_key = _load_credential(config.provider_id, config.credential_ref, secret_loader)

    headers, body = _build_request_spec(
        config=config,
        api_key=api_key,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_schema=response_model.model_json_schema(),
        schema_name=schema_name,
        output_budget=budget.max_output_tokens,
    )

    started = time.perf_counter()
    try:
        with httpx.Client(
            base_url=origin,
            timeout=httpx.Timeout(float(config.timeout_seconds), connect=5.0),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        ) as client:
            response = client.post(request_path, headers=headers, json=body)
    except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
        raise ProviderCallError(
            "INFERENCE_TRANSPORT_ERROR",
            config.provider_id,
            retryable=True,
            uncertain_consumption=False,
        ) from exc
    except (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout) as exc:
        raise ProviderCallError(
            "INFERENCE_TIMEOUT",
            config.provider_id,
            retryable=False,
            uncertain_consumption=True,
        ) from exc
    except httpx.HTTPError as exc:
        raise ProviderCallError(
            "INFERENCE_TRANSPORT_ERROR",
            config.provider_id,
            retryable=False,
            uncertain_consumption=True,
        ) from exc

    duration_ms = round((time.perf_counter() - started) * 1000)
    retry_after, rate_headers = _extract_rate_limit_headers(response.headers)

    if response.status_code == 429:
        raise ProviderCallError(
            "PROVIDER_RATE_LIMITED_429",
            config.provider_id,
            retryable=True,
            uncertain_consumption=True,
            http_status=429,
            retry_after_seconds=retry_after,
            rate_limit_headers=rate_headers,
        )

    if response.status_code in (401, 403):
        raise ProviderCallError(
            "PROVIDER_AUTH_FAILED",
            config.provider_id,
            retryable=False,
            uncertain_consumption=False,
            http_status=response.status_code,
            rate_limit_headers=rate_headers,
        )

    if 300 <= response.status_code < 400:
        raise ProviderCallError(
            "PROVIDER_REDIRECT_BLOCKED",
            config.provider_id,
            retryable=False,
            uncertain_consumption=True,
            http_status=response.status_code,
        )

    if response.status_code >= 500:
        raise ProviderCallError(
            "PROVIDER_SERVER_ERROR",
            config.provider_id,
            retryable=False,
            uncertain_consumption=True,
            http_status=response.status_code,
            rate_limit_headers=rate_headers,
        )

    if response.status_code != 200:
        raise ProviderCallError(
            "INFERENCE_RESULT_INVALID",
            config.provider_id,
            retryable=False,
            uncertain_consumption=True,
            http_status=response.status_code,
            rate_limit_headers=rate_headers,
        )

    try:
        payload = response.json()
    except json.JSONDecodeError as exc:
        raise ProviderCallError(
            "INFERENCE_RESULT_INVALID",
            config.provider_id,
            retryable=False,
            uncertain_consumption=True,
            http_status=200,
        ) from exc

    output, usage = _parse_provider_response(config.provider_id, payload, response_model)
    usage_over_estimate = (
        usage["input_tokens"] > budget.estimated_input_tokens
        or usage["output_tokens"] > budget.max_output_tokens
    )

    return {
        "provider": config.provider_id,
        "model": config.model_name,
        "model_version": config.model_version,
        "output": output,
        "usage": usage,
        "estimated_input_tokens": budget.estimated_input_tokens,
        "usage_over_estimate": usage_over_estimate,
        "duration_ms": duration_ms,
        "rate_limit_headers": rate_headers,
    }