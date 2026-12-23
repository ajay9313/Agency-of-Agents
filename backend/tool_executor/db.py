from dataclasses import dataclass
import os
import re
from typing import Any, Mapping, Protocol
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb


_UPPER_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,80}$")


class ToolExecutorDBError(RuntimeError):
    """Sanitized PostgreSQL error raised by the tool executor DB client."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ToolDBConfig:
    host: str
    port: int
    dbname: str
    user: str
    password: str
    connect_timeout: int = 5
    lock_timeout_ms: int = 5000
    statement_timeout_ms: int = 15000

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "ToolDBConfig":
        env = os.environ if environ is None else environ
        password = env.get("AGENCY_TOOL_DB_PASSWORD", "")
        if not password:
            raise ToolExecutorDBError("TOOL_DB_CONFIG_MISSING")

        raw_port = env.get("AGENCY_TOOL_DB_PORT", "5432").strip()
        try:
            port = int(raw_port)
        except ValueError:
            raise ToolExecutorDBError("TOOL_DB_CONFIG_INVALID") from None
        if port < 1 or port > 65535:
            raise ToolExecutorDBError("TOOL_DB_CONFIG_INVALID")

        return cls(
            host=env.get("AGENCY_TOOL_DB_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=port,
            dbname=env.get("AGENCY_TOOL_DB_NAME", "agency_db").strip() or "agency_db",
            user=env.get("AGENCY_TOOL_DB_USER", "agency_tool_executor").strip() or "agency_tool_executor",
            password=password,
        )


def sanitize_db_error(exc: Exception) -> ToolExecutorDBError:
    if isinstance(exc, ToolExecutorDBError):
        return exc
    if isinstance(exc, psycopg.errors.RaiseException):
        diag = getattr(exc, "diag", None)
        primary = getattr(diag, "message_primary", None) if diag is not None else None
        candidate = (primary or "").strip()
        if not candidate:
            first_line = str(exc).splitlines()[0].strip() if str(exc) else ""
            candidate = first_line
        if _UPPER_CODE_RE.fullmatch(candidate):
            return ToolExecutorDBError(candidate)
        return ToolExecutorDBError("TOOL_DB_REJECTED")
    if isinstance(exc, psycopg.errors.InsufficientPrivilege):
        return ToolExecutorDBError("TOOL_DB_INSUFFICIENT_PRIVILEGE")
    if isinstance(exc, psycopg.OperationalError):
        return ToolExecutorDBError("TOOL_DB_UNAVAILABLE")
    return ToolExecutorDBError("TOOL_DB_ERROR")


class ToolExecutorDBProtocol(Protocol):
    def list_role_tool_policies(self, role_code: str | None = None) -> list[dict[str, Any]]: ...

    def begin_tool_operation(
        self,
        *,
        project_id: UUID,
        task_id: UUID,
        execution_id: UUID,
        lease_epoch: int,
        role_code: str,
        agent_execution_id: str,
        tool_code: str,
        operation_key: str,
        target_ref: str,
        input_hash: str,
        approval_ref: str | None = None,
    ) -> dict[str, Any]: ...

    def complete_tool_operation(
        self,
        *,
        operation_id: UUID,
        execution_id: UUID,
        lease_epoch: int,
        outcome: str,
        result_ref: str | None = None,
        evidence: dict[str, Any] | None = None,
        error_code: str | None = None,
    ) -> dict[str, Any]: ...


class ToolExecutorDBClient:
    """Least-privilege PostgreSQL client calling Migration 048 functions."""

    def __init__(self, config: ToolDBConfig):
        self._config = config

    def _connect(self):
        opts = (
            f"-c lock_timeout={self._config.lock_timeout_ms} "
            f"-c statement_timeout={self._config.statement_timeout_ms}"
        )
        return psycopg.connect(
            host=self._config.host,
            port=self._config.port,
            dbname=self._config.dbname,
            user=self._config.user,
            password=self._config.password,
            connect_timeout=self._config.connect_timeout,
            options=opts,
        )

    def list_role_tool_policies(self, role_code: str | None = None) -> list[dict[str, Any]]:
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT agents.list_role_tool_policies(%s::text);", (role_code,))
                    row = cur.fetchone()
                    if not row or not isinstance(row[0], list):
                        return []
                    return row[0]
        except Exception as exc:
            raise sanitize_db_error(exc) from None

    def begin_tool_operation(
        self,
        *,
        project_id: UUID,
        task_id: UUID,
        execution_id: UUID,
        lease_epoch: int,
        role_code: str,
        agent_execution_id: str,
        tool_code: str,
        operation_key: str,
        target_ref: str,
        input_hash: str,
        approval_ref: str | None = None,
    ) -> dict[str, Any]:
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT execution.begin_tool_operation(
                            %s::uuid,
                            %s::uuid,
                            %s::uuid,
                            %s::bigint,
                            %s::text,
                            %s::text,
                            %s::text,
                            %s::text,
                            %s::text,
                            %s::text,
                            %s::text
                        );
                        """,
                        (
                            str(project_id),
                            str(task_id),
                            str(execution_id),
                            lease_epoch,
                            role_code,
                            agent_execution_id,
                            tool_code,
                            operation_key,
                            target_ref,
                            input_hash,
                            approval_ref,
                        ),
                    )
                    row = cur.fetchone()
                conn.commit()
                if not row or not isinstance(row[0], dict):
                    raise ToolExecutorDBError("TOOL_DB_EMPTY_RESPONSE")
                return row[0]
        except Exception as exc:
            raise sanitize_db_error(exc) from None

    def complete_tool_operation(
        self,
        *,
        operation_id: UUID,
        execution_id: UUID,
        lease_epoch: int,
        outcome: str,
        result_ref: str | None = None,
        evidence: dict[str, Any] | None = None,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT execution.complete_tool_operation(
                            %s::uuid,
                            %s::uuid,
                            %s::bigint,
                            %s::text,
                            %s::text,
                            %s::jsonb,
                            %s::text
                        );
                        """,
                        (
                            str(operation_id),
                            str(execution_id),
                            lease_epoch,
                            outcome,
                            result_ref,
                            Jsonb(evidence or {}),
                            error_code,
                        ),
                    )
                    row = cur.fetchone()
                conn.commit()
                if not row or not isinstance(row[0], dict):
                    raise ToolExecutorDBError("TOOL_DB_EMPTY_RESPONSE")
                return row[0]
        except Exception as exc:
            raise sanitize_db_error(exc) from None