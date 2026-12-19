CREATE TABLE execution.task_assignments (
    execution_id UUID PRIMARY KEY,
    lease_epoch BIGINT NOT NULL,
    workflow_id TEXT NOT NULL,
    message_id UUID NOT NULL UNIQUE,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    FOREIGN KEY (execution_id, lease_epoch)
        REFERENCES execution.leases(execution_id, lease_epoch)
);


CREATE FUNCTION execution.prepare_task_assignment(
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
    v_task tasks.tasks%ROWTYPE;
    v_existing execution.task_assignments%ROWTYPE;
    v_workflow_id TEXT;
    v_message_id UUID;
    v_payload JSONB;
BEGIN
    IF p_owner_id IS NULL
        OR p_owner_id !~ '^[A-Za-z0-9_-]{1,100}$'
    THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_OWNER';
    END IF;

    PERFORM 1
    FROM execution.dispatch_control
    WHERE singleton = TRUE AND enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'DISPATCH_DISABLED';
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

    IF v_lease.state <> 'ACTIVE'
        OR v_lease.released_at IS NOT NULL
        OR v_lease.expires_at <= clock_timestamp()
    THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_LEASE';
    END IF;

    SELECT *
    INTO v_task
    FROM tasks.tasks
    WHERE project_id = v_lease.project_id
        AND task_id = v_lease.task_id
    FOR SHARE;

    IF NOT FOUND
        OR v_task.status <> 'ASSIGNED'
        OR v_task.assigned_role_code
            IS DISTINCT FROM v_lease.role_code
    THEN
        RAISE EXCEPTION 'INVALID_TASK_ASSIGNMENT_STATE';
    END IF;

    IF length(trim(v_task.instruction)) = 0 THEN
        RAISE EXCEPTION 'EMPTY_TASK_INSTRUCTION';
    END IF;

    SELECT w.n8n_workflow_id
    INTO v_workflow_id
    FROM agents.roles r
    JOIN agents.workflows w
        ON w.workflow_code = r.workflow_code
    WHERE r.role_code = v_lease.role_code
        AND r.is_enabled
        AND w.is_enabled
        AND w.n8n_workflow_id IS NOT NULL
        AND trim(w.n8n_workflow_id) <> ''
    FOR SHARE OF r, w;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'AGENT_WORKFLOW_NOT_AVAILABLE';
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

    SELECT *
    INTO v_existing
    FROM execution.task_assignments
    WHERE execution_id = p_execution;

    IF FOUND THEN
        IF v_existing.workflow_id IS DISTINCT FROM v_workflow_id THEN
            RAISE EXCEPTION 'WORKFLOW_CHANGED_AFTER_ASSIGNMENT';
        END IF;

        RETURN jsonb_build_object(
            'workflow_id', v_existing.workflow_id,
            'assignment', v_existing.payload
        );
    END IF;

    v_message_id := gen_random_uuid();

    v_payload := jsonb_build_object(
        'schema_version', '1.0',
        'message_type', 'TASK_ASSIGNMENT',
        'message_id', v_message_id,
        'project_id', v_task.project_id,
        'task_id', v_task.task_id,
        'parent_task_id', v_task.parent_task_id,
        'correlation_id', v_task.correlation_id,
        'execution_id', p_execution,
        'lease_epoch', p_epoch,
        'sender', 'WF-00',
        'recipient', v_lease.role_code,
        'attempt', v_lease.attempt,
        'instruction', v_task.instruction,
        'priority', v_task.priority,
        'context_refs', '[]'::JSONB,
        'dependencies', COALESCE(
            (
                SELECT jsonb_agg(
                    prerequisite_task_id
                    ORDER BY prerequisite_task_id
                )
                FROM tasks.dependencies
                WHERE project_id = v_task.project_id
                    AND task_id = v_task.task_id
            ),
            '[]'::JSONB
        ),
        'idempotency_key', 'assignment:' || p_execution::TEXT
    );

    INSERT INTO execution.task_assignments (
        execution_id,
        lease_epoch,
        workflow_id,
        message_id,
        payload
    )
    VALUES (
        p_execution,
        p_epoch,
        v_workflow_id,
        v_message_id,
        v_payload
    );

    RETURN jsonb_build_object(
        'workflow_id', v_workflow_id,
        'assignment', v_payload
    );
END;
$$;


REVOKE ALL ON execution.task_assignments
FROM PUBLIC;

REVOKE ALL ON FUNCTION
    execution.prepare_task_assignment(UUID, BIGINT, TEXT)
FROM PUBLIC;

GRANT EXECUTE ON FUNCTION
    execution.prepare_task_assignment(UUID, BIGINT, TEXT)
TO agency_orchestrator;
