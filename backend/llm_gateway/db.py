from dataclasses import dataclass
from datetime import datetime
import os
import re
from typing import Any, Callable, Mapping
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb


REQUIRED_GATEWAY_DB_ROLE = "agency_llm_gateway"
_ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SAFE_ERROR_CODE_RE = re.compile(r"^([A-Z][A-Z0-9_]{2,79})(?:\s*:|$)")
_SAFE_DBNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,63}$")
_CRED_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,99}$")


class GatewayDBError(RuntimeError):
    """Sanitized database error raised by the gateway service layer."""

    def __init__(self, code: str, *, retryable: bool = False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True)
class GatewayDBConfig:
    host: str = "127.0.0.1"
    port: int = 5432
    dbname: str = "agency_db"
    user: str = REQUIRED_GATEWAY_DB_ROLE
    cred_env_name: str = "AGENCY_GATEWAY_DB_PASSWORD"
    connect_timeout: int = 5
    statement_timeout_ms: int = 15000
    lock_timeout_ms: int = 5000

    def __post_init__(self) -> None:
        if self.host not in _ALLOWED_LOOPBACK_HOSTS:
            raise GatewayDBError("INVALID_DB_HOST")
        if type(self.port) is not int or not (1 <= self.port <= 65535):
            raise GatewayDBError("INVALID_DB_PORT")
        if not isinstance(self.dbname, str) or not _SAFE_DBNAME_RE.fullmatch(self.dbname):
            raise GatewayDBError("INVALID_DB_NAME")
        if self.user != REQUIRED_GATEWAY_DB_ROLE:
            raise GatewayDBError("INVALID_DB_ROLE")
        if not isinstance(self.cred_env_name, str) or not _CRED_ENV_RE.fullmatch(self.cred_env_name):
            raise GatewayDBError("INVALID_DB_CRED_ENV")
        if type(self.connect_timeout) is not int or not (1 <= self.connect_timeout <= 30):
            raise GatewayDBError("INVALID_DB_TIMEOUT")
        if type(self.statement_timeout_ms) is not int or not (100 <= self.statement_timeout_ms <= 60000):
            raise GatewayDBError("INVALID_DB_TIMEOUT")
        if type(self.lock_timeout_ms) is not int or not (100 <= self.lock_timeout_ms <= 15000):
            raise GatewayDBError("INVALID_DB_TIMEOUT")


def load_db_config_from_env(environ: Mapping[str, str] | None = None) -> GatewayDBConfig:
    env = os.environ if environ is None else environ
    raw_port = env.get("AGENCY_GATEWAY_DB_PORT", "5432").strip()
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise GatewayDBError("INVALID_DB_PORT") from exc

    return GatewayDBConfig(
        host=env.get("AGENCY_GATEWAY_DB_HOST", "127.0.0.1").strip(),
        port=port,
        dbname=env.get("AGENCY_GATEWAY_DB_NAME", "agency_db").strip(),
        user=env.get("AGENCY_GATEWAY_DB_USER", REQUIRED_GATEWAY_DB_ROLE).strip(),
        cred_env_name=env.get("AGENCY_GATEWAY_DB_CRED_ENV", "AGENCY_GATEWAY_DB_PASSWORD").strip(),
    )


def _sanitize_db_error(exc: psycopg.Error) -> GatewayDBError:
    if isinstance(exc, psycopg.OperationalError):
        return GatewayDBError("DATABASE_UNAVAILABLE", retryable=True)

    diag = getattr(exc, "diag", None)
    primary = getattr(diag, "message_primary", None) if diag is not None else None
    if isinstance(primary, str):
        match = _SAFE_ERROR_CODE_RE.match(primary.strip())
        if match:
            return GatewayDBError(match.group(1), retryable=False)

    return GatewayDBError("DATABASE_ERROR", retryable=False)


