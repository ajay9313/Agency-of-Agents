-- Migration 053: Human Approval Gates, Generalized Task Recovery, Controlled Retries, and Safe Cancellation

BEGIN;

-- ============================================================================
-- 1. HUMAN APPROVAL GATES (AG01-AG07)
-- ============================================================================

CREATE OR REPLACE FUNCTION approvals.request_task_approval(
    p_project_id UUID,
    p_task_id UUID,
    p_gate_code TEXT,
    p_operation_key TEXT,
    p_target_version TEXT,
    p_target_hash TEXT,
    p_requested_by UUID DEFAULT NULL,
    p_artifact_id UUID DEFAULT NULL,
    p_evidence JSONB DEFAULT '{}'::JSONB,
    p_expires_in_minutes INTEGER DEFAULT 1440
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_task tasks.tasks%ROWTYPE;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_expires_at TIMESTAMPTZ;
    v_approval_id UUID;
    v_new_task_status tasks.task_state;
BEGIN
    IF p_gate_code IS NULL OR p_gate_code NOT IN ('AG01', 'AG02', 'AG03', 'AG04', 'AG05', 'AG06', 'AG07') THEN
        RAISE EXCEPTION 'INVALID_GATE_CODE';
    END IF;

    IF p_operation_key IS NULL OR length(TRIM(p_operation_key)) NOT BETWEEN 1 AND 200 THEN
        RAISE EXCEPTION 'INVALID_OPERATION_KEY';
    END IF;

    IF p_target_version IS NULL OR length(TRIM(p_target_version)) = 0 THEN
        RAISE EXCEPTION 'INVALID_TARGET_VERSION';
    END IF;

    IF p_target_hash IS NULL OR p_target_hash !~ '^[a-f0-9]{64}$' THEN
        RAISE EXCEPTION 'INVALID_TARGET_HASH';
    END IF;

    IF p_expires_in_minutes IS NULL OR p_expires_in_minutes NOT BETWEEN 1 AND 43200 THEN
        RAISE EXCEPTION 'INVALID_APPROVAL_TTL';
    END IF;

    IF p_requested_by IS NOT NULL THEN
        PERFORM 1
        FROM security.users
        WHERE user_id = p_requested_by
          AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_REQUESTER';
        END IF;
    END IF;

    SELECT *
    INTO v_task
    FROM tasks.tasks
    WHERE project_id = p_project_id
      AND task_id = p_task_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TASK_NOT_FOUND';
    END IF;

    IF v_task.status NOT IN ('IN_PROGRESS', 'VALIDATING', 'UNDER_REVIEW') THEN
        RAISE EXCEPTION 'TASK_NOT_ELIGIBLE_FOR_APPROVAL';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM approvals.approvals a
        WHERE a.project_id = p_project_id
          AND a.task_id = p_task_id
          AND a.gate_code = p_gate_code
          AND a.operation_key = TRIM(p_operation_key)
          AND a.status = 'PENDING'
          AND a.expires_at > v_now
    ) THEN
        RAISE EXCEPTION 'APPROVAL_ALREADY_PENDING';
    END IF;

    v_expires_at := v_now + make_interval(mins => p_expires_in_minutes);

    INSERT INTO approvals.approvals (
        project_id,
        task_id,
        artifact_id,
        gate_code,
        operation_key,
        target_version,
        target_hash,
        requested_by,
        status,
        evidence,
        created_at,
        expires_at
    )
    VALUES (
        p_project_id,
        p_task_id,
        p_artifact_id,
        p_gate_code,
        TRIM(p_operation_key),
        TRIM(p_target_version),
        p_target_hash,
        p_requested_by,
        'PENDING',
        COALESCE(p_evidence, '{}'::JSONB),
        v_now,
        v_expires_at
    )
    RETURNING approval_id INTO v_approval_id;

    v_new_task_status := v_task.status;
    IF v_task.status IN ('IN_PROGRESS', 'VALIDATING') THEN
        UPDATE tasks.tasks
        SET status = 'UNDER_REVIEW',
            waiting_reason = 'APPROVAL_REQUIRED:' || p_gate_code,
            next_eligible_at = NULL,
            eligible_since = NULL
        WHERE project_id = p_project_id
          AND task_id = p_task_id;
        v_new_task_status := 'UNDER_REVIEW';
    END IF;

    INSERT INTO security.audit_logs (
        project_id, user_id, correlation_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        p_project_id,
        p_requested_by,
        v_task.correlation_id,
        'APPROVAL_REQUESTED',
        'APPROVAL',
        v_approval_id::TEXT,
        'ALLOWED',
        jsonb_build_object(
            'task_id', p_task_id,
            'gate_code', p_gate_code,
            'operation_key', TRIM(p_operation_key),
            'target_version', TRIM(p_target_version),
            'expires_at', v_expires_at
        )
    );

    RETURN jsonb_build_object(
        'status', 'APPROVAL_REQUESTED',
        'approval_id', v_approval_id,
        'project_id', p_project_id,
        'task_id', p_task_id,
        'task_status', v_new_task_status,
        'gate_code', p_gate_code,
        'expires_at', v_expires_at
    );
END;
$function$;


