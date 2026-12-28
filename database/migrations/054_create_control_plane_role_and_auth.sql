-- Migration 054: Control Plane least-privilege DB role, session authentication, and audited dispatch toggle

BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agency_control_plane') THEN
        CREATE ROLE agency_control_plane
            LOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOREPLICATION;
    END IF;
END
$$;

CREATE OR REPLACE FUNCTION security.authenticate_operator_session(p_token_hash TEXT)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_row RECORD;
    v_now TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF p_token_hash IS NULL OR p_token_hash !~ '^[a-f0-9]{64}$' THEN
        RAISE EXCEPTION 'INVALID_SESSION';
    END IF;

    SELECT
        s.session_id,
        s.user_id,
        s.expires_at,
        u.username,
        u.is_admin,
        u.is_enabled,
        u.locked_until
    INTO v_row
    FROM security.sessions s
    JOIN security.users u ON u.user_id = s.user_id
    WHERE s.token_hash = p_token_hash
      AND s.revoked_at IS NULL
    FOR UPDATE OF s;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'INVALID_SESSION';
    END IF;

    IF v_row.expires_at <= v_now THEN
        RAISE EXCEPTION 'SESSION_EXPIRED';
    END IF;

    IF NOT v_row.is_enabled OR (v_row.locked_until IS NOT NULL AND v_row.locked_until > v_now) THEN
        RAISE EXCEPTION 'OPERATOR_DISABLED';
    END IF;

    UPDATE security.sessions
    SET last_activity_at = v_now
    WHERE session_id = v_row.session_id;

    RETURN jsonb_build_object(
        'session_id', v_row.session_id,
        'user_id', v_row.user_id,
        'username', v_row.username,
        'is_admin', v_row.is_admin,
        'expires_at', v_row.expires_at
    );
END;
$function$;

CREATE OR REPLACE FUNCTION execution.set_dispatch_enabled_admin(
    p_enabled BOOLEAN,
    p_reason TEXT,
    p_actor_id UUID DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_prev BOOLEAN;
    v_now TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF p_enabled IS NULL THEN
        RAISE EXCEPTION 'INVALID_DISPATCH_FLAG';
    END IF;

    IF p_reason IS NULL OR length(TRIM(p_reason)) NOT BETWEEN 1 AND 500 THEN
        RAISE EXCEPTION 'DISPATCH_REASON_REQUIRED';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    SELECT enabled INTO v_prev
    FROM execution.dispatch_control
    WHERE singleton = TRUE
    FOR UPDATE;

    UPDATE execution.dispatch_control
    SET enabled = p_enabled
    WHERE singleton = TRUE;

    INSERT INTO security.audit_logs (
        user_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        p_actor_id,
        CASE WHEN p_enabled THEN 'DISPATCH_ENABLED' ELSE 'DISPATCH_PAUSED' END,
        'DISPATCH_CONTROL',
        'singleton',
        'ALLOWED',
        jsonb_build_object('previous_enabled', v_prev, 'enabled', p_enabled, 'reason', TRIM(p_reason))
    );

    RETURN jsonb_build_object(
        'status', CASE WHEN p_enabled THEN 'DISPATCH_ENABLED' ELSE 'DISPATCH_PAUSED' END,
        'previous_enabled', v_prev,
        'enabled', p_enabled,
        'updated_at', v_now
    );
END;
$function$;

REVOKE ALL ON FUNCTION security.authenticate_operator_session(TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION execution.set_dispatch_enabled_admin(BOOLEAN, TEXT, UUID) FROM PUBLIC;

GRANT CONNECT ON DATABASE agency_db TO agency_control_plane;
GRANT USAGE ON SCHEMA approvals, execution, tasks, projects, security, llm, observability, agents TO agency_control_plane;

GRANT SELECT ON
    approvals.approvals,
    execution.leases,
    execution.failed_tasks,
    execution.slots,
    execution.agent_starts,
    execution.task_results,
    execution.operations,
    execution.release_evidence,
    execution.dispatch_control,
    tasks.tasks,
    tasks.state_history,
    projects.projects,
    llm.requests,
    observability.errors,
    agents.workflows,
    security.audit_logs
TO agency_control_plane;

GRANT SELECT (user_id, username, is_admin, is_enabled, created_at, updated_at)
    ON security.users TO agency_control_plane;

GRANT EXECUTE ON FUNCTION security.authenticate_operator_session(TEXT) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION execution.set_dispatch_enabled_admin(BOOLEAN, TEXT, UUID) TO agency_control_plane;

GRANT EXECUTE ON FUNCTION approvals.request_task_approval(UUID, UUID, TEXT, TEXT, TEXT, TEXT, UUID, UUID, JSONB, INTEGER) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION approvals.decide_approval(UUID, UUID, TEXT, TEXT, TEXT, BOOLEAN) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION approvals.consume_approval(UUID, TEXT, TEXT) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION approvals.revoke_approval(UUID, UUID, TEXT) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION approvals.expire_stale_approvals() TO agency_control_plane;

GRANT EXECUTE ON FUNCTION execution.request_task_cancellation(UUID, TEXT, UUID, BOOLEAN) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION execution.finalize_task_cancellation(UUID, BIGINT, TEXT, TIMESTAMPTZ, UUID) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION execution.recover_stalled_execution_admin(UUID, BIGINT, TEXT, TIMESTAMPTZ, TEXT, TEXT, UUID) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION execution.retry_task_admin(UUID, TEXT, UUID, INTEGER) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION execution.close_failed_task(UUID, TEXT, UUID) TO agency_control_plane;
GRANT EXECUTE ON FUNCTION execution.sweep_expired_leases() TO agency_control_plane;
GRANT EXECUTE ON FUNCTION execution.enqueue_authorized_retries() TO agency_control_plane;
GRANT EXECUTE ON FUNCTION execution.find_verifiable_execution_attempt() TO agency_control_plane;
GRANT EXECUTE ON FUNCTION execution.finalize_verified_attempt(UUID, BIGINT, JSONB, JSONB) TO agency_control_plane;

COMMIT;
