CREATE FUNCTION execution.authorize_failure_retry(
    p_failure UUID,
    p_reason TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_failure execution.failed_tasks%ROWTYPE;
    v_lease execution.leases%ROWTYPE;
BEGIN
    IF p_reason IS NULL
        OR length(trim(p_reason)) NOT BETWEEN 1 AND 500
    THEN
        RAISE EXCEPTION 'RETRY_REASON_REQUIRED';
    END IF;

    SELECT *
    INTO v_failure
    FROM execution.failed_tasks
    WHERE failure_id = p_failure
    FOR UPDATE;

    IF NOT FOUND
        OR v_failure.status NOT IN (
            'PENDING_REVIEW', 'UNDER_INVESTIGATION'
        )
        OR v_failure.redrive_count <> 0
    THEN
        RAISE EXCEPTION 'FAILURE_NOT_ELIGIBLE_FOR_APPROVAL';
    END IF;

    SELECT *
    INTO v_lease
    FROM execution.leases
    WHERE execution_id = v_failure.execution_id
    FOR UPDATE;

    IF NOT FOUND
        OR v_lease.state <> 'RELEASED'
        OR v_lease.released_at IS NULL
    THEN
        RAISE EXCEPTION 'EXECUTION_NOT_SAFELY_RELEASED';
    END IF;

    IF v_lease.attempt >= 3 THEN
        RAISE EXCEPTION 'RETRY_LIMIT_REACHED';
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM execution.release_evidence
        WHERE execution_id = v_lease.execution_id
            AND lease_epoch = v_lease.lease_epoch
            AND effects_reconciled
            AND consumed_at IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'VERIFIED_RELEASE_REQUIRED';
    END IF;

    PERFORM 1
    FROM tasks.tasks
    WHERE project_id = v_failure.project_id
        AND task_id = v_failure.task_id
        AND status IN ('FAILED', 'TIMED_OUT')
    FOR UPDATE;

    IF NOT FOUND OR EXISTS (
        SELECT 1 FROM execution.leases
        WHERE task_id = v_failure.task_id
            AND (
                released_at IS NULL
                OR attempt > v_lease.attempt
            )
    ) THEN
        RAISE EXCEPTION 'TASK_NOT_ELIGIBLE_FOR_RETRY';
    END IF;

    UPDATE execution.failed_tasks
    SET status = 'AUTHORIZED',
        failure_details = failure_details ||
            jsonb_build_object(
                'retryable', TRUE,
                'retry_approval', jsonb_build_object(
                    'reason', p_reason,
                    'approved_by', current_user,
                    'approved_at', clock_timestamp()
                )
            )
    WHERE failure_id = p_failure;

    RETURN jsonb_build_object(
        'status', 'RETRY_AUTHORIZED',
        'failure_id', p_failure
    );
END;
$$;


CREATE FUNCTION execution.enqueue_authorized_retries()
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_failure execution.failed_tasks%ROWTYPE;
    v_lease execution.leases%ROWTYPE;
    v_task tasks.tasks%ROWTYPE;
    v_next TIMESTAMPTZ;
    v_count INTEGER := 0;
    v_blocked INTEGER := 0;
BEGIN
    FOR v_failure IN
        SELECT f.*
        FROM execution.failed_tasks f
        WHERE f.status = 'AUTHORIZED'
        ORDER BY f.created_at, f.failure_id
        LIMIT 20
        FOR UPDATE SKIP LOCKED
    LOOP
        SELECT *
        INTO v_lease
        FROM execution.leases
        WHERE execution_id = v_failure.execution_id
        FOR UPDATE;

        SELECT *
        INTO v_task
        FROM tasks.tasks
        WHERE project_id = v_failure.project_id
            AND task_id = v_failure.task_id
        FOR UPDATE;

        v_next := clock_timestamp() +
            CASE WHEN v_lease.attempt = 1
                THEN INTERVAL '30 seconds'
                ELSE INTERVAL '60 seconds'
            END;

        IF v_task.task_id IS NULL
            OR v_lease.execution_id IS NULL
            OR v_failure.redrive_count <> 0
            OR v_lease.state <> 'RELEASED'
            OR v_lease.released_at IS NULL
            OR v_lease.attempt >= 3
            OR v_task.status NOT IN ('FAILED', 'TIMED_OUT')
            OR v_failure.failure_details->'retryable'
                IS DISTINCT FROM 'true'::JSONB
            OR NOT (v_failure.failure_details ? 'retry_approval')
            OR (
                v_task.deadline_at IS NOT NULL
                AND v_task.deadline_at <= v_next
            )
            OR EXISTS (
                SELECT 1 FROM execution.leases
                WHERE task_id = v_task.task_id
                    AND (
                        released_at IS NULL
                        OR attempt > v_lease.attempt
                    )
            )
            OR NOT EXISTS (
                SELECT 1 FROM execution.release_evidence
                WHERE execution_id = v_lease.execution_id
                    AND lease_epoch = v_lease.lease_epoch
                    AND effects_reconciled
                    AND consumed_at IS NOT NULL
            )
        THEN
            UPDATE execution.failed_tasks
            SET status = 'UNDER_INVESTIGATION'
            WHERE failure_id = v_failure.failure_id;

            v_blocked := v_blocked + 1;
            CONTINUE;
        END IF;

        BEGIN
            UPDATE tasks.tasks
            SET status = 'PENDING',
                waiting_reason = 'RETRY_BACKOFF',
                next_eligible_at = v_next
            WHERE task_id = v_task.task_id
                AND project_id = v_task.project_id;

            UPDATE execution.failed_tasks
            SET status = 'REDRIVEN',
                redrive_count = redrive_count + 1,
                resolved_at = clock_timestamp()
            WHERE failure_id = v_failure.failure_id;

            v_count := v_count + 1;

        EXCEPTION WHEN check_violation THEN
            IF SQLERRM NOT IN (
                'PROJECT_QUEUE_LIMIT_REACHED',
                'SYSTEM_QUEUE_LIMIT_REACHED'
            ) THEN
                RAISE;
            END IF;

            v_blocked := v_blocked + 1;
        END;
    END LOOP;

    RETURN jsonb_build_object(
        'status', 'RETRY_CHECK_COMPLETED',
        'tasks_requeued', v_count,
        'tasks_blocked', v_blocked
    );
END;
$$;

REVOKE ALL ON FUNCTION
    execution.authorize_failure_retry(UUID, TEXT)
FROM PUBLIC;

REVOKE ALL ON FUNCTION
    execution.enqueue_authorized_retries()
FROM PUBLIC;

GRANT EXECUTE ON FUNCTION
    execution.enqueue_authorized_retries()
TO agency_error_handler;
