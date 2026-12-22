import json
import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from backend.llm_gateway.online_adapters import (
    OnlineProviderConfig,
    ProviderCallError,
    generate_online_json,
    parse_provider_duration_seconds,
)


MOCK_LOADER_VAL = "mock-unit-test-credential-value"
CF_ACCOUNT = "a" * 32


class SmokeResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    answer: int


def _loader(ref: str) -> str | None:
    if ref == "MISSING_CRED_ENV":
        return None
    if ref == "BAD_SPACE_CRED_ENV":
        return "bad value"
    return MOCK_LOADER_VAL


def _cfg(
    provider_id: str = "GROQ",
    *,
    base_url: str | None = None,
    model_name: str | None = None,
    external_auth: bool = True,
    privacy_policy: dict | None = None,
    free_policy: dict | None = None,
    credential_ref: str = "TEST_PROVIDER_ENV",
    context_limit: int = 4096,
    output_limit: int = 1024,
) -> OnlineProviderConfig:
    defaults = {
        "GROQ": ("https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
        "GEMINI": ("https://generativelanguage.googleapis.com/v1beta", "gemini-2.5-flash"),
        "OPENROUTER": ("https://openrouter.ai/api/v1", "meta-llama/llama-3.3-70b-instruct:free"),
        "CLOUDFLARE": (
            f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT}/ai/run",
            "@cf/meta/llama-3.1-8b-instruct",
        ),
    }
    def_url, def_model = defaults[provider_id]
    return OnlineProviderConfig(
        provider_id=provider_id,
        base_url=def_url if base_url is None else base_url,
        model_name=def_model if model_name is None else model_name,
        model_version="v1-mock",
        credential_ref=credential_ref,
        privacy_policy={"external_processing_allowed": True} if privacy_policy is None else privacy_policy,
        free_policy={"no_automatic_paid_usage": True} if free_policy is None else free_policy,
        external_processing_authorized=external_auth,
        context_limit=context_limit,
        output_limit=output_limit,
    )


def _fail_if_called(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"Transport must not be called for rejected pre-send request: {request.url}")


def test_parse_provider_duration_seconds():
    assert parse_provider_duration_seconds("120") == 120
    assert parse_provider_duration_seconds("0") == 0
    assert parse_provider_duration_seconds("1m5s") == 65
    assert parse_provider_duration_seconds("1h2m3s") == 3723
    assert parse_provider_duration_seconds("250ms") == 1
    assert parse_provider_duration_seconds("1.5s") == 2
    assert parse_provider_duration_seconds("-5") is None
    assert parse_provider_duration_seconds("abc") is None
    assert parse_provider_duration_seconds("9999999") is None
    assert parse_provider_duration_seconds(None) is None


@pytest.mark.parametrize(
    ("kwargs", "expected_code"),
    [
        ({"external_auth": False}, "EXTERNAL_PROCESSING_NOT_AUTHORIZED"),
        ({"privacy_policy": {}}, "EXTERNAL_PROCESSING_NOT_AUTHORIZED"),
        ({"free_policy": {}}, "FREE_ONLY_ENFORCEMENT_NOT_VERIFIED"),
        ({"provider_id": "OPENROUTER", "model_name": "openai/gpt-4o-mini"}, "OPENROUTER_NON_FREE_MODEL_BLOCKED"),
        ({"base_url": "http://api.groq.com/openai/v1"}, "INVALID_ONLINE_PROVIDER_URL"),
        ({"base_url": "https://evil.example/openai/v1"}, "INVALID_ONLINE_PROVIDER_URL"),
        ({"base_url": "https://api.groq.com/openai/v1?foo=bar"}, "INVALID_ONLINE_PROVIDER_URL"),
        ({"base_url": "https://" + "usr" + ":" + "pwd" + "@api.groq.com/openai/v1"}, "INVALID_ONLINE_PROVIDER_URL"),
        ({"base_url": "https://api.groq.com/openai/v2"}, "INVALID_ONLINE_PROVIDER_URL"),
        ({"provider_id": "CLOUDFLARE", "base_url": "https://api.cloudflare.com/client/v4/accounts/bad/ai/run"}, "INVALID_ONLINE_PROVIDER_URL"),
        ({"credential_ref": "MISSING_CRED_ENV"}, "PROVIDER_CREDENTIAL_MISSING"),
        ({"credential_ref": "BAD_SPACE_CRED_ENV"}, "PROVIDER_CREDENTIAL_INVALID"),
    ],
)
def test_pre_send_policy_url_and_cred_guards(kwargs, expected_code):
    config = _cfg(**kwargs)
    with pytest.raises(ProviderCallError) as exc:
        generate_online_json(
            config,
            "Return JSON.",
            "Compute 17 + 25.",
            SmokeResult,
            "smoke_result",
            512,
            64,
            transport=httpx.MockTransport(_fail_if_called),
            secret_loader=_loader,
        )
    assert exc.value.code == expected_code
    assert exc.value.uncertain_consumption is False


