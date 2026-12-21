ALTER TABLE execution.task_results
ADD COLUMN processed_at TIMESTAMPTZ,
ADD COLUMN processed_task_state tasks.task_state,
ADD CONSTRAINT chk_result_processing
CHECK (
    (processed_at IS NULL) =
    (processed_task_state IS NULL)
);


CREATE FUNCTION execution.process_task_result(
    p_execution UUID,
    p_epoch BIGINT,
    p_owner_id TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_lease execution.leases%ROWTYPE;
    v_result execution.task_results%ROWTYPE;
    v_task tasks.tasks%ROWTYPE;
    v_target tasks.task_state;
    v_reason TEXT;
BEGIN
    IF p_owner_id IS NULL
        OR p_owner_id !~ '^[A-Za-z0-9_-]{1,100}$'
    THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_OWNER';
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

    IF v_lease.owner_id IS DISTINCT FROM
        ('WF-00:' || p_owner_id)
    THEN
        RAISE EXCEPTION 'INVALID_LEASE_OWNER';
    END IF;

    SELECT *
    INTO v_result
    FROM execution.task_results
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TASK_RESULT_NOT_FOUND';
    END IF;

    IF v_result.processed_at IS NOT NULL THEN
        RETURN jsonb_build_object(
            'status', 'RESULT_ALREADY_PROCESSED',
            'execution_id', p_execution,
            'task_id', v_lease.task_id,
            'result_status', v_result.result_status,
            'task_status', v_result.processed_task_state,
            'resource_release_required',
                v_lease.released_at IS NULL
        );
    END IF;

    IF v_lease.state <> 'ACTIVE'
        OR v_lease.released_at IS NOT NULL
        OR v_lease.expires_at <= clock_timestamp()
    THEN
        RAISE EXCEPTION
            'RESULT_PROCESSING_REQUIRES_RECONCILIATION';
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
        RAISE EXCEPTION 'INVALID_TASK_RESULT_STATE';
    END IF;

    IF v_task.status = 'ASSIGNED'
        AND v_result.result_status NOT IN (
            'FAILED', 'BLOCKED'
        )
    THEN
        RAISE EXCEPTION 'TASK_EXECUTION_NOT_STARTED';
    END IF;

    CASE v_result.result_status
        WHEN 'SUCCESS' THEN
            v_target := 'VALIDATING';
            v_reason := 'RESULT_VALIDATION_REQUIRED';

        WHEN 'DELEGATION_REQUIRED' THEN
            v_target := 'WAITING_FOR_SUBTASKS';
            v_reason := 'DELEGATION_REQUIRED';

        WHEN 'CLARIFICATION_REQUIRED' THEN
            v_target := 'BLOCKED';
            v_reason := 'CLARIFICATION_REQUIRED';

        WHEN 'APPROVAL_REQUIRED' THEN
            v_target := 'UNDER_REVIEW';
            v_reason := 'APPROVAL_REQUIRED';

        WHEN 'FAILED' THEN
            v_target := 'FAILED';
            v_reason := 'AGENT_EXECUTION_FAILED';

        WHEN 'BLOCKED' THEN
            v_target := 'BLOCKED';
            v_reason := 'AGENT_REPORTED_BLOCKED';

        ELSE
            RAISE EXCEPTION 'INVALID_RESULT_STATUS';
    END CASE;

    IF v_lease.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'LEASE_EXPIRED';
    END IF;

    UPDATE tasks.tasks
    SET status = v_target,
        waiting_reason = v_reason,
        next_eligible_at = NULL
    WHERE project_id = v_lease.project_id
        AND task_id = v_lease.task_id;

    IF v_result.result_status = 'FAILED' THEN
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
            v_result.payload->'errors'->0->>'code',
            v_result.payload->'errors'->0->>'message',
            jsonb_build_object(
                'message_id', v_result.message_id,
                'result_status', v_result.result_status,
                'retryable',
                    v_result.payload->'errors'->0->'retryable'
            )
        );
    END IF;

    UPDATE execution.leases
    SET state = 'STOPPING'
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch;

    UPDATE execution.task_results
    SET processed_at = clock_timestamp(),
        processed_task_state = v_target
    WHERE execution_id = p_execution;

    RETURN jsonb_build_object(
        'status', 'RESULT_PROCESSED',
        'execution_id', p_execution,
        'task_id', v_lease.task_id,
        'result_status', v_result.result_status,
        'task_status', v_target,
        'resource_release_required', TRUE
    );
END;
$$;


REVOKE ALL ON FUNCTION
    execution.process_task_result(UUID, BIGINT, TEXT)
FROM PUBLIC;

GRANT EXECUTE ON FUNCTION
    execution.process_task_result(UUID, BIGINT, TEXT)
TO agency_orchestrator;
