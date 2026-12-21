CREATE TABLE execution.task_results (
    execution_id UUID PRIMARY KEY,
    lease_epoch BIGINT NOT NULL,
    message_id UUID NOT NULL UNIQUE,
    result_status VARCHAR(30) NOT NULL
        CHECK (result_status IN (
            'SUCCESS',
            'DELEGATION_REQUIRED',
            'CLARIFICATION_REQUIRED',
            'APPROVAL_REQUIRED',
            'FAILED',
            'BLOCKED'
        )),
    payload JSONB NOT NULL
        CHECK (jsonb_typeof(payload) = 'object'),
    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    FOREIGN KEY (execution_id, lease_epoch)
        REFERENCES execution.leases(execution_id, lease_epoch),

    FOREIGN KEY (execution_id)
        REFERENCES execution.task_assignments(execution_id)
);


CREATE FUNCTION execution.store_task_result(
    p_execution UUID,
    p_epoch BIGINT,
    p_owner_id TEXT,
    p_result JSONB
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_lease execution.leases%ROWTYPE;
    v_assignment execution.task_assignments%ROWTYPE;
    v_existing execution.task_results%ROWTYPE;
    v_task_state tasks.task_state;
    v_message_id UUID;
    v_status TEXT;
    v_key TEXT;
    v_item JSONB;
BEGIN
    IF p_owner_id IS NULL
        OR p_owner_id !~ '^[A-Za-z0-9_-]{1,100}$'
    THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_OWNER';
    END IF;

    IF jsonb_typeof(p_result) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'INVALID_RESULT_PAYLOAD';
    END IF;

    IF NOT (
        p_result ?& ARRAY[
            'schema_version', 'message_type',
            'message_id', 'project_id', 'task_id',
            'parent_task_id', 'correlation_id',
            'execution_id', 'lease_epoch',
            'sender', 'recipient', 'attempt',
            'status', 'result', 'artifacts', 'errors'
        ]
    ) OR (
        SELECT COUNT(*) FROM jsonb_object_keys(p_result)
    ) <> 16 THEN
        RAISE EXCEPTION 'INVALID_RESULT_FIELDS';
    END IF;

    IF p_result->'schema_version'
            IS DISTINCT FROM '"1.0"'::JSONB
        OR p_result->'message_type'
            IS DISTINCT FROM '"TASK_RESULT"'::JSONB
    THEN
        RAISE EXCEPTION 'INVALID_RESULT_CONTRACT';
    END IF;

    v_status := p_result->>'status';

    IF jsonb_typeof(p_result->'status')
            IS DISTINCT FROM 'string'
        OR v_status NOT IN (
            'SUCCESS',
            'DELEGATION_REQUIRED',
            'CLARIFICATION_REQUIRED',
            'APPROVAL_REQUIRED',
            'FAILED',
            'BLOCKED'
        )
    THEN
        RAISE EXCEPTION 'INVALID_RESULT_STATUS';
    END IF;

    IF jsonb_typeof(p_result->'message_id')
            IS DISTINCT FROM 'string'
    THEN
        RAISE EXCEPTION 'INVALID_RESULT_MESSAGE_ID';
    END IF;

    v_message_id := (p_result->>'message_id')::UUID;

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
    INTO v_assignment
    FROM execution.task_assignments
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TASK_ASSIGNMENT_NOT_FOUND';
    END IF;

    FOREACH v_key IN ARRAY ARRAY[
        'project_id', 'task_id', 'parent_task_id',
        'correlation_id', 'execution_id',
        'lease_epoch', 'attempt'
    ]
    LOOP
        IF p_result->v_key IS DISTINCT FROM
            v_assignment.payload->v_key
        THEN
            RAISE EXCEPTION 'RESULT_ASSIGNMENT_MISMATCH';
        END IF;
    END LOOP;

    IF p_result->'sender' IS DISTINCT FROM
            v_assignment.payload->'recipient'
        OR p_result->'recipient' IS DISTINCT FROM
            '"WF-00"'::JSONB
        OR v_message_id = v_assignment.message_id
    THEN
        RAISE EXCEPTION 'INVALID_RESULT_ROUTING';
    END IF;

    IF jsonb_typeof(p_result->'result')
            IS DISTINCT FROM 'object'
        OR jsonb_typeof(p_result->'artifacts')
            IS DISTINCT FROM 'array'
        OR jsonb_typeof(p_result->'errors')
            IS DISTINCT FROM 'array'
    THEN
        RAISE EXCEPTION 'INVALID_RESULT_CONTENT';
    END IF;

    FOR v_item IN
        SELECT value
        FROM jsonb_array_elements(p_result->'artifacts')
    LOOP
        IF jsonb_typeof(v_item) <> 'string'
            OR (v_item #>> '{}') !~*
                '^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$'
        THEN
            RAISE EXCEPTION 'INVALID_ARTIFACT_IDENTIFIER';
        END IF;
    END LOOP;

    FOR v_item IN
        SELECT value
        FROM jsonb_array_elements(p_result->'errors')
    LOOP
        IF jsonb_typeof(v_item) <> 'object' THEN
            RAISE EXCEPTION 'INVALID_ERROR_DETAILS';
        END IF;

        IF (
            SELECT COUNT(*) FROM jsonb_object_keys(v_item)
        ) <> 3
            OR jsonb_typeof(v_item->'code')
                IS DISTINCT FROM 'string'
            OR jsonb_typeof(v_item->'message')
                IS DISTINCT FROM 'string'
            OR jsonb_typeof(v_item->'retryable')
                IS DISTINCT FROM 'boolean'
            OR length(v_item->>'code') NOT BETWEEN 1 AND 100
            OR length(v_item->>'message') = 0
        THEN
            RAISE EXCEPTION 'INVALID_ERROR_DETAILS';
        END IF;
    END LOOP;

    IF v_status = 'FAILED'
        AND jsonb_array_length(p_result->'errors') = 0
    THEN
        RAISE EXCEPTION 'MISSING_FAILURE_DETAILS';
    END IF;

    IF v_status = 'SUCCESS'
        AND jsonb_array_length(p_result->'errors') > 0
    THEN
        RAISE EXCEPTION 'SUCCESS_RESULT_CONTAINS_ERRORS';
    END IF;

    SELECT *
    INTO v_existing
    FROM execution.task_results
    WHERE execution_id = p_execution;

    IF FOUND THEN
        IF v_existing.payload IS DISTINCT FROM p_result THEN
            RAISE EXCEPTION 'CONFLICTING_TASK_RESULT';
        END IF;

        RETURN jsonb_build_object(
            'status', 'RESULT_ALREADY_STORED',
            'execution_id', p_execution,
            'task_id', v_lease.task_id,
            'result_status', v_existing.result_status
        );
    END IF;

    IF v_lease.state <> 'ACTIVE'
        OR v_lease.released_at IS NOT NULL
        OR v_lease.expires_at <= clock_timestamp()
    THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_LEASE';
    END IF;

    SELECT status
    INTO v_task_state
    FROM tasks.tasks
    WHERE project_id = v_lease.project_id
        AND task_id = v_lease.task_id
    FOR SHARE;

    IF NOT FOUND OR v_task_state NOT IN (
        'ASSIGNED', 'IN_PROGRESS'
    ) THEN
        RAISE EXCEPTION 'INVALID_TASK_RESULT_STATE';
    END IF;

    IF v_task_state = 'ASSIGNED'
        AND v_status NOT IN ('BLOCKED', 'FAILED')
    THEN
        RAISE EXCEPTION 'TASK_EXECUTION_NOT_STARTED';
    END IF;

    PERFORM 1
    FROM execution.slots
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch
        AND kind = 'AGENT'
        AND enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_SLOT_NOT_FOUND';
    END IF;

    IF v_lease.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'LEASE_EXPIRED';
    END IF;

    INSERT INTO execution.task_results (
        execution_id,
        lease_epoch,
        message_id,
        result_status,
        payload
    )
    VALUES (
        p_execution,
        p_epoch,
        v_message_id,
        v_status,
        p_result
    );

    RETURN jsonb_build_object(
        'status', 'RESULT_STORED',
        'execution_id', p_execution,
        'task_id', v_lease.task_id,
        'result_status', v_status
    );
END;
$$;


REVOKE ALL ON execution.task_results
FROM PUBLIC;

REVOKE ALL ON FUNCTION
    execution.store_task_result(UUID, BIGINT, TEXT, JSONB)
FROM PUBLIC;

GRANT EXECUTE ON FUNCTION
    execution.store_task_result(UUID, BIGINT, TEXT, JSONB)
TO agency_orchestrator;
