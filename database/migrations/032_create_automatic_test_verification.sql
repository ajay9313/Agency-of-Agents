CREATE FUNCTION execution.find_verifiable_test_attempt()
RETURNS JSONB
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT jsonb_build_object(
        'execution_id', l.execution_id,
        'lease_epoch', l.lease_epoch,
        'agent_execution_id', s.agent_execution_id,
        'agent_workflow_id', s.workflow_id,
        'parent_execution_id', substring(l.owner_id FROM 7),
        'parent_workflow_id', w.n8n_workflow_id
    )
    FROM execution.leases l
    JOIN execution.agent_starts s
        ON s.execution_id = l.execution_id
        AND s.lease_epoch = l.lease_epoch
    JOIN execution.task_results r
        ON r.execution_id = l.execution_id
        AND r.lease_epoch = l.lease_epoch
    JOIN tasks.tasks t
        ON t.project_id = l.project_id
        AND t.task_id = l.task_id
    JOIN agents.workflows w
        ON w.workflow_code = 'WF-00'
    WHERE l.state IN ('STOPPING', 'RECONCILING')
        AND l.released_at IS NULL
        AND l.owner_id ~ '^WF-00:[A-Za-z0-9_-]+$'
        AND l.role_code = 'PM'
        AND s.workflow_code = 'WF-01'
        AND w.n8n_workflow_id IS NOT NULL
        AND t.status = 'VALIDATING'
        AND t.instruction = 'AGENCY_ORCHESTRATOR_SMOKE_TEST'
        AND r.result_status = 'SUCCESS'
        AND r.processed_task_state = 'VALIDATING'
        AND r.payload->'result' @> '{
            "test_only": true,
            "llm_called": false,
            "tools_called": false,
            "summary": "Project Manager test executed successfully"
        }'::JSONB
        AND r.payload->'artifacts' = '[]'::JSONB
        AND r.payload->'errors' = '[]'::JSONB
    ORDER BY r.processed_at
    LIMIT 1;
$$;


