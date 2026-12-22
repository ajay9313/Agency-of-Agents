CREATE FUNCTION execution.renew_agent_workflow_lease(
    p_execution UUID,
    p_epoch BIGINT,
    p_workflow_id TEXT,
    p_agent_execution_id TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_lease execution.leases%ROWTYPE;
    v_expiry TIMESTAMPTZ;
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

    PERFORM 1
    FROM execution.agent_starts s
    JOIN agents.workflow_principals p
        ON p.workflow_code = s.workflow_code
    JOIN agents.roles r
        ON r.role_code = v_lease.role_code
        AND r.workflow_code = s.workflow_code
    JOIN agents.workflows w
        ON w.workflow_code = s.workflow_code
    WHERE s.execution_id = p_execution
        AND s.lease_epoch = p_epoch
        AND s.database_role = session_user
        AND p.database_role = session_user
        AND s.workflow_id = p_workflow_id
        AND s.agent_execution_id = p_agent_execution_id
        AND w.n8n_workflow_id = p_workflow_id
        AND w.is_enabled
        AND r.is_enabled
    FOR SHARE OF p, r, w;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'HEARTBEAT_NOT_AUTHORIZED';
    END IF;

    PERFORM 1
    FROM tasks.tasks
    WHERE project_id = v_lease.project_id
        AND task_id = v_lease.task_id
        AND status = 'IN_PROGRESS'
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TASK_NOT_IN_PROGRESS';
    END IF;

    v_expiry := execution.renew_agent_lease(
        v_lease.project_id,
        v_lease.task_id,
        p_execution,
        p_epoch,
        v_lease.owner_id
    );

    RETURN jsonb_build_object(
        'status', 'LEASE_RENEWED',
        'execution_id', p_execution,
        'lease_epoch', p_epoch,
        'expires_at', v_expiry
    );
END;
$$;

REVOKE ALL ON FUNCTION
    execution.renew_agent_workflow_lease(
        UUID, BIGINT, TEXT, TEXT
    )
FROM PUBLIC;

GRANT EXECUTE ON FUNCTION
    execution.renew_agent_workflow_lease(
        UUID, BIGINT, TEXT, TEXT
    )
TO agency_agent_wf01;
