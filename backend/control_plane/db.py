from dataclasses import dataclass
import hashlib
import os
import re
from typing import Any, Mapping
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


_UPPER_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,80}$")


class ControlPlaneDBError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ControlPlaneDBConfig:
    host: str
    port: int
    dbname: str
    user: str
    password: str
    connect_timeout: int = 5
    lock_timeout_ms: int = 5000
    statement_timeout_ms: int = 15000

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "ControlPlaneDBConfig":
        env = os.environ if environ is None else environ
        password = env.get("AGENCY_CONTROL_DB_PASSWORD", "")
        if not password:
            raise ControlPlaneDBError("CONTROL_DB_CONFIG_MISSING")
        raw_port = env.get("AGENCY_CONTROL_DB_PORT", "5432").strip()
        try:
            port = int(raw_port)
        except ValueError:
            raise ControlPlaneDBError("CONTROL_DB_CONFIG_INVALID") from None
        if port < 1 or port > 65535:
            raise ControlPlaneDBError("CONTROL_DB_CONFIG_INVALID")
        return cls(
            host=env.get("AGENCY_CONTROL_DB_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=port,
            dbname=env.get("AGENCY_CONTROL_DB_NAME", "agency_db").strip() or "agency_db",
            user=env.get("AGENCY_CONTROL_DB_USER", "agency_control_plane").strip() or "agency_control_plane",
            password=password,
        )


def sanitize_db_error(exc: Exception) -> ControlPlaneDBError:
    if isinstance(exc, ControlPlaneDBError):
        return exc
    if isinstance(exc, psycopg.errors.RaiseException):
        diag = getattr(exc, "diag", None)
        primary = getattr(diag, "message_primary", None) if diag is not None else None
        candidate = (primary or "").strip()
        if not candidate and str(exc):
            candidate = str(exc).splitlines()[0].strip()
        if _UPPER_CODE_RE.fullmatch(candidate):
            return ControlPlaneDBError(candidate)
        return ControlPlaneDBError("CONTROL_DB_REJECTED")
    if isinstance(exc, psycopg.errors.InsufficientPrivilege):
        return ControlPlaneDBError("CONTROL_DB_INSUFFICIENT_PRIVILEGE")
    if isinstance(exc, psycopg.OperationalError):
        return ControlPlaneDBError("CONTROL_DB_UNAVAILABLE")
    return ControlPlaneDBError("CONTROL_DB_ERROR")


def hash_bearer_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class ControlPlaneDB:
    def __init__(self, config: ControlPlaneDBConfig):
        self._config = config

    def _connect(self):
        return psycopg.connect(
            host=self._config.host,
            port=self._config.port,
            dbname=self._config.dbname,
            user=self._config.user,
            password=self._config.password,
            connect_timeout=self._config.connect_timeout,
            options=(
                f"-c lock_timeout={self._config.lock_timeout_ms} "
                f"-c statement_timeout={self._config.statement_timeout_ms}"
            ),
            row_factory=dict_row,
        )

    def _call_json(self, query: str, params: tuple[Any, ...] = ()) -> dict[str, Any]:
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(query, params)
                    row = cur.fetchone()
                conn.commit()
            if not row:
                return {}
            val = next(iter(row.values()))
            return val if isinstance(val, dict) else {"result": val}
        except Exception as exc:
            raise sanitize_db_error(exc) from None

    def _fetch_all(self, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(query, params)
                    return list(cur.fetchall())
        except Exception as exc:
            raise sanitize_db_error(exc) from None

    def authenticate_token(self, raw_token: str) -> dict[str, Any]:
        token_hash = hash_bearer_token(raw_token)
        return self._call_json("SELECT security.authenticate_operator_session(%s)", (token_hash,))

    def get_health_summary(self) -> dict[str, Any]:
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT enabled FROM execution.dispatch_control WHERE singleton = TRUE")
                    dc = cur.fetchone()
                    cur.execute("SELECT COUNT(*) AS cnt FROM execution.leases WHERE released_at IS NULL")
                    open_leases = cur.fetchone()["cnt"]
                    cur.execute("SELECT COUNT(*) AS cnt FROM approvals.approvals WHERE status = 'PENDING'")
                    pending_approvals = cur.fetchone()["cnt"]
                    cur.execute(
                        "SELECT COUNT(*) AS cnt FROM execution.failed_tasks WHERE status IN ('PENDING_REVIEW', 'UNDER_INVESTIGATION', 'AUTHORIZED')"
                    )
                    open_failures = cur.fetchone()["cnt"]
            return {
                "service": "agency-control-plane",
                "status": "alive",
                "dispatch_enabled": bool(dc["enabled"]) if dc else False,
                "open_leases": int(open_leases),
                "pending_approvals": int(pending_approvals),
                "open_failures": int(open_failures),
            }
        except Exception as exc:
            raise sanitize_db_error(exc) from None

    def get_status(self) -> dict[str, Any]:
        health = self.get_health_summary()
        slots = self._fetch_all(
            "SELECT slot_id, kind, enabled, execution_id, lease_epoch, claimed_at FROM execution.slots ORDER BY slot_id"
        )
        open_leases = self.list_open_executions()
        pending_approvals = self.list_approvals(status="PENDING", limit=50)
        open_failures = self.list_failures(only_open=True, limit=50)
        return {
            **health,
            "slots": slots,
            "leases": open_leases,
            "approvals": pending_approvals,
            "failures": open_failures,
        }

    def set_dispatch_enabled(self, enabled: bool, reason: str, actor_id: UUID) -> dict[str, Any]:
        return self._call_json(
            "SELECT execution.set_dispatch_enabled_admin(%s, %s, %s)",
            (enabled, reason, actor_id),
        )

    def list_approvals(
        self,
        *,
        status: str | None = None,
        project_id: UUID | None = None,
        task_id: UUID | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if status:
            clauses.append("a.status = %s")
            params.append(status)
        if project_id:
            clauses.append("a.project_id = %s")
            params.append(project_id)
        if task_id:
            clauses.append("a.task_id = %s")
            params.append(task_id)
        params.append(max(1, min(limit, 200)))
        sql = f"""
            SELECT
                a.approval_id, a.project_id, a.task_id, a.artifact_id, a.gate_code,
                a.operation_key, a.target_version, a.target_hash, a.requested_by,
                a.reviewer_id, a.status, a.evidence, a.decision_reason,
                a.created_at, a.decided_at, a.expires_at, a.consumed_at,
                t.status::TEXT AS task_status, t.assigned_role_code, t.title AS task_title
            FROM approvals.approvals a
            LEFT JOIN tasks.tasks t ON t.project_id = a.project_id AND t.task_id = a.task_id
            WHERE {' AND '.join(clauses)}
            ORDER BY a.created_at DESC
            LIMIT %s
        """
        return self._fetch_all(sql, tuple(params))

    def request_approval(
        self,
        *,
        project_id: UUID,
        task_id: UUID,
        gate_code: str,
        operation_key: str,
        target_version: str,
        target_hash: str,
        requested_by: UUID,
        artifact_id: UUID | None,
        evidence: dict[str, Any],
        expires_in_minutes: int,
    ) -> dict[str, Any]:
        return self._call_json(
            """
            SELECT approvals.request_task_approval(
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            """,
            (
                project_id,
                task_id,
                gate_code,
                operation_key,
                target_version,
                target_hash,
                requested_by,
                artifact_id,
                Jsonb(evidence),
                expires_in_minutes,
            ),
        )

    def decide_approval(
        self,
        *,
        approval_id: UUID,
        reviewer_id: UUID,
        decision: str,
        reason: str,
        next_task_state: str | None,
        consume_immediately: bool,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT approvals.decide_approval(%s, %s, %s, %s, %s, %s)",
            (approval_id, reviewer_id, decision, reason, next_task_state, consume_immediately),
        )

    def consume_approval(self, *, approval_id: UUID, operation_key: str, target_hash: str) -> dict[str, Any]:
        return self._call_json(
            "SELECT approvals.consume_approval(%s, %s, %s)",
            (approval_id, operation_key, target_hash),
        )

    def revoke_approval(self, *, approval_id: UUID, actor_id: UUID, reason: str) -> dict[str, Any]:
        return self._call_json(
            "SELECT approvals.revoke_approval(%s, %s, %s)",
            (approval_id, actor_id, reason),
        )

    def expire_stale_approvals(self) -> dict[str, Any]:
        return self._call_json("SELECT approvals.expire_stale_approvals()")

    def list_open_executions(self) -> list[dict[str, Any]]:
        return self._fetch_all(
            """
            SELECT
                l.execution_id, l.project_id, l.task_id, l.role_code, l.attempt,
                l.owner_id, l.lease_epoch, l.state, l.heartbeat_at, l.expires_at, l.created_at,
                t.status::TEXT AS task_status, t.waiting_reason, t.title AS task_title,
                s.workflow_code, s.agent_execution_id,
                (SELECT COUNT(*) FROM llm.requests q WHERE q.execution_id = l.execution_id AND q.status IN ('PENDING','DEFERRED','RESERVED','IN_PROGRESS','RECONCILING')) AS open_llm_requests,
                (SELECT COUNT(*) FROM execution.operations o WHERE o.execution_id = l.execution_id AND o.status IN ('PLANNED','IN_PROGRESS','UNCERTAIN','RECONCILING')) AS open_operations
            FROM execution.leases l
            JOIN tasks.tasks t ON t.project_id = l.project_id AND t.task_id = l.task_id
            LEFT JOIN execution.agent_starts s ON s.execution_id = l.execution_id AND s.lease_epoch = l.lease_epoch
            WHERE l.released_at IS NULL
            ORDER BY l.created_at ASC
            """
        )

    def sweep_expired_leases(self) -> dict[str, Any]:
        return self._call_json("SELECT execution.sweep_expired_leases()")

    def recover_execution(
        self,
        *,
        execution_id: UUID,
        lease_epoch: int,
        evidence_ref: str,
        stopped_at: str | None,
        llm_resolution: str,
        op_resolution: str,
        actor_id: UUID,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT execution.recover_stalled_execution_admin(%s, %s, %s, %s::timestamptz, %s, %s, %s)",
            (execution_id, lease_epoch, evidence_ref, stopped_at, llm_resolution, op_resolution, actor_id),
        )

    def list_failures(self, *, only_open: bool = True, limit: int = 50) -> list[dict[str, Any]]:
        where = "f.status IN ('PENDING_REVIEW', 'UNDER_INVESTIGATION', 'AUTHORIZED')" if only_open else "1=1"
        return self._fetch_all(
            f"""
            SELECT
                f.failure_id, f.project_id, f.task_id, f.execution_id, f.error_code,
                f.error_message, f.failure_details, f.status, f.redrive_count,
                f.created_at, f.resolved_at,
                t.status::TEXT AS task_status, t.assigned_role_code, t.title AS task_title,
                l.attempt, l.state AS lease_state
            FROM execution.failed_tasks f
            JOIN tasks.tasks t ON t.project_id = f.project_id AND t.task_id = f.task_id
            JOIN execution.leases l ON l.execution_id = f.execution_id
            WHERE {where}
            ORDER BY f.created_at DESC
            LIMIT %s
            """,
            (max(1, min(limit, 200)),),
        )

    def retry_task(
        self, *, task_id: UUID, reason: str, actor_id: UUID, delay_seconds: int | None
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT execution.retry_task_admin(%s, %s, %s, %s)",
            (task_id, reason, actor_id, delay_seconds),
        )

    def close_failure(self, *, failure_id: UUID, reason: str, actor_id: UUID) -> dict[str, Any]:
        return self._call_json(
            "SELECT execution.close_failed_task(%s, %s, %s)",
            (failure_id, reason, actor_id),
        )

    def enqueue_authorized_retries(self) -> dict[str, Any]:
        return self._call_json("SELECT execution.enqueue_authorized_retries()")

    def request_task_cancellation(
        self, *, task_id: UUID, reason: str, actor_id: UUID, cascade_children: bool
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT execution.request_task_cancellation(%s, %s, %s, %s)",
            (task_id, reason, actor_id, cascade_children),
        )

    def finalize_task_cancellation(
        self,
        *,
        execution_id: UUID,
        lease_epoch: int,
        evidence_ref: str,
        stopped_at: str | None,
        actor_id: UUID,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT execution.finalize_task_cancellation(%s, %s, %s, %s::timestamptz, %s)",
            (execution_id, lease_epoch, evidence_ref, stopped_at, actor_id),
        )
