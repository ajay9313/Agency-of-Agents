CREATE FUNCTION execution.finalize_reconciled_failure(
    p_execution UUID,
    p_epoch BIGINT
)
RETURNS JSONB
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_lease execution.leases%ROWTYPE;
    v_task tasks.tasks%ROWTYPE;
    v_target tasks.task_state;
    v_error_code TEXT;
    v_failure UUID;
BEGIN
    SELECT *
    INTO v_lease
    FROM execution.leases
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_LEASE_NOT_FOUND';
    END IF;

    IF v_lease.state = 'RELEASED' THEN
        SELECT failure_id
        INTO v_failure
        FROM execution.failed_tasks
        WHERE execution_id = p_execution
            AND failure_details @>
                '{"reconciliation_verified": true}'::JSONB;

        IF FOUND THEN
            RETURN jsonb_build_object(
                'status', 'FAILURE_ALREADY_FINALIZED',
                'failure_id', v_failure
            );
        END IF;
    END IF;

    IF v_lease.state <> 'RECONCILING'
        OR v_lease.released_at IS NOT NULL
    THEN
        RAISE EXCEPTION 'RECONCILIATION_REQUIRED';
    END IF;

    IF EXISTS (
        SELECT 1 FROM execution.task_results
        WHERE execution_id = p_execution
    ) THEN
        RAISE EXCEPTION 'EXISTING_RESULT_REQUIRES_REVIEW';
    END IF;

    SELECT *
    INTO v_task
    FROM tasks.tasks
    WHERE project_id = v_lease.project_id
        AND task_id = v_lease.task_id
    FOR UPDATE;

    IF NOT FOUND OR v_task.status NOT IN (
        'ASSIGNED', 'IN_PROGRESS'
    ) THEN
        RAISE EXCEPTION 'INVALID_RECOVERY_TASK_STATE';
    END IF;

    SELECT error_code
    INTO v_error_code
    FROM observability.errors
    WHERE execution_id = p_execution
        AND error_code IN (
            'LEASE_EXPIRED',
            'EXECUTION_ERROR'
        )
    ORDER BY
        CASE WHEN error_code = 'LEASE_EXPIRED'
            THEN 0 ELSE 1 END,
        created_at
    LIMIT 1;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'RECOVERY_ERROR_RECORD_REQUIRED';
    END IF;

    IF v_error_code = 'LEASE_EXPIRED' THEN
        v_target := 'TIMED_OUT';
    ELSE
        v_target := 'FAILED';
    END IF;

    UPDATE tasks.tasks
    SET status = v_target,
        waiting_reason = 'RECOVERY_REVIEW_REQUIRED',
        next_eligible_at = NULL
    WHERE project_id = v_lease.project_id
        AND task_id = v_lease.task_id;

    INSERT INTO execution.failed_tasks (
        project_id,
        task_id,
        execution_id,
        error_code,
        error_message,
        failure_details
    )
    VALUES (
        v_lease.project_id,
        v_lease.task_id,
        p_execution,
        v_error_code,
        'Interrupted execution requires failure review.',
        jsonb_build_object(
            'reconciliation_verified', TRUE,
            'retryable', FALSE,
            'lease_epoch', p_epoch
        )
    )
    RETURNING failure_id INTO v_failure;

    PERFORM execution.release_verified_attempt(
        p_execution,
        p_epoch
    );

    RETURN jsonb_build_object(
        'status', 'FAILURE_FINALIZED',
        'failure_id', v_failure,
        'execution_id', p_execution,
        'task_id', v_lease.task_id,
        'task_status', v_target,
        'resources_released', TRUE
    );
END;
$$;

REVOKE ALL ON FUNCTION
    execution.finalize_reconciled_failure(UUID, BIGINT)
FROM PUBLIC;
