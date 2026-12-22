CREATE FUNCTION llm.authorize_request_context(
    p_request JSONB,
    p_authenticated_role TEXT,
    p_agent_execution_id TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_lease execution.leases%ROWTYPE;
    v_task tasks.tasks%ROWTYPE;
    v_policy_version INTEGER;
BEGIN
    IF jsonb_typeof(p_request) IS DISTINCT FROM 'object'
        OR p_request->>'schema_version' IS DISTINCT FROM '1.0'
        OR p_authenticated_role IS NULL
        OR p_request->>'role_id'
            IS DISTINCT FROM p_authenticated_role
        OR p_agent_execution_id IS NULL
        OR p_agent_execution_id !~ '^[A-Za-z0-9_-]{1,100}$'
    THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_IDENTITY';
    END IF;

    IF p_request->'context_refs' IS DISTINCT FROM '[]'::JSONB THEN
        RAISE EXCEPTION 'CONTEXT_RESOLUTION_NOT_ENABLED';
    END IF;

    PERFORM 1
    FROM execution.dispatch_control
    WHERE singleton AND enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'DISPATCH_DISABLED';
    END IF;

    SELECT policy_version
    INTO v_policy_version
    FROM llm.gateway_control
    WHERE singleton AND enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'LLM_GATEWAY_DISABLED';
    END IF;

    SELECT *
    INTO v_lease
    FROM execution.leases
    WHERE execution_id = (p_request->>'execution_id')::UUID
        AND lease_epoch = (p_request->>'lease_epoch')::BIGINT
        AND project_id = (p_request->>'project_id')::UUID
        AND task_id = (p_request->>'task_id')::UUID
        AND role_code = p_authenticated_role
        AND attempt = (p_request->>'attempt')::INTEGER
    FOR UPDATE;

    IF NOT FOUND
        OR v_lease.state <> 'ACTIVE'
        OR v_lease.released_at IS NOT NULL
        OR v_lease.expires_at <= clock_timestamp()
    THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_LEASE';
    END IF;

    PERFORM 1
    FROM execution.agent_starts s
    JOIN agents.workflow_principals wp
        ON wp.workflow_code = s.workflow_code
        AND wp.database_role = s.database_role
    JOIN agents.roles r
        ON r.workflow_code = s.workflow_code
        AND r.role_code = v_lease.role_code
    JOIN agents.workflows w
        ON w.workflow_code = s.workflow_code
    WHERE s.execution_id = v_lease.execution_id
        AND s.lease_epoch = v_lease.lease_epoch
        AND s.agent_execution_id = p_agent_execution_id
        AND s.workflow_id = w.n8n_workflow_id
        AND r.is_enabled
        AND w.is_enabled
    FOR SHARE OF s, wp, r, w;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'AGENT_INFERENCE_NOT_AUTHORIZED';
    END IF;

    SELECT t.*
    INTO v_task
    FROM tasks.tasks t
    JOIN execution.task_assignments a
        ON a.execution_id = v_lease.execution_id
        AND a.lease_epoch = v_lease.lease_epoch
    WHERE t.project_id = v_lease.project_id
        AND t.task_id = v_lease.task_id
        AND t.status = 'IN_PROGRESS'
        AND t.assigned_role_code = v_lease.role_code
        AND t.correlation_id =
            (p_request->>'correlation_id')::UUID
        AND a.payload->>'instruction' = t.instruction
        AND a.payload->>'recipient' = p_authenticated_role
        AND a.payload->'attempt' = p_request->'attempt'
        AND a.payload->'lease_epoch' = p_request->'lease_epoch'
        AND (
            t.deadline_at IS NULL
            OR t.deadline_at > clock_timestamp()
        )
    FOR SHARE OF t, a;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_TASK';
    END IF;

    PERFORM 1
    FROM execution.slots
    WHERE execution_id = v_lease.execution_id
        AND lease_epoch = v_lease.lease_epoch
        AND kind = 'AGENT'
        AND enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'AGENT_SLOT_NOT_FOUND';
    END IF;

    PERFORM 1
    FROM execution.resource_claims
    WHERE execution_id = v_lease.execution_id
        AND lease_epoch = v_lease.lease_epoch
        AND resource_key =
            ('PROJECT:' || v_task.project_id::TEXT)
        AND released_at IS NULL
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'PROJECT_RESOURCE_LOCK_NOT_FOUND';
    END IF;

    IF v_lease.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'LEASE_EXPIRED';
    END IF;

    RETURN jsonb_build_object(
        'status', 'AUTHORIZED',
        'project_id', v_task.project_id,
        'task_id', v_task.task_id,
        'execution_id', v_lease.execution_id,
        'lease_epoch', v_lease.lease_epoch,
        'role_id', v_lease.role_code,
        'instruction', v_task.instruction,
        'acceptance_criteria', v_task.acceptance_criteria,
        'policy_version', v_policy_version
    );
END;
$$;

REVOKE ALL ON FUNCTION llm.authorize_request_context(
    JSONB, TEXT, TEXT
) FROM PUBLIC;

GRANT USAGE ON SCHEMA llm
TO agency_llm_gateway;

GRANT EXECUTE ON FUNCTION llm.authorize_request_context(
    JSONB, TEXT, TEXT
) TO agency_llm_gateway;