def test_pre_send_budget_guards():
    config = _cfg(output_limit=64)
    with pytest.raises(ProviderCallError) as exc_out:
        generate_online_json(
            config, "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 128,
            transport=httpx.MockTransport(_fail_if_called), secret_loader=_loader,
        )
    assert exc_out.value.code == "MODEL_OUTPUT_LIMIT_EXCEEDED"
    assert exc_out.value.uncertain_consumption is False

    with pytest.raises(ProviderCallError) as exc_in:
        generate_online_json(
            config, "Return JSON.", "X" * 200, SmokeResult, "smoke_result", 100, 64,
            transport=httpx.MockTransport(_fail_if_called), secret_loader=_loader,
        )
    assert exc_in.value.code == "INPUT_TOKEN_BUDGET_EXCEEDED"
    assert exc_in.value.uncertain_consumption is False


def test_groq_success_and_ratelimit_headers():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            headers={
                "x-ratelimit-limit-requests": "1000",
                "x-ratelimit-remaining-requests": "999",
                "x-ratelimit-reset-requests": "1m26.4s",
            },
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": '{"answer": 42}'}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 8},
            },
        )

    res = generate_online_json(
        _cfg("GROQ"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
        transport=httpx.MockTransport(handler), secret_loader=_loader,
    )
    assert captured["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert captured["auth"] == f"Bearer {MOCK_LOADER_VAL}"
    assert captured["body"]["max_completion_tokens"] == 64
    assert captured["body"]["response_format"]["json_schema"]["strict"] is True
    assert res["output"] == {"answer": 42}
    assert res["usage"] == {"input_tokens": 30, "output_tokens": 8, "total_tokens": 38, "is_estimated": False}
    assert res["usage_over_estimate"] is False
    assert res["rate_limit_headers"]["x-ratelimit-remaining-requests"] == "999"


def test_gemini_header_auth_and_thought_tokens():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["key_hdr"] = request.headers.get("x-goog-api-key")
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "candidates": [{
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"thought": True, "text": "thinking..."},
                            {"text": '{"answer": 42}'},
                        ]
                    },
                }],
                "usageMetadata": {
                    "promptTokenCount": 25,
                    "candidatesTokenCount": 7,
                    "thoughtsTokenCount": 5,
                },
            },
        )

    res = generate_online_json(
        _cfg("GEMINI"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
        transport=httpx.MockTransport(handler), secret_loader=_loader,
    )
    assert captured["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    assert "?" not in captured["url"]
    assert captured["key_hdr"] == MOCK_LOADER_VAL
    assert "systemInstruction" in captured["body"]
    assert captured["body"]["generationConfig"]["maxOutputTokens"] == 64
    assert res["output"] == {"answer": 42}
    assert res["usage"] == {"input_tokens": 25, "output_tokens": 12, "total_tokens": 37, "is_estimated": False}


def test_openrouter_zero_cost_enforced_and_paid_rejected():
    captured = {}

    def ok_handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": '{"answer": 42}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 6, "cost": 0},
            },
        )

    res = generate_online_json(
        _cfg("OPENROUTER"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
        transport=httpx.MockTransport(ok_handler), secret_loader=_loader,
    )
    assert captured["body"]["provider"] == {
        "allow_fallbacks": False,
        "max_price": {"prompt": 0, "completion": 0},
        "data_collection": "deny",
    }
    assert res["output"] == {"answer": 42}

    def paid_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": '{"answer": 42}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 6, "cost": 0.001},
            },
        )

    with pytest.raises(ProviderCallError) as exc:
        generate_online_json(
            _cfg("OPENROUTER"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
            transport=httpx.MockTransport(paid_handler), secret_loader=_loader,
        )
    assert exc.value.code == "UNEXPECTED_PAID_USAGE"
    assert exc.value.uncertain_consumption is True


@pytest.mark.parametrize("raw_val", [{"answer": 42}, '{"answer": 42}'])
def test_cloudflare_dict_and_string_responses(raw_val):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "response": raw_val,
                    "usage": {"prompt_tokens": 18, "completion_tokens": 5},
                },
            },
        )

    res = generate_online_json(
        _cfg("CLOUDFLARE"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
        transport=httpx.MockTransport(handler), secret_loader=_loader,
    )
    assert captured["url"] == f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT}/ai/run/@cf/meta/llama-3.1-8b-instruct"
    assert captured["body"]["max_tokens"] == 64
    assert res["output"] == {"answer": 42}
    assert res["usage"]["total_tokens"] == 23