CREATE OR REPLACE FUNCTION approvals.decide_approval(
    p_approval_id UUID,
    p_reviewer_id UUID,
    p_decision TEXT,
    p_reason TEXT,
    p_next_task_state TEXT DEFAULT NULL,
    p_consume_immediately BOOLEAN DEFAULT FALSE
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_app approvals.approvals%ROWTYPE;
    v_task tasks.tasks%ROWTYPE;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_final_app_status TEXT;
    v_target_state tasks.task_state;
    v_remaining_pending INTEGER := 0;
    v_task_updated BOOLEAN := FALSE;
BEGIN
    IF p_decision IS NULL OR p_decision NOT IN ('APPROVED', 'REJECTED') THEN
        RAISE EXCEPTION 'INVALID_APPROVAL_DECISION';
    END IF;

    IF p_reason IS NULL OR length(TRIM(p_reason)) NOT BETWEEN 1 AND 1000 THEN
        RAISE EXCEPTION 'APPROVAL_REASON_REQUIRED';
    END IF;

    IF p_reviewer_id IS NULL THEN
        RAISE EXCEPTION 'REVIEWER_REQUIRED';
    END IF;

    PERFORM 1
    FROM security.users
    WHERE user_id = p_reviewer_id
      AND is_enabled = TRUE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'INVALID_REVIEWER';
    END IF;

    SELECT *
    INTO v_app
    FROM approvals.approvals
    WHERE approval_id = p_approval_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'APPROVAL_NOT_FOUND';
    END IF;

    IF v_app.status <> 'PENDING' THEN
        RAISE EXCEPTION 'APPROVAL_NOT_PENDING';
    END IF;

    IF v_app.requested_by IS NOT NULL AND v_app.requested_by = p_reviewer_id THEN
        RAISE EXCEPTION 'SEPARATION_OF_DUTIES_VIOLATION';
    END IF;

    IF v_app.expires_at <= v_now THEN
        RAISE EXCEPTION 'APPROVAL_EXPIRED';
    END IF;

    v_final_app_status := CASE
        WHEN p_decision = 'APPROVED' AND COALESCE(p_consume_immediately, FALSE) THEN 'CONSUMED'
        ELSE p_decision
    END;

    UPDATE approvals.approvals
    SET status = v_final_app_status,
        reviewer_id = p_reviewer_id,
        decided_at = v_now,
        decision_reason = TRIM(p_reason),
        consumed_at = CASE WHEN v_final_app_status = 'CONSUMED' THEN v_now ELSE NULL END
    WHERE approval_id = p_approval_id;

    IF v_app.task_id IS NOT NULL THEN
        SELECT *
        INTO v_task
        FROM tasks.tasks
        WHERE project_id = v_app.project_id
          AND task_id = v_app.task_id
        FOR UPDATE;

        IF FOUND AND v_task.status = 'UNDER_REVIEW' THEN
            IF p_decision = 'APPROVED' THEN
                SELECT COUNT(*)
                INTO v_remaining_pending
                FROM approvals.approvals
                WHERE project_id = v_app.project_id
                  AND task_id = v_app.task_id
                  AND approval_id <> p_approval_id
                  AND status = 'PENDING'
                  AND expires_at > v_now;

                IF v_remaining_pending = 0 THEN
                    v_target_state := COALESCE(NULLIF(TRIM(COALESCE(p_next_task_state, '')), ''), 'COMPLETED')::tasks.task_state;
                    IF v_target_state NOT IN ('COMPLETED', 'PENDING') THEN
                        RAISE EXCEPTION 'INVALID_POST_APPROVAL_TASK_STATE';
                    END IF;

                    UPDATE tasks.tasks
                    SET status = v_target_state,
                        waiting_reason = NULL,
                        completed_at = CASE WHEN v_target_state = 'COMPLETED' THEN v_now ELSE completed_at END,
                        next_eligible_at = NULL
                    WHERE project_id = v_task.project_id
                      AND task_id = v_task.task_id;

                    IF v_target_state = 'PENDING' THEN
                        PERFORM tasks.refresh_queue_eligibility();
                    END IF;
                    v_task_updated := TRUE;
                ELSE
                    v_target_state := v_task.status;
                END IF;
            ELSE
                v_target_state := COALESCE(NULLIF(TRIM(COALESCE(p_next_task_state, '')), ''), 'REJECTED')::tasks.task_state;
                IF v_target_state NOT IN ('REJECTED', 'PENDING', 'BLOCKED', 'CANCELLED') THEN
                    RAISE EXCEPTION 'INVALID_POST_REJECTION_TASK_STATE';
                END IF;

                UPDATE tasks.tasks
                SET status = v_target_state,
                    waiting_reason = CASE
                        WHEN v_target_state = 'PENDING' THEN 'REWORK_AFTER_REJECTION'
                        ELSE 'APPROVAL_REJECTED:' || v_app.gate_code
                    END,
                    next_eligible_at = NULL
                WHERE project_id = v_task.project_id
                  AND task_id = v_task.task_id;

                IF v_target_state = 'PENDING' THEN
                    PERFORM tasks.refresh_queue_eligibility();
                END IF;
                v_task_updated := TRUE;
            END IF;
        ELSE
            v_target_state := v_task.status;
        END IF;
    END IF;

    INSERT INTO security.audit_logs (
        project_id, user_id, correlation_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_app.project_id,
        p_reviewer_id,
        v_task.correlation_id,
        'APPROVAL_' || p_decision,
        'APPROVAL',
        p_approval_id::TEXT,
        'ALLOWED',
        jsonb_build_object(
            'task_id', v_app.task_id,
            'gate_code', v_app.gate_code,
            'approval_status', v_final_app_status,
            'reason', TRIM(p_reason),
            'task_updated', v_task_updated,
            'task_status', v_target_state,
            'remaining_pending_approvals', v_remaining_pending
        )
    );

    RETURN jsonb_build_object(
        'status', 'APPROVAL_' || p_decision,
        'approval_id', p_approval_id,
        'approval_status', v_final_app_status,
        'task_id', v_app.task_id,
        'task_updated', v_task_updated,
        'task_status', v_target_state,
        'remaining_pending_approvals', v_remaining_pending
    );
END;
$function$;


CREATE OR REPLACE FUNCTION approvals.consume_approval(
    p_approval_id UUID,
    p_operation_key TEXT,
    p_target_hash TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_app approvals.approvals%ROWTYPE;
    v_now TIMESTAMPTZ := clock_timestamp();
BEGIN
    SELECT *
    INTO v_app
    FROM approvals.approvals
    WHERE approval_id = p_approval_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'APPROVAL_NOT_FOUND';
    END IF;

    IF v_app.status <> 'APPROVED' OR v_app.consumed_at IS NOT NULL THEN
        RAISE EXCEPTION 'APPROVAL_NOT_CONSUMABLE';
    END IF;

    IF v_app.expires_at <= v_now THEN
        RAISE EXCEPTION 'APPROVAL_EXPIRED';
    END IF;

    IF v_app.operation_key IS DISTINCT FROM TRIM(COALESCE(p_operation_key, ''))
        OR v_app.target_hash IS DISTINCT FROM p_target_hash
    THEN
        RAISE EXCEPTION 'APPROVAL_TARGET_MISMATCH';
    END IF;

    UPDATE approvals.approvals
    SET status = 'CONSUMED',
        consumed_at = v_now
    WHERE approval_id = p_approval_id;

    INSERT INTO security.audit_logs (
        project_id, user_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_app.project_id,
        v_app.reviewer_id,
        'APPROVAL_CONSUMED',
        'APPROVAL',
        p_approval_id::TEXT,
        'ALLOWED',
        jsonb_build_object(
            'task_id', v_app.task_id,
            'gate_code', v_app.gate_code,
            'operation_key', v_app.operation_key
        )
    );

    RETURN jsonb_build_object(
        'status', 'APPROVAL_CONSUMED',
        'approval_id', p_approval_id,
        'consumed_at', v_now
    );
END;
$function$;


CREATE OR REPLACE FUNCTION approvals.revoke_approval(
    p_approval_id UUID,
    p_actor_id UUID,
    p_reason TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_app approvals.approvals%ROWTYPE;
    v_now TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF p_reason IS NULL OR length(TRIM(p_reason)) NOT BETWEEN 1 AND 1000 THEN
        RAISE EXCEPTION 'REVOKE_REASON_REQUIRED';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    SELECT *
    INTO v_app
    FROM approvals.approvals
    WHERE approval_id = p_approval_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'APPROVAL_NOT_FOUND';
    END IF;

    IF v_app.status NOT IN ('PENDING', 'APPROVED') OR v_app.consumed_at IS NOT NULL THEN
        RAISE EXCEPTION 'APPROVAL_NOT_REVOCABLE';
    END IF;

    UPDATE approvals.approvals
    SET status = 'REVOKED',
        decision_reason = TRIM(p_reason)
    WHERE approval_id = p_approval_id;

    INSERT INTO security.audit_logs (
        project_id, user_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_app.project_id,
        p_actor_id,
        'APPROVAL_REVOKED',
        'APPROVAL',
        p_approval_id::TEXT,
        'ALLOWED',
        jsonb_build_object(
            'task_id', v_app.task_id,
            'previous_status', v_app.status,
            'reason', TRIM(p_reason)
        )
    );

    RETURN jsonb_build_object(
        'status', 'APPROVAL_REVOKED',
        'approval_id', p_approval_id,
        'revoked_at', v_now
    );
END;
$function$;


CREATE OR REPLACE FUNCTION approvals.expire_stale_approvals()
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_app approvals.approvals%ROWTYPE;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_expired INTEGER := 0;
    v_blocked INTEGER := 0;
    v_has_other_open BOOLEAN;
BEGIN
    FOR v_app IN
        SELECT a.*
        FROM approvals.approvals a
        WHERE a.status IN ('PENDING', 'APPROVED')
          AND a.consumed_at IS NULL
          AND a.expires_at <= v_now
        ORDER BY a.expires_at, a.approval_id
        LIMIT 100
        FOR UPDATE SKIP LOCKED
    LOOP
        UPDATE approvals.approvals
        SET status = 'EXPIRED'
        WHERE approval_id = v_app.approval_id;

        v_expired := v_expired + 1;

        IF v_app.task_id IS NOT NULL THEN
            SELECT EXISTS (
                SELECT 1
                FROM approvals.approvals other
                WHERE other.project_id = v_app.project_id
                  AND other.task_id = v_app.task_id
                  AND other.approval_id <> v_app.approval_id
                  AND other.status IN ('PENDING', 'APPROVED')
                  AND other.expires_at > v_now
            )
            INTO v_has_other_open;

            IF NOT v_has_other_open THEN
                UPDATE tasks.tasks
                SET status = 'BLOCKED',
                    waiting_reason = 'APPROVAL_EXPIRED:' || v_app.gate_code,
                    next_eligible_at = NULL,
                    eligible_since = NULL
                WHERE project_id = v_app.project_id
                  AND task_id = v_app.task_id
                  AND status = 'UNDER_REVIEW';

                IF FOUND THEN
                    v_blocked := v_blocked + 1;
                END IF;
            END IF;
        END IF;

        INSERT INTO security.audit_logs (
            project_id, action, resource_type, resource_id, outcome, details
        )
        VALUES (
            v_app.project_id,
            'APPROVAL_EXPIRED',
            'APPROVAL',
            v_app.approval_id::TEXT,
            'ALLOWED',
            jsonb_build_object(
                'task_id', v_app.task_id,
                'gate_code', v_app.gate_code,
                'expired_at', v_now
            )
        );
    END LOOP;

    RETURN jsonb_build_object(
        'status', 'APPROVAL_EXPIRY_CHECK_COMPLETED',
        'expired_approvals', v_expired,
        'tasks_blocked', v_blocked,
        'checked_at', v_now
    );
END;
$function$;


-- ============================================================================
-- 2. SAFE CANCELLATION (IDLE & ACTIVE LEASES)
-- ============================================================================

CREATE OR REPLACE FUNCTION execution.request_task_cancellation(
    p_task_id UUID,
    p_reason TEXT,
    p_actor_id UUID DEFAULT NULL,
    p_cascade_children BOOLEAN DEFAULT FALSE
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_task tasks.tasks%ROWTYPE;
    v_lease execution.leases%ROWTYPE;
    v_start execution.agent_starts%ROWTYPE;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_has_open_lease BOOLEAN := FALSE;
    v_revoked_approvals INTEGER := 0;
    v_closed_failures INTEGER := 0;
    v_child RECORD;
    v_child_res JSONB;
    v_cascaded_count INTEGER := 0;
    v_cascaded_pending_release INTEGER := 0;
BEGIN
    IF p_reason IS NULL OR length(TRIM(p_reason)) NOT BETWEEN 1 AND 1000 THEN
        RAISE EXCEPTION 'CANCELLATION_REASON_REQUIRED';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    SELECT *
    INTO v_task
    FROM tasks.tasks
    WHERE task_id = p_task_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TASK_NOT_FOUND';
    END IF;

    IF v_task.status = 'COMPLETED' THEN
        RAISE EXCEPTION 'CANNOT_CANCEL_COMPLETED_TASK';
    END IF;

    SELECT *
    INTO v_lease
    FROM execution.leases
    WHERE project_id = v_task.project_id
      AND task_id = v_task.task_id
      AND released_at IS NULL
    ORDER BY lease_epoch DESC
    LIMIT 1
    FOR UPDATE;

    v_has_open_lease := FOUND;

    IF v_task.status = 'CANCELLED' THEN
        IF v_has_open_lease THEN
            SELECT *
            INTO v_start
            FROM execution.agent_starts
            WHERE execution_id = v_lease.execution_id
              AND lease_epoch = v_lease.lease_epoch;
        END IF;
        RETURN jsonb_build_object(
            'status', 'TASK_ALREADY_CANCELLED',
            'task_id', v_task.task_id,
            'task_status', v_task.status,
            'release_required', v_has_open_lease,
            'execution_id', CASE WHEN v_has_open_lease THEN v_lease.execution_id ELSE NULL END,
            'lease_epoch', CASE WHEN v_has_open_lease THEN v_lease.lease_epoch ELSE NULL END,
            'agent_execution_id', CASE WHEN v_has_open_lease THEN v_start.agent_execution_id ELSE NULL END
        );
    END IF;

    UPDATE approvals.approvals
    SET status = 'REVOKED',
        decision_reason = 'TASK_CANCELLED: ' || TRIM(p_reason)
    WHERE project_id = v_task.project_id
      AND task_id = v_task.task_id
      AND status IN ('PENDING', 'APPROVED')
      AND consumed_at IS NULL;
    GET DIAGNOSTICS v_revoked_approvals = ROW_COUNT;

    UPDATE execution.failed_tasks
    SET status = 'CLOSED',
        resolved_at = v_now,
        failure_details = failure_details || jsonb_build_object(
            'closed_reason', 'TASK_CANCELLED: ' || TRIM(p_reason),
            'closed_at', v_now
        )
    WHERE project_id = v_task.project_id
      AND task_id = v_task.task_id
      AND status IN ('PENDING_REVIEW', 'UNDER_INVESTIGATION', 'AUTHORIZED');
    GET DIAGNOSTICS v_closed_failures = ROW_COUNT;

    IF v_has_open_lease THEN
        IF v_lease.state = 'ACTIVE' THEN
            UPDATE execution.leases
            SET state = 'STOPPING'
            WHERE execution_id = v_lease.execution_id
              AND lease_epoch = v_lease.lease_epoch;
        END IF;

        SELECT *
        INTO v_start
        FROM execution.agent_starts
        WHERE execution_id = v_lease.execution_id
          AND lease_epoch = v_lease.lease_epoch;

        UPDATE tasks.tasks
        SET status = 'CANCELLED',
            waiting_reason = 'CANCELLATION_PENDING_RELEASE',
            next_eligible_at = NULL,
            eligible_since = NULL
        WHERE project_id = v_task.project_id
          AND task_id = v_task.task_id;
    ELSE
        UPDATE tasks.tasks
        SET status = 'CANCELLED',
            waiting_reason = 'CANCELLED_SAFELY',
            next_eligible_at = NULL,
            eligible_since = NULL
        WHERE project_id = v_task.project_id
          AND task_id = v_task.task_id;
    END IF;

    IF COALESCE(p_cascade_children, FALSE) THEN
        FOR v_child IN
            SELECT task_id
            FROM tasks.tasks
            WHERE project_id = v_task.project_id
              AND parent_task_id = v_task.task_id
              AND status NOT IN ('COMPLETED', 'CANCELLED')
            ORDER BY created_at
        LOOP
            v_child_res := execution.request_task_cancellation(
                v_child.task_id,
                'CASCADE_FROM_PARENT ' || v_task.task_id::TEXT || ': ' || TRIM(p_reason),
                p_actor_id,
                TRUE
            );
            v_cascaded_count := v_cascaded_count + 1;
            IF COALESCE((v_child_res->>'release_required')::BOOLEAN, FALSE) THEN
                v_cascaded_pending_release := v_cascaded_pending_release + 1;
            END IF;
        END LOOP;
    END IF;

    INSERT INTO security.audit_logs (
        project_id, user_id, correlation_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_task.project_id,
        p_actor_id,
        v_task.correlation_id,
        CASE WHEN v_has_open_lease THEN 'TASK_CANCELLATION_REQUESTED' ELSE 'TASK_CANCELLED' END,
        'TASK',
        v_task.task_id::TEXT,
        'ALLOWED',
        jsonb_build_object(
            'previous_status', v_task.status,
            'reason', TRIM(p_reason),
            'release_required', v_has_open_lease,
            'execution_id', CASE WHEN v_has_open_lease THEN v_lease.execution_id ELSE NULL END,
            'revoked_approvals', v_revoked_approvals,
            'closed_failures', v_closed_failures,
            'cascaded_children', v_cascaded_count
        )
    );

    RETURN jsonb_build_object(
        'status', CASE WHEN v_has_open_lease THEN 'CANCELLATION_PENDING_RELEASE' ELSE 'TASK_CANCELLED' END,
        'task_id', v_task.task_id,
        'previous_status', v_task.status,
        'task_status', 'CANCELLED',
        'release_required', v_has_open_lease,
        'execution_id', CASE WHEN v_has_open_lease THEN v_lease.execution_id ELSE NULL END,
        'lease_epoch', CASE WHEN v_has_open_lease THEN v_lease.lease_epoch ELSE NULL END,
        'agent_execution_id', CASE WHEN v_has_open_lease THEN v_start.agent_execution_id ELSE NULL END,
        'revoked_approvals', v_revoked_approvals,
        'closed_failures', v_closed_failures,
        'cascaded_children', v_cascaded_count,
        'cascaded_pending_release', v_cascaded_pending_release
    );
END;
$function$;


CREATE OR REPLACE FUNCTION execution.finalize_task_cancellation(
    p_execution UUID,
    p_epoch BIGINT,
    p_evidence_ref TEXT,
    p_stopped_at TIMESTAMPTZ DEFAULT NULL,
    p_actor_id UUID DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_lease execution.leases%ROWTYPE;
    v_task tasks.tasks%ROWTYPE;
    v_req RECORD;
    v_op RECORD;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_eff_stop TIMESTAMPTZ;
    v_llm_reconciled INTEGER := 0;
    v_ops_reconciled INTEGER := 0;
BEGIN
    IF p_evidence_ref IS NULL OR length(TRIM(p_evidence_ref)) = 0 THEN
        RAISE EXCEPTION 'CANCELLATION_EVIDENCE_REQUIRED';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    SELECT *
    INTO v_lease
    FROM execution.leases
    WHERE execution_id = p_execution
      AND lease_epoch = p_epoch
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_LEASE_NOT_FOUND';
    END IF;

    SELECT *
    INTO v_task
    FROM tasks.tasks
    WHERE project_id = v_lease.project_id
      AND task_id = v_lease.task_id
    FOR UPDATE;

    IF NOT FOUND OR v_task.status <> 'CANCELLED' THEN
        RAISE EXCEPTION 'TASK_NOT_CANCELLED';
    END IF;

    IF v_lease.state = 'RELEASED' AND v_lease.released_at IS NOT NULL THEN
        RETURN jsonb_build_object(
            'status', 'CANCELLATION_ALREADY_FINALIZED',
            'execution_id', p_execution,
            'task_id', v_task.task_id,
            'resources_released', TRUE
        );
    END IF;

    IF v_lease.state = 'ACTIVE' THEN
        UPDATE execution.leases
        SET state = 'STOPPING'
        WHERE execution_id = p_execution
          AND lease_epoch = p_epoch;
    END IF;

    -- 1. Reconcile any unresolved LLM requests
    FOR v_req IN
        SELECT request_id, status::TEXT AS status_txt
        FROM llm.requests
        WHERE execution_id = p_execution
          AND status IN ('PENDING', 'DEFERRED', 'RESERVED', 'IN_PROGRESS', 'RECONCILING')
        ORDER BY created_at
    LOOP
        IF v_req.status_txt IN ('PENDING', 'DEFERRED', 'RESERVED') THEN
            PERFORM llm.reconcile_uncertain_inference_admin(
                v_req.request_id,
                'CONFIRMED_NOT_SENT',
                'Cancelled safely: ' || TRIM(p_evidence_ref),
                NULL,
                NULL,
                TRUE
            );
        ELSE
            PERFORM llm.reconcile_uncertain_inference_admin(
                v_req.request_id,
                'CONFIRMED_CONSUMED',
                'Cancelled while in flight: ' || TRIM(p_evidence_ref),
                0,
                0,
                TRUE
            );
        END IF;
        v_llm_reconciled := v_llm_reconciled + 1;
    END LOOP;

    -- 2. Reconcile or cancel any unresolved tool operations
    FOR v_op IN
        SELECT operation_id, status
        FROM execution.operations
        WHERE execution_id = p_execution
          AND status IN ('PLANNED', 'IN_PROGRESS', 'UNCERTAIN', 'RECONCILING')
        ORDER BY created_at
        FOR UPDATE
    LOOP
        IF v_op.status = 'PLANNED' THEN
            UPDATE execution.operations
            SET status = 'CANCELLED',
                updated_at = v_now,
                verification_evidence = verification_evidence || jsonb_build_object(
                    'cancelled_by', current_user,
                    'cancelled_at', v_now,
                    'evidence_ref', TRIM(p_evidence_ref)
                )
            WHERE operation_id = v_op.operation_id;
        ELSE
            IF v_op.status = 'IN_PROGRESS' THEN
                UPDATE execution.operations
                SET status = 'RECONCILING',
                    updated_at = v_now
                WHERE operation_id = v_op.operation_id;
            END IF;
            PERFORM execution.reconcile_tool_operation_admin(
                v_op.operation_id,
                'FAILED',
                'Cancelled safely: ' || TRIM(p_evidence_ref),
                NULL
            );
        END IF;
        v_ops_reconciled := v_ops_reconciled + 1;
    END LOOP;

    -- 3. Release any remaining cache claims or inference slots
    UPDATE llm.cache_claims
    SET released_at = v_now
    WHERE execution_id = p_execution
      AND released_at IS NULL;

    UPDATE execution.slots
    SET execution_id = NULL,
        lease_epoch = NULL,
        claimed_at = NULL
    WHERE execution_id = p_execution
      AND kind IN ('LOCAL', 'ONLINE');

    -- 4. Insert verified release evidence and release lease + AGENT slot
    v_eff_stop := GREATEST(COALESCE(p_stopped_at, v_now), v_lease.created_at);

    INSERT INTO execution.release_evidence (
        execution_id, lease_epoch, stopped_at, effects_reconciled, evidence_ref, verified_by, verified_at
    )
    VALUES (
        p_execution,
        p_epoch,
        v_eff_stop,
        TRUE,
        'Safe cancellation verified: ' || TRIM(p_evidence_ref),
        session_user,
        v_now
    )
    ON CONFLICT (execution_id, lease_epoch) DO UPDATE
    SET stopped_at = GREATEST(EXCLUDED.stopped_at, execution.release_evidence.stopped_at),
        effects_reconciled = TRUE,
        evidence_ref = EXCLUDED.evidence_ref,
        verified_by = EXCLUDED.verified_by,
        verified_at = v_now
    WHERE execution.release_evidence.consumed_at IS NULL;

    PERFORM execution.release_verified_attempt(p_execution, p_epoch);

    UPDATE tasks.tasks
    SET waiting_reason = 'CANCELLED_SAFELY',
        next_eligible_at = NULL,
        eligible_since = NULL
    WHERE project_id = v_task.project_id
      AND task_id = v_task.task_id;

    INSERT INTO security.audit_logs (
        project_id, user_id, correlation_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_task.project_id,
        p_actor_id,
        v_task.correlation_id,
        'TASK_CANCELLATION_FINALIZED',
        'EXECUTION',
        p_execution::TEXT,
        'ALLOWED',
        jsonb_build_object(
            'task_id', v_task.task_id,
            'lease_epoch', p_epoch,
            'llm_requests_reconciled', v_llm_reconciled,
            'operations_reconciled', v_ops_reconciled,
            'evidence_ref', TRIM(p_evidence_ref)
        )
    );

    RETURN jsonb_build_object(
        'status', 'CANCELLATION_FINALIZED',
        'execution_id', p_execution,
        'task_id', v_task.task_id,
        'task_status', 'CANCELLED',
        'llm_requests_reconciled', v_llm_reconciled,
        'operations_reconciled', v_ops_reconciled,
        'resources_released', TRUE
    );
END;
$function$;


-- ============================================================================
-- 3. TASK RECOVERY & GENERALIZED WF-13 VERIFICATION
-- ============================================================================

CREATE OR REPLACE FUNCTION execution.recover_stalled_execution_admin(
    p_execution UUID,
    p_epoch BIGINT,
    p_evidence_ref TEXT,
    p_stopped_at TIMESTAMPTZ DEFAULT NULL,
    p_llm_resolution TEXT DEFAULT 'CONFIRMED_CONSUMED',
    p_op_resolution TEXT DEFAULT 'FAILED',
    p_actor_id UUID DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_lease execution.leases%ROWTYPE;
    v_task tasks.tasks%ROWTYPE;
    v_req RECORD;
    v_op RECORD;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_eff_stop TIMESTAMPTZ;
    v_llm_reconciled INTEGER := 0;
    v_ops_reconciled INTEGER := 0;
    v_finalize_res JSONB;
    v_mode TEXT;
BEGIN
    IF p_evidence_ref IS NULL OR length(TRIM(p_evidence_ref)) = 0 THEN
        RAISE EXCEPTION 'RECOVERY_EVIDENCE_REQUIRED';
    END IF;

    IF p_llm_resolution NOT IN ('CONFIRMED_NOT_SENT', 'CONFIRMED_CONSUMED') THEN
        RAISE EXCEPTION 'INVALID_LLM_RESOLUTION';
    END IF;

    IF p_op_resolution NOT IN ('VERIFIED', 'FAILED', 'COMPENSATED') THEN
        RAISE EXCEPTION 'INVALID_OPERATION_RESOLUTION';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    SELECT *
    INTO v_lease
    FROM execution.leases
    WHERE execution_id = p_execution
      AND lease_epoch = p_epoch
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_LEASE_NOT_FOUND';
    END IF;

    SELECT *
    INTO v_task
    FROM tasks.tasks
    WHERE project_id = v_lease.project_id
      AND task_id = v_lease.task_id
    FOR UPDATE;

    IF v_task.status = 'CANCELLED' THEN
        RETURN execution.finalize_task_cancellation(
            p_execution, p_epoch, p_evidence_ref, p_stopped_at, p_actor_id
        );
    END IF;

    IF v_lease.state = 'RELEASED' AND v_lease.released_at IS NOT NULL THEN
        RETURN jsonb_build_object(
            'status', 'EXECUTION_ALREADY_RELEASED',
            'execution_id', p_execution,
            'task_id', v_task.task_id,
            'task_status', v_task.status,
            'resources_released', TRUE
        );
    END IF;

    IF v_lease.state = 'ACTIVE' THEN
        UPDATE execution.leases
        SET state = 'RECONCILING'
        WHERE execution_id = p_execution
          AND lease_epoch = p_epoch;
        v_lease.state := 'RECONCILING';
    END IF;

    -- 1. Reconcile any unresolved LLM requests
    FOR v_req IN
        SELECT request_id, status::TEXT AS status_txt
        FROM llm.requests
        WHERE execution_id = p_execution
          AND status IN ('PENDING', 'DEFERRED', 'RESERVED', 'IN_PROGRESS', 'RECONCILING')
        ORDER BY created_at
    LOOP
        IF v_req.status_txt IN ('PENDING', 'DEFERRED')
            OR (p_llm_resolution = 'CONFIRMED_NOT_SENT' AND v_req.status_txt IN ('RESERVED', 'RECONCILING'))
        THEN
            PERFORM llm.reconcile_uncertain_inference_admin(
                v_req.request_id,
                'CONFIRMED_NOT_SENT',
                'Recovered: ' || TRIM(p_evidence_ref),
                NULL,
                NULL,
                TRUE
            );
        ELSE
            PERFORM llm.reconcile_uncertain_inference_admin(
                v_req.request_id,
                'CONFIRMED_CONSUMED',
                'Recovered: ' || TRIM(p_evidence_ref),
                0,
                0,
                TRUE
            );
        END IF;
        v_llm_reconciled := v_llm_reconciled + 1;
    END LOOP;

    -- 2. Reconcile any unresolved tool operations
    FOR v_op IN
        SELECT operation_id, status
        FROM execution.operations
        WHERE execution_id = p_execution
          AND status IN ('PLANNED', 'IN_PROGRESS', 'UNCERTAIN', 'RECONCILING')
        ORDER BY created_at
        FOR UPDATE
    LOOP
        IF v_op.status = 'PLANNED' THEN
            UPDATE execution.operations
            SET status = 'CANCELLED',
                updated_at = v_now
            WHERE operation_id = v_op.operation_id;
        ELSE
            IF v_op.status = 'IN_PROGRESS' THEN
                UPDATE execution.operations
                SET status = 'RECONCILING',
                    updated_at = v_now
                WHERE operation_id = v_op.operation_id;
            END IF;
            PERFORM execution.reconcile_tool_operation_admin(
                v_op.operation_id,
                p_op_resolution,
                'Recovered: ' || TRIM(p_evidence_ref),
                NULL
            );
        END IF;
        v_ops_reconciled := v_ops_reconciled + 1;
    END LOOP;

    -- 3. Release lingering cache claims & inference slots
    UPDATE llm.cache_claims
    SET released_at = v_now
    WHERE execution_id = p_execution
      AND released_at IS NULL;

    UPDATE execution.slots
    SET execution_id = NULL,
        lease_epoch = NULL,
        claimed_at = NULL
    WHERE execution_id = p_execution
      AND kind IN ('LOCAL', 'ONLINE');

    -- 4. Record verified release evidence
    v_eff_stop := GREATEST(COALESCE(p_stopped_at, v_now), v_lease.created_at);

    INSERT INTO execution.release_evidence (
        execution_id, lease_epoch, stopped_at, effects_reconciled, evidence_ref, verified_by, verified_at
    )
    VALUES (
        p_execution,
        p_epoch,
        v_eff_stop,
        TRUE,
        'Recovery verified: ' || TRIM(p_evidence_ref),
        session_user,
        v_now
    )
    ON CONFLICT (execution_id, lease_epoch) DO UPDATE
    SET stopped_at = GREATEST(EXCLUDED.stopped_at, execution.release_evidence.stopped_at),
        effects_reconciled = TRUE,
        evidence_ref = EXCLUDED.evidence_ref,
        verified_by = EXCLUDED.verified_by,
        verified_at = v_now
    WHERE execution.release_evidence.consumed_at IS NULL;

    -- 5. Finalize: crashed mid-flight vs result already processed
    IF v_task.status IN ('ASSIGNED', 'IN_PROGRESS') THEN
        IF v_lease.state <> 'RECONCILING' THEN
            UPDATE execution.leases
            SET state = 'RECONCILING'
            WHERE execution_id = p_execution
              AND lease_epoch = p_epoch;
        END IF;

        IF NOT EXISTS (
            SELECT 1
            FROM observability.errors
            WHERE execution_id = p_execution
              AND error_code IN ('LEASE_EXPIRED', 'EXECUTION_ERROR')
        ) THEN
            INSERT INTO observability.errors (
                project_id, task_id, execution_id, correlation_id,
                error_code, error_category, error_message, retryable, evidence
            )
            VALUES (
                v_task.project_id,
                v_task.task_id,
                p_execution,
                v_task.correlation_id,
                'EXECUTION_ERROR',
                'EXECUTION',
                'Operator-verified execution recovery: ' || TRIM(p_evidence_ref),
                FALSE,
                jsonb_build_object('lease_epoch', p_epoch, 'evidence_ref', TRIM(p_evidence_ref))
            );
        END IF;

        v_finalize_res := execution.finalize_reconciled_failure(p_execution, p_epoch);
        v_mode := 'FINALIZED_RECONCILED_FAILURE';
    ELSE
        PERFORM execution.release_verified_attempt(p_execution, p_epoch);
        v_finalize_res := jsonb_build_object(
            'status', 'RESOURCES_RELEASED',
            'task_status', v_task.status,
            'resources_released', TRUE
        );
        v_mode := 'RELEASED_POST_RESULT_LEASE';
    END IF;

    SELECT status INTO v_task.status FROM tasks.tasks WHERE task_id = v_task.task_id;

    INSERT INTO security.audit_logs (
        project_id, user_id, correlation_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_task.project_id,
        p_actor_id,
        v_task.correlation_id,
        'TASK_EXECUTION_RECOVERED',
        'EXECUTION',
        p_execution::TEXT,
        'ALLOWED',
        jsonb_build_object(
            'task_id', v_task.task_id,
            'lease_epoch', p_epoch,
            'mode', v_mode,
            'task_status', v_task.status,
            'llm_requests_reconciled', v_llm_reconciled,
            'operations_reconciled', v_ops_reconciled,
            'evidence_ref', TRIM(p_evidence_ref)
        )
    );

    RETURN jsonb_build_object(
        'status', 'EXECUTION_RECOVERED',
        'mode', v_mode,
        'execution_id', p_execution,
        'task_id', v_task.task_id,
        'task_status', v_task.status,
        'failure_id', v_finalize_res->>'failure_id',
        'llm_requests_reconciled', v_llm_reconciled,
        'operations_reconciled', v_ops_reconciled,
        'resources_released', TRUE
    );
END;
$function$;


CREATE OR REPLACE FUNCTION execution.find_verifiable_execution_attempt()
RETURNS JSONB
LANGUAGE sql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
    SELECT jsonb_build_object(
        'execution_id', l.execution_id,
        'lease_epoch', l.lease_epoch,
        'role_code', l.role_code,
        'workflow_code', s.workflow_code,
        'agent_execution_id', s.agent_execution_id,
        'agent_workflow_id', s.workflow_id,
        'parent_execution_id', substring(l.owner_id FROM 7),
        'parent_workflow_id', w.n8n_workflow_id,
        'has_processed_result', (r.processed_at IS NOT NULL),
        'task_status', t.status::TEXT,
        'lease_state', l.state
    )
    FROM execution.leases l
    JOIN execution.agent_starts s
        ON s.execution_id = l.execution_id
       AND s.lease_epoch = l.lease_epoch
    JOIN tasks.tasks t
        ON t.project_id = l.project_id
       AND t.task_id = l.task_id
    JOIN agents.workflows w
        ON w.workflow_code = 'WF-00'
    LEFT JOIN execution.task_results r
        ON r.execution_id = l.execution_id
       AND r.lease_epoch = l.lease_epoch
    WHERE l.state IN ('STOPPING', 'RECONCILING')
      AND l.released_at IS NULL
      AND l.owner_id ~ '^WF-00:[A-Za-z0-9_-]+$'
      AND w.n8n_workflow_id IS NOT NULL
      AND (
          r.processed_at IS NOT NULL
          OR (l.state = 'RECONCILING' AND t.status IN ('ASSIGNED', 'IN_PROGRESS'))
          OR t.status = 'CANCELLED'
      )
      AND NOT EXISTS (
          SELECT 1 FROM execution.operations op
          WHERE op.execution_id = l.execution_id
            AND op.status IN ('PLANNED', 'IN_PROGRESS', 'UNCERTAIN', 'RECONCILING')
      )
      AND NOT EXISTS (
          SELECT 1 FROM llm.requests req
          WHERE req.execution_id = l.execution_id
            AND req.status IN ('PENDING', 'DEFERRED', 'RESERVED', 'IN_PROGRESS', 'RECONCILING')
      )
      AND NOT EXISTS (
          SELECT 1 FROM llm.reservations res
          JOIN llm.requests req ON req.request_id = res.request_id
          WHERE req.execution_id = l.execution_id
            AND res.status IN ('RESERVED', 'RECONCILING')
      )
      AND NOT EXISTS (
          SELECT 1 FROM llm.cache_claims cc
          WHERE cc.execution_id = l.execution_id
            AND cc.released_at IS NULL
      )
      AND NOT EXISTS (
          SELECT 1 FROM execution.slots sl
          WHERE sl.execution_id = l.execution_id
            AND sl.kind IN ('LOCAL', 'ONLINE')
      )
    ORDER BY COALESCE(r.processed_at, l.heartbeat_at), l.execution_id
    LIMIT 1;
$function$;


CREATE OR REPLACE FUNCTION execution.finalize_verified_attempt(
    p_execution UUID,
    p_epoch BIGINT,
    p_agent JSONB,
    p_parent JSONB
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    l execution.leases%ROWTYPE;
    t tasks.tasks%ROWTYPE;
    s execution.agent_starts%ROWTYPE;
    r execution.task_results%ROWTYPE;
    v_has_result BOOLEAN := FALSE;
    v_parent_workflow TEXT;
    v_agent_stop TIMESTAMPTZ;
    v_parent_stop TIMESTAMPTZ;
    v_agent_status TEXT;
    v_parent_status TEXT;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_eff_stop TIMESTAMPTZ;
    v_evidence TEXT;
    v_final_res JSONB;
BEGIN
    SELECT * INTO l
    FROM execution.leases
    WHERE execution_id = p_execution
      AND lease_epoch = p_epoch
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_LEASE_NOT_FOUND';
    END IF;

    SELECT * INTO t
    FROM tasks.tasks
    WHERE project_id = l.project_id
      AND task_id = l.task_id
    FOR UPDATE;

    IF l.state = 'RELEASED' AND l.released_at IS NOT NULL THEN
        RETURN jsonb_build_object(
            'status', 'EXECUTION_ALREADY_RELEASED',
            'execution_id', p_execution,
            'task_id', t.task_id,
            'task_status', t.status
        );
    END IF;

    IF l.state NOT IN ('STOPPING', 'RECONCILING') THEN
        RAISE EXCEPTION 'EXECUTION_NOT_READY_FOR_VERIFICATION';
    END IF;

    SELECT * INTO s
    FROM execution.agent_starts
    WHERE execution_id = p_execution
      AND lease_epoch = p_epoch;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'AGENT_EXECUTION_NOT_FOUND';
    END IF;

    SELECT * INTO r
    FROM execution.task_results
    WHERE execution_id = p_execution
      AND lease_epoch = p_epoch;
    v_has_result := FOUND AND r.processed_at IS NOT NULL;

    SELECT n8n_workflow_id INTO v_parent_workflow
    FROM agents.workflows
    WHERE workflow_code = 'WF-00';

    v_agent_status := p_agent->>'status';
    v_parent_status := p_parent->>'status';

    IF l.owner_id !~ '^WF-00:[A-Za-z0-9_-]+$'
        OR v_parent_workflow IS NULL
        OR p_agent->>'id' IS DISTINCT FROM s.agent_execution_id
        OR p_agent->>'workflowId' IS DISTINCT FROM s.workflow_id
        OR p_parent->>'id' IS DISTINCT FROM substring(l.owner_id FROM 7)
        OR p_parent->>'workflowId' IS DISTINCT FROM v_parent_workflow
        OR v_agent_status NOT IN ('success', 'error', 'canceled', 'crashed')
        OR v_parent_status NOT IN ('success', 'error', 'canceled', 'crashed')
        OR (v_agent_status = 'success' AND p_agent->'finished' IS DISTINCT FROM 'true'::JSONB)
        OR (v_parent_status = 'success' AND p_parent->'finished' IS DISTINCT FROM 'true'::JSONB)
    THEN
        RAISE EXCEPTION 'EXECUTION_COMPLETION_NOT_VERIFIED';
    END IF;

    v_agent_stop := (p_agent->>'stoppedAt')::TIMESTAMPTZ;
    v_parent_stop := (p_parent->>'stoppedAt')::TIMESTAMPTZ;

    IF v_agent_stop IS NULL
        OR v_parent_stop IS NULL
        OR v_agent_stop > v_now + INTERVAL '5 seconds'
        OR v_parent_stop > v_now + INTERVAL '5 seconds'
    THEN
        RAISE EXCEPTION 'INVALID_STOP_EVIDENCE';
    END IF;

    v_eff_stop := GREATEST(v_agent_stop, v_parent_stop, l.created_at);
    v_evidence := 'n8n API verified: agent=' || s.agent_execution_id || ' (' || v_agent_status || '), parent=' || substring(l.owner_id FROM 7) || ' (' || v_parent_status || ')';

    IF t.status = 'CANCELLED' THEN
        RETURN execution.finalize_task_cancellation(p_execution, p_epoch, v_evidence, v_eff_stop, NULL);
    END IF;

    INSERT INTO execution.release_evidence (
        execution_id, lease_epoch, stopped_at, effects_reconciled, evidence_ref, verified_by, verified_at
    )
    VALUES (
        p_execution, p_epoch, v_eff_stop, TRUE, v_evidence, session_user, v_now
    )
    ON CONFLICT (execution_id, lease_epoch) DO NOTHING;

    IF v_has_result THEN
        PERFORM execution.release_verified_attempt(p_execution, p_epoch);

        -- Preserve controlled PM smoke test auto-completion
        IF t.instruction = 'AGENCY_ORCHESTRATOR_SMOKE_TEST'
            AND l.role_code = 'PM'
            AND t.status = 'VALIDATING'
            AND r.result_status = 'SUCCESS'
        THEN
            UPDATE tasks.tasks
            SET status = 'COMPLETED',
                waiting_reason = NULL,
                completed_at = v_now
            WHERE project_id = t.project_id
              AND task_id = t.task_id;
            t.status := 'COMPLETED';
        END IF;

        INSERT INTO security.audit_logs (
            project_id, correlation_id, action, resource_type, resource_id, outcome, details
        )
        VALUES (
            t.project_id,
            t.correlation_id,
            'EXECUTION_VERIFIED_AND_RELEASED',
            'EXECUTION',
            p_execution::TEXT,
            'ALLOWED',
            jsonb_build_object(
                'task_id', t.task_id,
                'role_code', l.role_code,
                'workflow_code', s.workflow_code,
                'task_status', t.status
            )
        );

        RETURN jsonb_build_object(
            'status', 'EXECUTION_VERIFIED_AND_RELEASED',
            'execution_id', p_execution,
            'task_id', t.task_id,
            'task_status', t.status,
            'resources_released', TRUE
        );
    END IF;

    -- No processed result: finalize reconciled failure
    IF l.state <> 'RECONCILING' THEN
        UPDATE execution.leases
        SET state = 'RECONCILING'
        WHERE execution_id = p_execution
          AND lease_epoch = p_epoch;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM observability.errors
        WHERE execution_id = p_execution
          AND error_code IN ('LEASE_EXPIRED', 'EXECUTION_ERROR')
    ) THEN
        INSERT INTO observability.errors (
            project_id, task_id, execution_id, correlation_id,
            error_code, error_category, error_message, retryable, evidence
        )
        VALUES (
            t.project_id, t.task_id, p_execution, t.correlation_id,
            'EXECUTION_ERROR', 'EXECUTION',
            'n8n execution terminated without processed task result (' || v_agent_status || '/' || v_parent_status || ')',
            FALSE,
            jsonb_build_object('agent', p_agent, 'parent', p_parent)
        );
    END IF;

    v_final_res := execution.finalize_reconciled_failure(p_execution, p_epoch);

    INSERT INTO security.audit_logs (
        project_id, correlation_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        t.project_id,
        t.correlation_id,
        'RECONCILED_EXECUTION_FINALIZED',
        'EXECUTION',
        p_execution::TEXT,
        'ALLOWED',
        v_final_res
    );

    RETURN v_final_res;
END;
$function$;


-- ============================================================================
-- 4. CONTROLLED RETRIES & FAILURE CLOSURE
-- ============================================================================

CREATE OR REPLACE FUNCTION execution.retry_task_admin(
    p_task_id UUID,
    p_reason TEXT,
    p_actor_id UUID DEFAULT NULL,
    p_delay_seconds INTEGER DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_task tasks.tasks%ROWTYPE;
    v_last_lease execution.leases%ROWTYPE;
    v_failure execution.failed_tasks%ROWTYPE;
    v_has_lease BOOLEAN := FALSE;
    v_has_failure BOOLEAN := FALSE;
    v_attempts INTEGER := 0;
    v_delay INTEGER;
    v_next TIMESTAMPTZ;
    v_now TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF p_reason IS NULL OR length(TRIM(p_reason)) NOT BETWEEN 1 AND 500 THEN
        RAISE EXCEPTION 'RETRY_REASON_REQUIRED';
    END IF;

    IF p_delay_seconds IS NOT NULL AND p_delay_seconds NOT BETWEEN 0 AND 86400 THEN
        RAISE EXCEPTION 'INVALID_RETRY_DELAY';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    SELECT *
    INTO v_task
    FROM tasks.tasks
    WHERE task_id = p_task_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TASK_NOT_FOUND';
    END IF;

    IF v_task.status NOT IN ('FAILED', 'TIMED_OUT', 'REJECTED', 'BLOCKED') THEN
        RAISE EXCEPTION 'TASK_NOT_ELIGIBLE_FOR_RETRY';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM execution.leases
        WHERE task_id = p_task_id
          AND released_at IS NULL
    ) THEN
        RAISE EXCEPTION 'EXECUTION_NOT_SAFELY_RELEASED';
    END IF;

    SELECT COALESCE(MAX(attempt), 0)
    INTO v_attempts
    FROM execution.leases
    WHERE task_id = p_task_id;

    IF v_attempts >= 3 THEN
        RAISE EXCEPTION 'RETRY_LIMIT_REACHED';
    END IF;

    SELECT *
    INTO v_last_lease
    FROM execution.leases
    WHERE task_id = p_task_id
    ORDER BY attempt DESC, lease_epoch DESC
    LIMIT 1
    FOR UPDATE;
    v_has_lease := FOUND;

    IF v_has_lease THEN
        IF v_last_lease.state <> 'RELEASED' OR v_last_lease.released_at IS NULL THEN
            RAISE EXCEPTION 'EXECUTION_NOT_SAFELY_RELEASED';
        END IF;

        IF NOT EXISTS (
            SELECT 1
            FROM execution.release_evidence
            WHERE execution_id = v_last_lease.execution_id
              AND lease_epoch = v_last_lease.lease_epoch
              AND effects_reconciled
              AND consumed_at IS NOT NULL
        ) THEN
            RAISE EXCEPTION 'VERIFIED_RELEASE_REQUIRED';
        END IF;
    END IF;

    v_delay := COALESCE(
        p_delay_seconds,
        CASE WHEN v_attempts <= 1 THEN 30 ELSE 60 END
    );
    v_next := CASE WHEN v_delay = 0 THEN NULL ELSE v_now + make_interval(secs => v_delay) END;

    IF v_task.deadline_at IS NOT NULL AND COALESCE(v_next, v_now) >= v_task.deadline_at THEN
        RAISE EXCEPTION 'RETRY_EXCEEDS_TASK_DEADLINE';
    END IF;

    SELECT *
    INTO v_failure
    FROM execution.failed_tasks
    WHERE project_id = v_task.project_id
      AND task_id = v_task.task_id
      AND status IN ('PENDING_REVIEW', 'UNDER_INVESTIGATION', 'AUTHORIZED')
    ORDER BY created_at DESC
    LIMIT 1
    FOR UPDATE;
    v_has_failure := FOUND;

    IF v_has_failure AND v_failure.redrive_count >= 2 THEN
        RAISE EXCEPTION 'RETRY_LIMIT_REACHED';
    END IF;

    UPDATE tasks.tasks
    SET status = 'PENDING',
        waiting_reason = CASE WHEN v_delay = 0 THEN NULL ELSE 'RETRY_BACKOFF' END,
        next_eligible_at = v_next
    WHERE project_id = v_task.project_id
      AND task_id = v_task.task_id;

    IF v_has_failure THEN
        UPDATE execution.failed_tasks
        SET status = 'REDRIVEN',
            redrive_count = redrive_count + 1,
            resolved_at = v_now,
            failure_details = failure_details || jsonb_build_object(
                'retryable', TRUE,
                'retry_approval', jsonb_build_object(
                    'reason', TRIM(p_reason),
                    'approved_by', COALESCE(p_actor_id::TEXT, current_user),
                    'approved_at', v_now,
                    'delay_seconds', v_delay
                )
            )
        WHERE failure_id = v_failure.failure_id;
    END IF;

    PERFORM tasks.refresh_queue_eligibility();

    INSERT INTO security.audit_logs (
        project_id, user_id, correlation_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_task.project_id,
        p_actor_id,
        v_task.correlation_id,
        'TASK_RETRY_AUTHORIZED',
        'TASK',
        v_task.task_id::TEXT,
        'ALLOWED',
        jsonb_build_object(
            'previous_status', v_task.status,
            'prior_attempts', v_attempts,
            'next_attempt', v_attempts + 1,
            'delay_seconds', v_delay,
            'next_eligible_at', v_next,
            'failure_id', CASE WHEN v_has_failure THEN v_failure.failure_id ELSE NULL END,
            'reason', TRIM(p_reason)
        )
    );

    RETURN jsonb_build_object(
        'status', 'TASK_REQUEUED_FOR_RETRY',
        'task_id', v_task.task_id,
        'previous_status', v_task.status,
        'task_status', 'PENDING',
        'prior_attempts', v_attempts,
        'next_attempt', v_attempts + 1,
        'delay_seconds', v_delay,
        'next_eligible_at', v_next,
        'failure_id', CASE WHEN v_has_failure THEN v_failure.failure_id ELSE NULL END
    );
END;
$function$;


CREATE OR REPLACE FUNCTION execution.close_failed_task(
    p_failure_id UUID,
    p_reason TEXT,
    p_actor_id UUID DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE
    v_failure execution.failed_tasks%ROWTYPE;
    v_now TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF p_reason IS NULL OR length(TRIM(p_reason)) NOT BETWEEN 1 AND 500 THEN
        RAISE EXCEPTION 'CLOSE_REASON_REQUIRED';
    END IF;

    IF p_actor_id IS NOT NULL THEN
        PERFORM 1 FROM security.users WHERE user_id = p_actor_id AND is_enabled = TRUE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'INVALID_ACTOR';
        END IF;
    END IF;

    SELECT *
    INTO v_failure
    FROM execution.failed_tasks
    WHERE failure_id = p_failure_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'FAILURE_RECORD_NOT_FOUND';
    END IF;

    IF v_failure.status NOT IN ('PENDING_REVIEW', 'UNDER_INVESTIGATION', 'AUTHORIZED') THEN
        RAISE EXCEPTION 'FAILURE_NOT_CLOSABLE';
    END IF;

    UPDATE execution.failed_tasks
    SET status = 'CLOSED',
        resolved_at = v_now,
        failure_details = failure_details || jsonb_build_object(
            'closed_reason', TRIM(p_reason),
            'closed_by', COALESCE(p_actor_id::TEXT, current_user),
            'closed_at', v_now
        )
    WHERE failure_id = p_failure_id;

    INSERT INTO security.audit_logs (
        project_id, user_id, action, resource_type, resource_id, outcome, details
    )
    VALUES (
        v_failure.project_id,
        p_actor_id,
        'FAILED_TASK_CLOSED',
        'FAILURE',
        p_failure_id::TEXT,
        'ALLOWED',
        jsonb_build_object('task_id', v_failure.task_id, 'reason', TRIM(p_reason))
    );

    RETURN jsonb_build_object(
        'status', 'FAILURE_CLOSED',
        'failure_id', p_failure_id,
        'task_id', v_failure.task_id,
        'closed_at', v_now
    );
END;
$function$;


-- ============================================================================
-- 5. GRANTS FOR WF-13 (agency_error_handler)
-- ============================================================================

REVOKE ALL ON FUNCTION approvals.request_task_approval(UUID, UUID, TEXT, TEXT, TEXT, TEXT, UUID, UUID, JSONB, INTEGER) FROM PUBLIC;
REVOKE ALL ON FUNCTION approvals.decide_approval(UUID, UUID, TEXT, TEXT, TEXT, BOOLEAN) FROM PUBLIC;
REVOKE ALL ON FUNCTION approvals.consume_approval(UUID, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION approvals.revoke_approval(UUID, UUID, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION approvals.expire_stale_approvals() FROM PUBLIC;
REVOKE ALL ON FUNCTION execution.request_task_cancellation(UUID, TEXT, UUID, BOOLEAN) FROM PUBLIC;
REVOKE ALL ON FUNCTION execution.finalize_task_cancellation(UUID, BIGINT, TEXT, TIMESTAMPTZ, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION execution.recover_stalled_execution_admin(UUID, BIGINT, TEXT, TIMESTAMPTZ, TEXT, TEXT, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION execution.find_verifiable_execution_attempt() FROM PUBLIC;
REVOKE ALL ON FUNCTION execution.finalize_verified_attempt(UUID, BIGINT, JSONB, JSONB) FROM PUBLIC;
REVOKE ALL ON FUNCTION execution.retry_task_admin(UUID, TEXT, UUID, INTEGER) FROM PUBLIC;
REVOKE ALL ON FUNCTION execution.close_failed_task(UUID, TEXT, UUID) FROM PUBLIC;

GRANT USAGE ON SCHEMA approvals TO agency_error_handler;
GRANT EXECUTE ON FUNCTION approvals.expire_stale_approvals() TO agency_error_handler;
GRANT EXECUTE ON FUNCTION execution.find_verifiable_execution_attempt() TO agency_error_handler;
GRANT EXECUTE ON FUNCTION execution.finalize_verified_attempt(UUID, BIGINT, JSONB, JSONB) TO agency_error_handler;

COMMIT;
