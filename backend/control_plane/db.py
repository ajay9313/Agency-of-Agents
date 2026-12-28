from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import os
import re
import secrets
from typing import Any, Mapping
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.control_plane.auth import verify_password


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
            if val is None:
                return {}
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

    def _fetch_one(self, query: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(query, params)
                    return cur.fetchone()
        except Exception as exc:
            raise sanitize_db_error(exc) from None

    # ---- Auth & Sessions ----
    def authenticate_token(self, raw_token: str) -> dict[str, Any]:
        token_hash = hash_bearer_token(raw_token)
        return self._call_json("SELECT security.authenticate_operator_session(%s)", (token_hash,))

    def login_with_password(self, username: str, password: str, ttl_hours: int = 12) -> dict[str, Any]:
        candidate = self._call_json("SELECT security.get_login_candidate(%s)", (username,))
        if not candidate:
            self._call_json("SELECT security.record_login_failure(%s)", (username,))
            raise ControlPlaneDBError("INVALID_CREDENTIALS")

        if not candidate.get("is_enabled"):
            raise ControlPlaneDBError("OPERATOR_DISABLED")

        locked_until_raw = candidate.get("locked_until")
        if locked_until_raw:
            locked_until = datetime.fromisoformat(str(locked_until_raw).replace("Z", "+00:00"))
            if locked_until > datetime.now(timezone.utc):
                raise ControlPlaneDBError("ACCOUNT_LOCKED")

        if not verify_password(password, str(candidate.get("password_hash") or "")):
            fail_res = self._call_json("SELECT security.record_login_failure(%s)", (username,))
            if fail_res.get("locked"):
                raise ControlPlaneDBError("ACCOUNT_LOCKED")
            raise ControlPlaneDBError("INVALID_CREDENTIALS")

        raw_token = secrets.token_urlsafe(32)
        token_hash = hash_bearer_token(raw_token)
        session = self._call_json(
            "SELECT security.create_operator_session(%s, %s, %s)",
            (UUID(str(candidate["user_id"])), token_hash, ttl_hours),
        )
        return {
            "access_token": raw_token,
            "token_type": "bearer",
            "session_id": session["session_id"],
            "expires_at": session["expires_at"],
            "user": {
                "user_id": session["user_id"],
                "username": session["username"],
                "is_admin": session["is_admin"],
            },
        }

    def logout_token(self, raw_token: str) -> dict[str, Any]:
        return self._call_json("SELECT security.revoke_operator_session(%s)", (hash_bearer_token(raw_token),))

    # ---- Status & Dispatch ----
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
                    cur.execute("SELECT COUNT(*) AS cnt FROM projects.projects")
                    project_count = cur.fetchone()["cnt"]
            return {
                "service": "agency-control-plane",
                "status": "alive",
                "dispatch_enabled": bool(dc["enabled"]) if dc else False,
                "project_count": int(project_count),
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

    def list_roles(self) -> list[dict[str, Any]]:
        return self._fetch_all(
            """
            SELECT role_code, role_type, workflow_code, parent_role_code, is_enabled
            FROM agents.roles
            WHERE is_enabled = TRUE
            ORDER BY workflow_code, role_code
            """
        )

    # ---- Project Management ----
    def list_projects(self, *, status: str | None = None, search: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if status:
            clauses.append("p.status = %s")
            params.append(status.upper())
        if search:
            clauses.append("(p.name ILIKE %s OR COALESCE(p.description, '') ILIKE %s)")
            like = f"%{search.strip()}%"
            params.extend([like, like])
        params.append(max(1, min(limit, 200)))
        sql = f"""
            SELECT
                p.project_id, p.name, p.description, p.status,
                p.workspace_path, p.repository_path, p.version,
                p.created_at, p.updated_at,
                (SELECT COUNT(*) FROM tasks.tasks t WHERE t.project_id = p.project_id)::INT AS total_tasks,
                (SELECT COUNT(*) FROM tasks.tasks t WHERE t.project_id = p.project_id AND t.status = 'COMPLETED')::INT AS completed_tasks,
                (SELECT COUNT(*) FROM tasks.tasks t WHERE t.project_id = p.project_id AND t.status IN ('PENDING','ASSIGNED','IN_PROGRESS','VALIDATING','UNDER_REVIEW'))::INT AS active_tasks,
                (SELECT COUNT(*) FROM tasks.tasks t WHERE t.project_id = p.project_id AND t.status IN ('FAILED','TIMED_OUT','BLOCKED','REJECTED'))::INT AS attention_tasks,
                (SELECT COUNT(*) FROM approvals.approvals a WHERE a.project_id = p.project_id AND a.status = 'PENDING')::INT AS pending_approvals,
                (SELECT COUNT(*) FROM execution.failed_tasks f WHERE f.project_id = p.project_id AND f.status IN ('PENDING_REVIEW','UNDER_INVESTIGATION','AUTHORIZED'))::INT AS open_failures,
                (SELECT COUNT(*) FROM projects.requests r WHERE r.project_id = p.project_id)::INT AS request_count,
                (SELECT COUNT(*) FROM projects.milestones m WHERE m.project_id = p.project_id)::INT AS milestone_count,
                (SELECT COUNT(*) FROM artifacts.artifacts ar WHERE ar.project_id = p.project_id)::INT AS artifact_count
            FROM projects.projects p
            WHERE {' AND '.join(clauses)}
            ORDER BY p.updated_at DESC, p.created_at DESC
            LIMIT %s
        """
        return self._fetch_all(sql, tuple(params))

    def get_project_detail(self, project_id: UUID) -> dict[str, Any]:
        project = self._fetch_one(
            """
            SELECT project_id, name, description, status, workspace_path, repository_path, version, created_at, updated_at
            FROM projects.projects
            WHERE project_id = %s
            """,
            (project_id,),
        )
        if not project:
            raise ControlPlaneDBError("PROJECT_NOT_FOUND")

        tasks = self._fetch_all(
            """
            SELECT
                t.task_id, t.project_id, t.request_id, t.parent_task_id,
                t.assigned_role_code, t.title, t.instruction, t.priority,
                t.status::TEXT AS status, t.waiting_reason, t.deadline_at,
                t.version, t.created_at, t.updated_at, t.completed_at,
                (SELECT l.execution_id FROM execution.leases l WHERE l.task_id = t.task_id AND l.released_at IS NULL ORDER BY l.lease_epoch DESC LIMIT 1) AS active_execution_id,
                (SELECT l.lease_epoch FROM execution.leases l WHERE l.task_id = t.task_id AND l.released_at IS NULL ORDER BY l.lease_epoch DESC LIMIT 1) AS active_lease_epoch,
                (SELECT l.state FROM execution.leases l WHERE l.task_id = t.task_id AND l.released_at IS NULL ORDER BY l.lease_epoch DESC LIMIT 1) AS active_lease_state
            FROM tasks.tasks t
            WHERE t.project_id = %s
            ORDER BY t.created_at DESC
            LIMIT 200
            """,
            (project_id,),
        )
        requests = self._fetch_all(
            """
            SELECT request_id, project_id, correlation_id, request_type, request_content, source_channel, idempotency_key, status, created_at, updated_at
            FROM projects.requests
            WHERE project_id = %s
            ORDER BY created_at DESC
            LIMIT 100
            """,
            (project_id,),
        )
        requirements = self._fetch_all(
            """
            SELECT requirement_id, project_id, request_id, requirement_code, title, description, acceptance_criteria, status, version, created_at, updated_at
            FROM projects.requirements
            WHERE project_id = %s
            ORDER BY requirement_code ASC, version DESC
            LIMIT 100
            """,
            (project_id,),
        )
        milestones = self._fetch_all(
            """
            SELECT milestone_id, project_id, title, description, target_date, status, completed_at, created_at, updated_at
            FROM projects.milestones
            WHERE project_id = %s
            ORDER BY target_date ASC NULLS LAST, created_at DESC
            LIMIT 100
            """,
            (project_id,),
        )
        artifacts = self._fetch_all(
            """
            SELECT artifact_id, project_id, task_id, artifact_type, name, relative_path, file_size_bytes, version, validation_status, created_by, created_at
            FROM artifacts.artifacts
            WHERE project_id = %s
            ORDER BY created_at DESC
            LIMIT 100
            """,
            (project_id,),
        )
        approvals = self.list_approvals(project_id=project_id, limit=100)
        failures = self._fetch_all(
            """
            SELECT
                f.failure_id, f.project_id, f.task_id, f.execution_id, f.error_code,
                f.error_message, f.failure_details, f.status, f.redrive_count,
                f.created_at, f.resolved_at,
                t.status::TEXT AS task_status, t.assigned_role_code, t.title AS task_title,
                l.attempt, l.state AS lease_state
            FROM execution.failed_tasks f
            JOIN tasks.tasks t ON t.project_id = f.project_id AND t.task_id = f.task_id
            JOIN execution.leases l ON l.execution_id = f.execution_id
            WHERE f.project_id = %s
            ORDER BY f.created_at DESC
            LIMIT 100
            """,
            (project_id,),
        )
        return {
            "project": project,
            "tasks": tasks,
            "requests": requests,
            "requirements": requirements,
            "milestones": milestones,
            "artifacts": artifacts,
            "approvals": approvals,
            "failures": failures,
        }

    def create_project(
        self,
        *,
        name: str,
        description: str | None,
        workspace_path: str | None,
        repository_path: str | None,
        actor_id: UUID,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT projects.create_project_admin(%s, %s, %s, %s, %s)",
            (name, description, workspace_path, repository_path, actor_id),
        )

    def update_project(
        self,
        *,
        project_id: UUID,
        name: str | None,
        description: str | None,
        status: str | None,
        workspace_path: str | None,
        repository_path: str | None,
        actor_id: UUID,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT projects.update_project_admin(%s, %s, %s, %s, %s, %s, %s)",
            (project_id, name, description, status, workspace_path, repository_path, actor_id),
        )

    def create_project_request(
        self,
        *,
        project_id: UUID,
        request_type: str,
        request_content: str,
        source_channel: str,
        idempotency_key: str | None,
        actor_id: UUID,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT projects.create_request_admin(%s, %s, %s, %s, %s, %s)",
            (project_id, request_type, request_content, source_channel, idempotency_key, actor_id),
        )

    def create_requirement(
        self,
        *,
        project_id: UUID,
        requirement_code: str,
        title: str,
        description: str,
        acceptance_criteria: str | None,
        request_id: UUID | None,
        actor_id: UUID,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT projects.create_requirement_admin(%s, %s, %s, %s, %s, %s, %s)",
            (project_id, requirement_code, title, description, acceptance_criteria, request_id, actor_id),
        )

    def create_milestone(
        self,
        *,
        project_id: UUID,
        title: str,
        description: str | None,
        target_date: date | None,
        actor_id: UUID,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT projects.create_milestone_admin(%s, %s, %s, %s, %s)",
            (project_id, title, description, target_date, actor_id),
        )

    def update_milestone_status(self, *, milestone_id: UUID, status: str, actor_id: UUID) -> dict[str, Any]:
        return self._call_json(
            "SELECT projects.update_milestone_status_admin(%s, %s, %s)",
            (milestone_id, status, actor_id),
        )

    def create_task(
        self,
        *,
        project_id: UUID,
        assigned_role_code: str,
        title: str,
        instruction: str,
        priority: int,
        request_id: UUID | None,
        parent_task_id: UUID | None,
        enqueue_immediately: bool,
        actor_id: UUID,
    ) -> dict[str, Any]:
        return self._call_json(
            "SELECT tasks.create_task_admin(%s, %s, %s, %s, %s::smallint, %s, %s, %s, %s)",
            (
                project_id,
                assigned_role_code,
                title,
                instruction,
                priority,
                request_id,
                parent_task_id,
                enqueue_immediately,
                actor_id,
            ),
        )

    # ---- Approvals ----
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
                a.approval_id, a.project_id, p.name AS project_name,
                a.task_id, a.artifact_id, a.gate_code,
                a.operation_key, a.target_version, a.target_hash,
                a.requested_by, u_req.username AS requested_by_username,
                a.reviewer_id, u_rev.username AS reviewer_username,
                a.status, a.evidence, a.decision_reason,
                a.created_at, a.decided_at, a.expires_at, a.consumed_at,
                t.status::TEXT AS task_status, t.assigned_role_code, t.title AS task_title
            FROM approvals.approvals a
            LEFT JOIN projects.projects p ON p.project_id = a.project_id
            LEFT JOIN tasks.tasks t ON t.project_id = a.project_id AND t.task_id = a.task_id
            LEFT JOIN security.users u_req ON u_req.user_id = a.requested_by
            LEFT JOIN security.users u_rev ON u_rev.user_id = a.reviewer_id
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
            "SELECT approvals.request_task_approval(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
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

    # ---- Recovery, Failures, Retries, Cancellation ----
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

    # ---- Global Task Monitoring ----
    def list_tasks(
        self,
        *,
        project_id: UUID | None = None,
        status: str | None = None,
        role_code: str | None = None,
        search: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if project_id:
            clauses.append("t.project_id = %s")
            params.append(project_id)
        if status:
            clauses.append("t.status::TEXT = %s")
            params.append(status.upper())
        if role_code:
            clauses.append("t.assigned_role_code = %s")
            params.append(role_code.upper())
        if search:
            clauses.append("(t.title ILIKE %s OR t.instruction ILIKE %s OR p.name ILIKE %s)")
            like = f"%{search.strip()}%"
            params.extend([like, like, like])
        params.append(max(1, min(limit, 300)))
        sql = f"""
            SELECT
                t.task_id, t.project_id, p.name AS project_name,
                t.request_id, t.parent_task_id, t.assigned_role_code,
                t.title, t.instruction, t.priority, t.status::TEXT AS status,
                t.waiting_reason, t.deadline_at, t.version,
                t.created_at, t.updated_at, t.completed_at,
                ll.execution_id AS latest_execution_id,
                ll.lease_epoch AS latest_lease_epoch,
                ll.state AS latest_lease_state,
                ll.attempt AS latest_attempt,
                ll.owner_id AS latest_owner_id,
                ll.heartbeat_at AS latest_heartbeat_at,
                ll.expires_at AS latest_expires_at,
                ll.released_at AS latest_released_at,
                (SELECT COUNT(*) FROM execution.failed_tasks f
                 WHERE f.task_id = t.task_id
                   AND f.status IN ('PENDING_REVIEW','UNDER_INVESTIGATION','AUTHORIZED'))::INT AS open_failures,
                (SELECT COUNT(*) FROM approvals.approvals a
                 WHERE a.task_id = t.task_id AND a.status = 'PENDING')::INT AS pending_approvals
            FROM tasks.tasks t
            JOIN projects.projects p ON p.project_id = t.project_id
            LEFT JOIN LATERAL (
                SELECT l.execution_id, l.lease_epoch, l.state, l.attempt,
                       l.owner_id, l.heartbeat_at, l.expires_at, l.released_at
                FROM execution.leases l
                WHERE l.task_id = t.task_id
                ORDER BY l.created_at DESC, l.lease_epoch DESC
                LIMIT 1
            ) ll ON TRUE
            WHERE {' AND '.join(clauses)}
            ORDER BY t.updated_at DESC, t.created_at DESC
            LIMIT %s
        """
        return self._fetch_all(sql, tuple(params))

    def get_task_history(self, task_id: UUID) -> dict[str, Any]:
        task = self._fetch_one(
            """
            SELECT
                t.task_id, t.project_id, p.name AS project_name,
                t.request_id, t.parent_task_id, t.assigned_role_code,
                t.correlation_id, t.title, t.instruction, t.acceptance_criteria,
                t.priority, t.status::TEXT AS status, t.waiting_reason,
                t.next_eligible_at, t.deadline_at, t.version,
                t.created_at, t.updated_at, t.completed_at
            FROM tasks.tasks t
            JOIN projects.projects p ON p.project_id = t.project_id
            WHERE t.task_id = %s
            """,
            (task_id,),
        )
        if not task:
            raise ControlPlaneDBError("TASK_NOT_FOUND")

        state_history = self._fetch_all(
            """
            SELECT *
            FROM tasks.state_history sh
            WHERE sh.task_id = %s
            ORDER BY COALESCE(
                to_jsonb(sh)->>'created_at',
                to_jsonb(sh)->>'changed_at',
                to_jsonb(sh)->>'transitioned_at',
                ''
            ) DESC
            LIMIT 100
            """,
            (task_id,),
        )
        leases = self._fetch_all(
            """
            SELECT
                execution_id, role_code, attempt, owner_id, lease_epoch,
                state, heartbeat_at, expires_at, created_at, released_at
            FROM execution.leases
            WHERE task_id = %s
            ORDER BY created_at DESC, lease_epoch DESC
            LIMIT 50
            """,
            (task_id,),
        )
        approvals = self.list_approvals(task_id=task_id, limit=50)
        errors = self.list_error_logs(task_id=task_id, limit=50)
        return {
            "task": task,
            "state_history": state_history,
            "leases": leases,
            "approvals": approvals,
            "errors": errors,
        }

    # ---- Audit & Error Logs ----
    def list_audit_logs(
        self,
        *,
        project_id: UUID | None = None,
        action: str | None = None,
        resource_type: str | None = None,
        outcome: str | None = None,
        search: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if project_id:
            clauses.append("a.project_id = %s")
            params.append(project_id)
        if action:
            clauses.append("a.action ILIKE %s")
            params.append(f"%{action.strip()}%")
        if resource_type:
            clauses.append("a.resource_type = %s")
            params.append(resource_type.upper())
        if outcome:
            clauses.append("a.outcome = %s")
            params.append(outcome.upper())
        if search:
            clauses.append(
                "(a.action ILIKE %s OR COALESCE(a.resource_id, '') ILIKE %s OR COALESCE(u.username, '') ILIKE %s OR COALESCE(a.details::TEXT, '') ILIKE %s)"
            )
            like = f"%{search.strip()}%"
            params.extend([like, like, like, like])
        params.append(max(1, min(limit, 500)))
        sql = f"""
            SELECT
                a.audit_id, a.project_id, p.name AS project_name,
                a.user_id, u.username, a.role_code, a.correlation_id,
                a.action, a.resource_type, a.resource_id, a.outcome,
                a.details, a.created_at
            FROM security.audit_logs a
            LEFT JOIN projects.projects p ON p.project_id = a.project_id
            LEFT JOIN security.users u ON u.user_id = a.user_id
            WHERE {' AND '.join(clauses)}
            ORDER BY a.created_at DESC
            LIMIT %s
        """
        return self._fetch_all(sql, tuple(params))

    def list_error_logs(
        self,
        *,
        project_id: UUID | None = None,
        task_id: UUID | None = None,
        category: str | None = None,
        unresolved_only: bool = False,
        search: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if project_id:
            clauses.append("e.project_id = %s")
            params.append(project_id)
        if task_id:
            clauses.append("e.task_id = %s")
            params.append(task_id)
        if category:
            clauses.append("e.error_category = %s")
            params.append(category.upper())
        if unresolved_only:
            clauses.append("e.resolved_at IS NULL")
        if search:
            clauses.append(
                "(e.error_code ILIKE %s OR e.error_message ILIKE %s OR COALESCE(e.root_cause, '') ILIKE %s OR COALESCE(t.title, '') ILIKE %s)"
            )
            like = f"%{search.strip()}%"
            params.extend([like, like, like, like])
        params.append(max(1, min(limit, 500)))
        sql = f"""
            SELECT
                e.error_id, e.project_id, p.name AS project_name,
                e.task_id, t.title AS task_title, t.assigned_role_code,
                e.execution_id, e.correlation_id,
                e.error_code, e.error_category, e.error_message, e.retryable,
                e.evidence, e.root_cause, e.corrective_action,
                e.source_workflow_id, e.source_execution_id,
                e.created_at, e.resolved_at
            FROM observability.errors e
            LEFT JOIN projects.projects p ON p.project_id = e.project_id
            LEFT JOIN tasks.tasks t ON t.project_id = e.project_id AND t.task_id = e.task_id
            WHERE {' AND '.join(clauses)}
            ORDER BY e.created_at DESC
            LIMIT %s
        """
        return self._fetch_all(sql, tuple(params))

    # ---- Operational Reports ----
    def get_report_summary(self, *, project_id: UUID | None = None, days: int = 30) -> dict[str, Any]:
        days = max(1, min(days, 365))
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            (SELECT COUNT(*) FROM projects.projects WHERE (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS projects,
                            (SELECT COUNT(*) FROM tasks.tasks WHERE (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS tasks,
                            (SELECT COUNT(*) FROM tasks.tasks WHERE status = 'COMPLETED' AND (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS completed_tasks,
                            (SELECT COUNT(*) FROM tasks.tasks WHERE status IN ('PENDING','ASSIGNED','IN_PROGRESS','VALIDATING','UNDER_REVIEW') AND (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS active_tasks,
                            (SELECT COUNT(*) FROM tasks.tasks WHERE status IN ('FAILED','TIMED_OUT','BLOCKED','REJECTED') AND (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS attention_tasks,
                            (SELECT COUNT(*) FROM tasks.tasks WHERE status = 'CANCELLED' AND (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS cancelled_tasks,
                            (SELECT COUNT(*) FROM approvals.approvals WHERE status = 'PENDING' AND (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS pending_approvals,
                            (SELECT COUNT(*) FROM approvals.approvals WHERE status IN ('APPROVED','CONSUMED') AND (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS approved_approvals,
                            (SELECT COUNT(*) FROM approvals.approvals WHERE status = 'REJECTED' AND (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS rejected_approvals,
                            (SELECT COUNT(*) FROM execution.failed_tasks WHERE status IN ('PENDING_REVIEW','UNDER_INVESTIGATION','AUTHORIZED') AND (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS open_failures,
                            (SELECT COUNT(*) FROM observability.errors WHERE (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS total_errors,
                            (SELECT COUNT(*) FROM observability.errors WHERE resolved_at IS NULL AND (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS unresolved_errors,
                            (SELECT COUNT(*) FROM security.audit_logs WHERE (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS audit_events,
                            (SELECT COUNT(*) FROM artifacts.artifacts WHERE (%s::uuid IS NULL OR project_id = %s::uuid))::INT AS artifacts
                        """,
                        (project_id,) * 28,
                    )
                    totals = cur.fetchone()

                    cur.execute(
                        """
                        SELECT status::TEXT AS status, COUNT(*)::INT AS count
                        FROM tasks.tasks
                        WHERE (%s::uuid IS NULL OR project_id = %s::uuid)
                        GROUP BY status
                        ORDER BY count DESC, status ASC
                        """,
                        (project_id, project_id),
                    )
                    tasks_by_status = list(cur.fetchall())

                    cur.execute(
                        """
                        SELECT
                            assigned_role_code AS role_code,
                            COUNT(*)::INT AS total,
                            COUNT(*) FILTER (WHERE status = 'COMPLETED')::INT AS completed,
                            COUNT(*) FILTER (WHERE status IN ('PENDING','ASSIGNED','IN_PROGRESS','VALIDATING','UNDER_REVIEW'))::INT AS active,
                            COUNT(*) FILTER (WHERE status IN ('FAILED','TIMED_OUT','BLOCKED','REJECTED'))::INT AS attention
                        FROM tasks.tasks
                        WHERE (%s::uuid IS NULL OR project_id = %s::uuid)
                        GROUP BY assigned_role_code
                        ORDER BY total DESC, assigned_role_code ASC
                        """,
                        (project_id, project_id),
                    )
                    tasks_by_role = list(cur.fetchall())

                    cur.execute(
                        """
                        SELECT
                            gate_code,
                            COUNT(*)::INT AS total,
                            COUNT(*) FILTER (WHERE status = 'PENDING')::INT AS pending,
                            COUNT(*) FILTER (WHERE status IN ('APPROVED','CONSUMED'))::INT AS approved,
                            COUNT(*) FILTER (WHERE status = 'REJECTED')::INT AS rejected,
                            COUNT(*) FILTER (WHERE status IN ('EXPIRED','REVOKED'))::INT AS expired_or_revoked
                        FROM approvals.approvals
                        WHERE (%s::uuid IS NULL OR project_id = %s::uuid)
                        GROUP BY gate_code
                        ORDER BY gate_code ASC
                        """,
                        (project_id, project_id),
                    )
                    approvals_by_gate = list(cur.fetchall())

                    cur.execute(
                        """
                        SELECT
                            error_category,
                            error_code,
                            COUNT(*)::INT AS count,
                            COUNT(*) FILTER (WHERE resolved_at IS NULL)::INT AS unresolved
                        FROM observability.errors
                        WHERE (%s::uuid IS NULL OR project_id = %s::uuid)
                        GROUP BY error_category, error_code
                        ORDER BY count DESC, error_category ASC
                        LIMIT 25
                        """,
                        (project_id, project_id),
                    )
                    errors_by_category = list(cur.fetchall())

                    cur.execute(
                        """
                        WITH days AS (
                            SELECT generate_series(
                                (CURRENT_DATE - make_interval(days => %s - 1))::date,
                                CURRENT_DATE,
                                interval '1 day'
                            )::date AS day
                        )
                        SELECT
                            d.day::TEXT AS day,
                            (SELECT COUNT(*) FROM tasks.tasks t
                             WHERE t.created_at::date = d.day
                               AND (%s::uuid IS NULL OR t.project_id = %s::uuid))::INT AS tasks_created,
                            (SELECT COUNT(*) FROM tasks.tasks t
                             WHERE t.completed_at IS NOT NULL AND t.completed_at::date = d.day
                               AND (%s::uuid IS NULL OR t.project_id = %s::uuid))::INT AS tasks_completed,
                            (SELECT COUNT(*) FROM observability.errors e
                             WHERE e.created_at::date = d.day
                               AND (%s::uuid IS NULL OR e.project_id = %s::uuid))::INT AS errors_logged,
                            (SELECT COUNT(*) FROM security.audit_logs al
                             WHERE al.created_at::date = d.day
                               AND (%s::uuid IS NULL OR al.project_id = %s::uuid))::INT AS audit_events
                        FROM days d
                        ORDER BY d.day ASC
                        """,
                        (days, project_id, project_id, project_id, project_id, project_id, project_id, project_id, project_id),
                    )
                    daily_activity = list(cur.fetchall())

            project_health = self.list_projects(limit=100)
            if project_id:
                project_health = [p for p in project_health if str(p["project_id"]) == str(project_id)]

            return {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "window_days": days,
                "project_id": str(project_id) if project_id else None,
                "totals": totals,
                "tasks_by_status": tasks_by_status,
                "tasks_by_role": tasks_by_role,
                "approvals_by_gate": approvals_by_gate,
                "errors_by_category": errors_by_category,
                "project_health": project_health,
                "daily_activity": daily_activity,
            }
        except Exception as exc:
            raise sanitize_db_error(exc) from None

