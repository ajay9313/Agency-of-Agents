from dataclasses import dataclass
import hmac
import os
import re
from typing import Callable


_ROLE_RE = re.compile(r"^[A-Z][A-Z0-9-]{0,49}$")
_EXEC_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_BEARER_PREFIX = "Bearer "
_MIN_CRED_LEN = 32
_MAX_CRED_LEN = 256


class GatewayAuthError(RuntimeError):
    """Sanitized HTTP authentication/authorization error."""

    def __init__(self, code: str, status_code: int):
        super().__init__(code)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class AuthenticatedCaller:
    role_id: str
    agent_execution_id: str


def role_cred_env_name(role_id: str) -> str:
    if not isinstance(role_id, str) or not _ROLE_RE.fullmatch(role_id):
        raise GatewayAuthError("GATEWAY_AUTH_FAILED", 401)
    return f"AGENCY_GW_CRED_{role_id.replace('-', '_')}"


def authenticate_agent_request(
    authorization_header: str | None,
    role_header: str | None,
    execution_id_header: str | None,
    *,
    secret_loader: Callable[[str], str | None] | None = None,
) -> AuthenticatedCaller:
    if (
        not isinstance(role_header, str)
        or not _ROLE_RE.fullmatch(role_header)
        or not isinstance(authorization_header, str)
        or not authorization_header.startswith(_BEARER_PREFIX)
        or len(authorization_header) > len(_BEARER_PREFIX) + _MAX_CRED_LEN
    ):
        raise GatewayAuthError("GATEWAY_AUTH_FAILED", 401)

    provided = authorization_header[len(_BEARER_PREFIX):]
    if (
        len(provided) < _MIN_CRED_LEN
        or len(provided) > _MAX_CRED_LEN
        or any(ch.isspace() for ch in provided)
    ):
        raise GatewayAuthError("GATEWAY_AUTH_FAILED", 401)

    loader = secret_loader if secret_loader is not None else os.environ.get
    expected = loader(role_cred_env_name(role_header))
    if (
        not isinstance(expected, str)
        or len(expected) < _MIN_CRED_LEN
        or len(expected) > _MAX_CRED_LEN
        or any(ch.isspace() for ch in expected)
    ):
        raise GatewayAuthError("GATEWAY_AUTH_FAILED", 401)

    if not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        raise GatewayAuthError("GATEWAY_AUTH_FAILED", 401)

    if not isinstance(execution_id_header, str) or not _EXEC_ID_RE.fullmatch(execution_id_header):
        raise GatewayAuthError("INVALID_AGENT_EXECUTION_ID", 400)

    return AuthenticatedCaller(
        role_id=role_header,
        agent_execution_id=execution_id_header,
    )


def verify_caller_matches_role(caller: AuthenticatedCaller, requested_role_id: str) -> None:
    if caller.role_id != requested_role_id:
        raise GatewayAuthError("ROLE_MISMATCH", 403)