CREATE FUNCTION execution.finalize_verified_test(
    p_execution UUID,
    p_epoch BIGINT,
    p_agent JSONB,
    p_parent JSONB
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    l execution.leases%ROWTYPE;
    t tasks.tasks%ROWTYPE;
    s execution.agent_starts%ROWTYPE;
    r execution.task_results%ROWTYPE;
    v_parent_workflow TEXT;
    v_agent_stop TIMESTAMPTZ;
    v_parent_stop TIMESTAMPTZ;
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

    IF NOT FOUND
        OR t.instruction <> 'AGENCY_ORCHESTRATOR_SMOKE_TEST'
        OR l.role_code <> 'PM'
    THEN
        RAISE EXCEPTION 'NOT_A_CONTROLLED_TEST';
    END IF;

    IF l.state = 'RELEASED'
        AND t.status = 'COMPLETED'
    THEN
        RETURN jsonb_build_object(
            'status', 'TEST_ALREADY_FINALIZED'
        );
    END IF;

    IF l.state NOT IN ('STOPPING', 'RECONCILING')
        OR l.released_at IS NOT NULL
        OR t.status <> 'VALIDATING'
    THEN
        RAISE EXCEPTION 'TEST_NOT_READY_FOR_VERIFICATION';
    END IF;

    SELECT * INTO s
    FROM execution.agent_starts
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch;

    IF NOT FOUND OR s.workflow_code <> 'WF-01' THEN
        RAISE EXCEPTION 'AGENT_EXECUTION_NOT_FOUND';
    END IF;

    SELECT * INTO r
    FROM execution.task_results
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch;

    IF NOT FOUND
        OR r.result_status <> 'SUCCESS'
        OR r.processed_task_state IS DISTINCT FROM 'VALIDATING'
        OR NOT (
            r.payload->'result' @> '{
                "test_only": true,
                "llm_called": false,
                "tools_called": false,
                "summary": "Project Manager test executed successfully"
            }'::JSONB
        )
        OR r.payload->'artifacts' <> '[]'::JSONB
        OR r.payload->'errors' <> '[]'::JSONB
    THEN
        RAISE EXCEPTION 'INVALID_TEST_RESULT';
    END IF;

    SELECT n8n_workflow_id INTO v_parent_workflow
    FROM agents.workflows
    WHERE workflow_code = 'WF-00';

    IF l.owner_id !~ '^WF-00:[A-Za-z0-9_-]+$'
        OR v_parent_workflow IS NULL
        OR p_agent->>'id'
            IS DISTINCT FROM s.agent_execution_id
        OR p_agent->>'workflowId'
            IS DISTINCT FROM s.workflow_id
        OR p_parent->>'id'
            IS DISTINCT FROM substring(l.owner_id FROM 7)
        OR p_parent->>'workflowId'
            IS DISTINCT FROM v_parent_workflow
        OR p_agent->>'status' IS DISTINCT FROM 'success'
        OR p_parent->>'status' IS DISTINCT FROM 'success'
        OR p_agent->'finished' IS DISTINCT FROM 'true'::JSONB
        OR p_parent->'finished' IS DISTINCT FROM 'true'::JSONB
    THEN
        RAISE EXCEPTION 'EXECUTION_COMPLETION_NOT_VERIFIED';
    END IF;

    v_agent_stop := (p_agent->>'stoppedAt')::TIMESTAMPTZ;
    v_parent_stop := (p_parent->>'stoppedAt')::TIMESTAMPTZ;

    IF v_agent_stop IS NULL
        OR v_parent_stop IS NULL
        OR v_agent_stop < s.started_at
        OR v_agent_stop > r.processed_at
        OR v_parent_stop < r.processed_at
        OR v_parent_stop > clock_timestamp()
    THEN
        RAISE EXCEPTION 'INVALID_STOP_EVIDENCE';
    END IF;

    IF EXISTS (
        SELECT 1 FROM execution.operations
        WHERE execution_id = p_execution
    ) OR EXISTS (
        SELECT 1 FROM llm.requests
        WHERE execution_id = p_execution
    ) OR EXISTS (
        SELECT 1 FROM llm.cache_claims
        WHERE execution_id = p_execution
    ) OR EXISTS (
        SELECT 1 FROM artifacts.artifacts
        WHERE project_id = t.project_id
            AND task_id = t.task_id
    ) THEN
        RAISE EXCEPTION 'UNEXPECTED_TEST_SIDE_EFFECTS';
    END IF;

    INSERT INTO execution.release_evidence (
        execution_id, lease_epoch, stopped_at,
        effects_reconciled, evidence_ref,
        verified_by, verified_at
    )
    VALUES (
        p_execution, p_epoch, v_agent_stop,
        TRUE,
        'n8n API: agent execution ' ||
            s.agent_execution_id ||
            '; parent execution ' ||
            substring(l.owner_id FROM 7) ||
            '; controlled test verified',
        session_user,
        clock_timestamp()
    );

    PERFORM execution.release_verified_attempt(
        p_execution, p_epoch
    );

    UPDATE tasks.tasks
    SET status = 'COMPLETED',
        waiting_reason = NULL
    WHERE project_id = t.project_id
        AND task_id = t.task_id;

    RETURN jsonb_build_object(
        'status', 'TEST_VERIFIED_AND_COMPLETED',
        'execution_id', p_execution,
        'task_id', t.task_id,
        'resources_released', TRUE
    );
END;
$$;


REVOKE ALL ON FUNCTION
    execution.find_verifiable_test_attempt()
FROM PUBLIC;

REVOKE ALL ON FUNCTION
    execution.finalize_verified_test(
        UUID, BIGINT, JSONB, JSONB
    )
FROM PUBLIC;

GRANT EXECUTE ON FUNCTION
    execution.find_verifiable_test_attempt()
TO agency_error_handler;

GRANT EXECUTE ON FUNCTION
    execution.finalize_verified_test(
        UUID, BIGINT, JSONB, JSONB
    )
TO agency_error_handler;