def test_cloudflare_missing_usage_fails_closed():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "result": {"response": {"answer": 42}}})

    with pytest.raises(ProviderCallError) as exc:
        generate_online_json(
            _cfg("CLOUDFLARE"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
            transport=httpx.MockTransport(handler), secret_loader=_loader,
        )
    assert exc.value.code == "USAGE_METADATA_MISSING"
    assert exc.value.uncertain_consumption is True


def test_over_estimate_flagged():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": '{"answer": 42}'}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 8},
            },
        )

    res = generate_online_json(
        _cfg("GROQ"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
        transport=httpx.MockTransport(handler), secret_loader=_loader,
    )
    assert res["usage_over_estimate"] is True


def test_transport_and_http_error_boundaries():
    def conn_err(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("connect timed out")

    with pytest.raises(ProviderCallError) as exc_conn:
        generate_online_json(
            _cfg("GROQ"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
            transport=httpx.MockTransport(conn_err), secret_loader=_loader,
        )
    assert exc_conn.value.code == "INFERENCE_TRANSPORT_ERROR"
    assert exc_conn.value.retryable is True
    assert exc_conn.value.uncertain_consumption is False

    def read_err(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timed out")

    with pytest.raises(ProviderCallError) as exc_read:
        generate_online_json(
            _cfg("GROQ"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
            transport=httpx.MockTransport(read_err), secret_loader=_loader,
        )
    assert exc_read.value.code == "INFERENCE_TIMEOUT"
    assert exc_read.value.uncertain_consumption is True

    def rate_429(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"retry-after": "1m5s", "x-ratelimit-remaining-requests": "0"},
            json={"error": "rate limit"},
        )

    with pytest.raises(ProviderCallError) as exc_429:
        generate_online_json(
            _cfg("GROQ"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
            transport=httpx.MockTransport(rate_429), secret_loader=_loader,
        )
    assert exc_429.value.code == "PROVIDER_RATE_LIMITED_429"
    assert exc_429.value.retry_after_seconds == 65
    assert exc_429.value.uncertain_consumption is True
    assert exc_429.value.rate_limit_headers["x-ratelimit-remaining-requests"] == "0"

    def auth_401(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=MOCK_LOADER_VAL)

    with pytest.raises(ProviderCallError) as exc_401:
        generate_online_json(
            _cfg("GROQ"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
            transport=httpx.MockTransport(auth_401), secret_loader=_loader,
        )
    assert exc_401.value.code == "PROVIDER_AUTH_FAILED"
    assert exc_401.value.uncertain_consumption is False
    assert MOCK_LOADER_VAL not in str(exc_401.value)

    def redirect_302(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://evil.example/"})

    with pytest.raises(ProviderCallError) as exc_302:
        generate_online_json(
            _cfg("GROQ"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
            transport=httpx.MockTransport(redirect_302), secret_loader=_loader,
        )
    assert exc_302.value.code == "PROVIDER_REDIRECT_BLOCKED"
    assert exc_302.value.uncertain_consumption is True

    def srv_503(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    with pytest.raises(ProviderCallError) as exc_503:
        generate_online_json(
            _cfg("GROQ"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
            transport=httpx.MockTransport(srv_503), secret_loader=_loader,
        )
    assert exc_503.value.code == "PROVIDER_SERVER_ERROR"
    assert exc_503.value.uncertain_consumption is True


@pytest.mark.parametrize(
    "body",
    [
        b"not-json",
        json.dumps({
            "choices": [{"finish_reason": "length", "message": {"content": '{"answer": 42}'}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 64},
        }).encode("utf-8"),
        json.dumps({
            "choices": [{"finish_reason": "stop", "message": {"content": '{"answer": "forty-two"}'}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }).encode("utf-8"),
    ],
)
def test_invalid_response_marks_consumption_uncertain(body):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})

    with pytest.raises(ProviderCallError) as exc:
        generate_online_json(
            _cfg("GROQ"), "Return JSON.", "Compute 17 + 25.", SmokeResult, "smoke_result", 512, 64,
            transport=httpx.MockTransport(handler), secret_loader=_loader,
        )
    assert exc.value.code == "INFERENCE_RESULT_INVALID"
    assert exc.value.uncertain_consumption is True