class GatewayDB:
    """Short-lived, allowlisted PostgreSQL gateway client for agency_llm_gateway."""

    def __init__(
        self,
        config: GatewayDBConfig | None = None,
        *,
        secret_loader: Callable[[str], str | None] | None = None,
        connect_fn: Callable[..., Any] | None = None,
    ):
        self.config = config if config is not None else load_db_config_from_env()
        self._secret_loader = secret_loader if secret_loader is not None else os.environ.get
        self._connect_fn = connect_fn if connect_fn is not None else psycopg.connect

    def _read_db_cred(self) -> str:
        val = self._secret_loader(self.config.cred_env_name)
        if not isinstance(val, str) or not val:
            raise GatewayDBError("DB_CREDENTIAL_MISSING")
        return val

    def _call_json(self, query: str, params: tuple[Any, ...] = ()) -> dict[str, Any]:
        cred = self._read_db_cred()
        options = (
            f"-c statement_timeout={self.config.statement_timeout_ms} "
            f"-c lock_timeout={self.config.lock_timeout_ms}"
        )
        try:
            with self._connect_fn(
                host=self.config.host,
                port=self.config.port,
                dbname=self.config.dbname,
                user=self.config.user,
                password=cred,
                connect_timeout=self.config.connect_timeout,
                options=options,
            ) as conn:
                with conn.cursor() as cur:
                    cur.execute(query, params)
                    row = cur.fetchone()
        except GatewayDBError:
            raise
        except psycopg.Error as exc:
            raise _sanitize_db_error(exc) from None

        if not row or not isinstance(row[0], dict):
            raise GatewayDBError("INVALID_DB_RESPONSE")
        return row[0]

    def get_gateway_status(self) -> dict[str, Any]:
        return self._call_json("SELECT llm.get_gateway_status();")

    def authorize_request_context(
        self,
        request_payload: Mapping[str, Any],
        authenticated_role: str,
        agent_execution_id: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.authorize_request_context(%s::jsonb, %s::text, %s::text);",
            (Jsonb(dict(request_payload)), authenticated_role, agent_execution_id),
        )

    def create_inference_request(
        self,
        request_payload: Mapping[str, Any],
        authenticated_role: str,
        agent_execution_id: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.create_inference_request(%s::jsonb, %s::text, %s::text);",
            (Jsonb(dict(request_payload)), authenticated_role, agent_execution_id),
        )

    def get_inference_request_status(
        self,
        request_id: UUID | str,
        authenticated_role: str,
        agent_execution_id: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.get_inference_request_status(%s::uuid, %s::text, %s::text);",
            (str(request_id), authenticated_role, agent_execution_id),
        )

    def list_eligible_requests(self, limit: int = 5) -> dict[str, Any]:
        clamped = max(1, min(int(limit), 20))
        return self._call_json(
            "SELECT llm.list_eligible_requests(%s::integer);",
            (clamped,),
        )

    def get_reserved_execution_plan(
        self,
        request_id: UUID | str,
        worker_id: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.get_reserved_execution_plan(%s::uuid, %s::text);",
            (str(request_id), worker_id),
        )

    def reserve_local_inference(
        self,
        request_id: UUID | str,
        worker_id: str,
        estimated_input: int,
        input_hash: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.reserve_local_inference(%s::uuid, %s::text, %s::integer, %s::text);",
            (str(request_id), worker_id, int(estimated_input), input_hash),
        )

    def reserve_online_inference(
        self,
        request_id: UUID | str,
        worker_id: str,
        provider_id: str,
        model_id: UUID | str,
        estimated_input: int,
        input_hash: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.reserve_online_inference(%s::uuid, %s::text, %s::varchar, %s::uuid, %s::integer, %s::text);",
            (str(request_id), worker_id, provider_id, str(model_id), int(estimated_input), input_hash),
        )

    def select_and_reserve_route(
        self,
        request_id: UUID | str,
        worker_id: str,
        estimated_input: int,
        input_hash: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.select_and_reserve_route(%s::uuid, %s::text, %s::integer, %s::text);",
            (str(request_id), worker_id, int(estimated_input), input_hash),
        )

    def prepare_local_cache(
        self,
        request_id: UUID | str,
        worker_id: str,
        cache_key: str | None = None,
        provider_policy_version: int | None = None,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.prepare_local_cache(%s::uuid, %s::text, %s::text, %s::integer);",
            (str(request_id), worker_id, cache_key, provider_policy_version),
        )

    def begin_local_inference(
        self,
        request_id: UUID | str,
        worker_id: str,
        input_hash: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.begin_local_inference(%s::uuid, %s::text, %s::text);",
            (str(request_id), worker_id, input_hash),
        )

    def begin_online_inference(
        self,
        request_id: UUID | str,
        worker_id: str,
        input_hash: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.begin_online_inference(%s::uuid, %s::text, %s::text);",
            (str(request_id), worker_id, input_hash),
        )

    def renew_inference_heartbeat(
        self,
        request_id: UUID | str,
        worker_id: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.renew_inference_heartbeat(%s::uuid, %s::text);",
            (str(request_id), worker_id),
        )

    def complete_local_inference(
        self,
        request_id: UUID | str,
        worker_id: str,
        input_hash: str,
        model_version: str,
        metadata: Mapping[str, Any],
        actual_input: int,
        actual_output: int,
        duration_ms: int,
    ) -> dict[str, Any]:
        return self._call_json(
            (
                "SELECT llm.complete_local_inference("
                "%s::uuid, %s::text, %s::text, %s::text, %s::jsonb, "
                "%s::bigint, %s::bigint, %s::bigint);"
            ),
            (
                str(request_id),
                worker_id,
                input_hash,
                model_version,
                Jsonb(dict(metadata)),
                int(actual_input),
                int(actual_output),
                int(duration_ms),
            ),
        )

    def complete_cached_local_inference(
        self,
        request_id: UUID | str,
        worker_id: str,
        input_hash: str,
        artifact_id: UUID | str,
        verified_hash: str,
        duration_ms: int,
    ) -> dict[str, Any]:
        return self._call_json(
            (
                "SELECT llm.complete_cached_local_inference("
                "%s::uuid, %s::text, %s::text, %s::uuid, %s::text, %s::bigint);"
            ),
            (
                str(request_id),
                worker_id,
                input_hash,
                str(artifact_id),
                verified_hash,
                int(duration_ms),
            ),
        )

    def invalidate_local_cache(
        self,
        request_id: UUID | str,
        worker_id: str,
        artifact_id: UUID | str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.invalidate_local_cache(%s::uuid, %s::text, %s::uuid);",
            (str(request_id), worker_id, str(artifact_id)),
        )

    def complete_online_inference(
        self,
        request_id: UUID | str,
        worker_id: str,
        input_hash: str,
        model_version: str,
        metadata: Mapping[str, Any],
        actual_input: int,
        actual_output: int,
        duration_ms: int,
    ) -> dict[str, Any]:
        return self._call_json(
            (
                "SELECT llm.complete_online_inference("
                "%s::uuid, %s::text, %s::text, %s::text, %s::jsonb, "
                "%s::bigint, %s::bigint, %s::bigint);"
            ),
            (
                str(request_id),
                worker_id,
                input_hash,
                model_version,
                Jsonb(dict(metadata)),
                int(actual_input),
                int(actual_output),
                int(duration_ms),
            ),
        )

    def release_online_reservation_pre_send(
        self,
        request_id: UUID | str,
        worker_id: str,
        input_hash: str,
        reason: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.release_online_reservation_pre_send(%s::uuid, %s::text, %s::text, %s::text);",
            (str(request_id), worker_id, input_hash, reason),
        )

    def mark_inference_reconciling(
        self,
        request_id: UUID | str,
        worker_id: str,
        error_code: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.mark_inference_reconciling(%s::uuid, %s::text, %s::text);",
            (str(request_id), worker_id, error_code),
        )

    def mark_online_inference_reconciling(
        self,
        request_id: UUID | str,
        worker_id: str,
        error_code: str,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.mark_online_inference_reconciling(%s::uuid, %s::text, %s::text);",
            (str(request_id), worker_id, error_code),
        )

    def record_provider_rate_limit_429(
        self,
        request_id: UUID | str,
        worker_id: str,
        window_id: UUID | str,
        retry_after_seconds: int | None = None,
        provider_reset_at: datetime | None = None,
        quota_confirmed_unconsumed: bool = False,
    ) -> dict[str, Any]:
        return self._call_json(
            (
                "SELECT llm.record_provider_rate_limit_429("
                "%s::uuid, %s::text, %s::uuid, %s::integer, %s::timestamptz, %s::boolean);"
            ),
            (
                str(request_id),
                worker_id,
                str(window_id),
                retry_after_seconds,
                provider_reset_at,
                bool(quota_confirmed_unconsumed),
            ),
        )

    def record_circuit_outcome(
        self,
        request_id: UUID | str,
        worker_id: str,
        success: bool,
        error_code: str | None = None,
        security_failure: bool = False,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.record_circuit_outcome(%s::uuid, %s::text, %s::boolean, %s::text, %s::boolean);",
            (str(request_id), worker_id, bool(success), error_code, bool(security_failure)),
        )

    def verify_model_quota_readiness(
        self,
        provider_id: str,
        model_id: UUID | str,
        project_id: UUID | str | None = None,
        as_of: datetime | None = None,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT llm.verify_model_quota_readiness(%s::varchar, %s::uuid, %s::uuid, %s::timestamptz);",
            (provider_id, str(model_id), str(project_id) if project_id is not None else None, as_of),
        )