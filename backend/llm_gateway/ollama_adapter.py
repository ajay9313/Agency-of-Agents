import json
import re

import httpx


OLLAMA_URL = "http://127.0.0.1:11434"
LOCAL_MODEL = "qwen3:4b-instruct-2507-q4_K_M"


def discover_local_model(transport=None):
    with httpx.Client(
        base_url=OLLAMA_URL,
        timeout=15.0,
        follow_redirects=False,
        trust_env=False,
        transport=transport
    ) as client:

        response = client.get("/api/tags")
        response.raise_for_status()

        models = response.json()["models"]

        matches = [
            model for model in models
            if model["name"] == LOCAL_MODEL
        ]

        if len(matches) != 1:
            raise ValueError("LOCAL_MODEL_NOT_FOUND")

        model = matches[0]

        digest = model["digest"].removeprefix("sha256:")

        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("INVALID_MODEL_VERSION")

        if (
            model.get("size", 0) <= 0
            or model.get("details", {}).get("format") != "gguf"
        ):
            raise ValueError("LOCAL_MODEL_NOT_VERIFIED")

        response = client.post(
            "/api/show",
            json={"model": LOCAL_MODEL}
        )

        response.raise_for_status()
        details = response.json()

        if details.get("remote_model") or details.get("remote_host"):
            raise ValueError("REMOTE_MODEL_NOT_ALLOWED")

        model_info = details["model_info"]
        architecture = model_info["general.architecture"]

        context_length = model_info.get(
            architecture + ".context_length"
        )

        if (
            type(context_length) is not int
            or context_length < 2048
        ):
            raise ValueError("INVALID_MODEL_CONTEXT_LIMIT")

        capabilities = details.get("capabilities", [])

        if "completion" not in capabilities:
            raise ValueError("MODEL_COMPLETION_NOT_SUPPORTED")

        return {
            "provider": "OLLAMA",
            "model_name": LOCAL_MODEL,
            "model_version": digest,
            "architecture": architecture,
            "model_context_limit": context_length,
            "configured_context_limit": min(context_length, 4096),
            "configured_output_limit": 1024,
            "capabilities": capabilities,
            "local_only": True
        }


if __name__ == "__main__":
    print(json.dumps(discover_local_model(), indent=2))
