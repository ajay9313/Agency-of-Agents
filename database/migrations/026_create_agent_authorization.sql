CREATE TABLE agents.workflow_principals (
    database_role NAME PRIMARY KEY,
    workflow_code VARCHAR(10) NOT NULL UNIQUE
        REFERENCES agents.workflows(workflow_code),
    CHECK (workflow_code NOT IN ('WF-00', 'WF-13'))
);

INSERT INTO agents.workflow_principals (
    database_role,
    workflow_code
)
VALUES ('agency_agent_wf01', 'WF-01');


CREATE TABLE execution.agent_starts (
    execution_id UUID PRIMARY KEY,
    lease_epoch BIGINT NOT NULL,
    workflow_code VARCHAR(10) NOT NULL
        REFERENCES agents.workflows(workflow_code),
    workflow_id TEXT NOT NULL,
    agent_execution_id TEXT NOT NULL UNIQUE,
    database_role NAME NOT NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    FOREIGN KEY (execution_id, lease_epoch)
        REFERENCES execution.leases(execution_id, lease_epoch)
);


CREATE FUNCTION execution.authorize_agent_start(
    p_assignment JSONB,
    p_workflow_id TEXT,
    p_agent_execution_id TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_execution UUID;
    v_epoch BIGINT;
    v_lease execution.leases%ROWTYPE;
    v_assignment execution.task_assignments%ROWTYPE;
    v_task tasks.tasks%ROWTYPE;
    v_workflow_code VARCHAR(10);
    v_dependencies JSONB;
    v_expiry TIMESTAMPTZ;
BEGIN
    IF jsonb_typeof(p_assignment)
        IS DISTINCT FROM 'object'
    THEN
        RAISE EXCEPTION 'INVALID_TASK_ASSIGNMENT';
    END IF;

    IF p_agent_execution_id IS NULL
        OR p_agent_execution_id !~ '^[A-Za-z0-9_-]{1,100}$'
        OR p_workflow_id IS NULL
        OR trim(p_workflow_id) = ''
    THEN
        RAISE EXCEPTION 'INVALID_AGENT_IDENTITY';
    END IF;

    v_execution := (p_assignment->>'execution_id')::UUID;
    v_epoch := (p_assignment->>'lease_epoch')::BIGINT;

    PERFORM 1
    FROM execution.dispatch_control
    WHERE singleton = TRUE AND enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'DISPATCH_DISABLED';
    END IF;

    PERFORM 1
    FROM tasks.dependency_graph_guard
    WHERE singleton = TRUE
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'DEPENDENCY_GUARD_MISSING';
    END IF;

    SELECT *
    INTO v_lease
    FROM execution.leases
    WHERE execution_id = v_execution
        AND lease_epoch = v_epoch
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_LEASE_NOT_FOUND';
    END IF;

    IF v_lease.state <> 'ACTIVE'
        OR v_lease.released_at IS NOT NULL
        OR v_lease.expires_at <= clock_timestamp()
    THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_LEASE';
    END IF;

    SELECT w.workflow_code
    INTO v_workflow_code
    FROM agents.roles r
    JOIN agents.workflows w
        ON w.workflow_code = r.workflow_code
    JOIN agents.workflow_principals p
        ON p.workflow_code = w.workflow_code
    WHERE r.role_code = v_lease.role_code
        AND p.database_role = session_user
        AND r.is_enabled
        AND w.is_enabled
        AND w.n8n_workflow_id = p_workflow_id
    FOR SHARE OF r, w, p;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'AGENT_WORKFLOW_NOT_AUTHORIZED';
    END IF;

    SELECT *
    INTO v_assignment
    FROM execution.task_assignments
    WHERE execution_id = v_execution
        AND lease_epoch = v_epoch;

    IF NOT FOUND
        OR v_assignment.payload IS DISTINCT FROM p_assignment
        OR v_assignment.workflow_id IS DISTINCT FROM p_workflow_id
    THEN
        RAISE EXCEPTION 'ASSIGNMENT_AUTHORIZATION_MISMATCH';
    END IF;

    IF EXISTS (
        SELECT 1 FROM execution.agent_starts
        WHERE execution_id = v_execution
    ) THEN
        RAISE EXCEPTION 'AGENT_EXECUTION_ALREADY_STARTED';
    END IF;

    SELECT *
    INTO v_task
    FROM tasks.tasks
    WHERE project_id = v_lease.project_id
        AND task_id = v_lease.task_id
    FOR UPDATE;

    IF NOT FOUND
        OR v_task.status <> 'ASSIGNED'
        OR v_task.assigned_role_code
            IS DISTINCT FROM v_lease.role_code
    THEN
        RAISE EXCEPTION 'INVALID_TASK_EXECUTION_STATE';
    END IF;

    IF v_task.instruction IS DISTINCT FROM
        (p_assignment->>'instruction')
        OR v_task.priority IS DISTINCT FROM
            (p_assignment->>'priority')::SMALLINT
        OR v_task.parent_task_id IS DISTINCT FROM
            (p_assignment->>'parent_task_id')::UUID
        OR v_task.correlation_id IS DISTINCT FROM
            (p_assignment->>'correlation_id')::UUID
    THEN
        RAISE EXCEPTION 'TASK_CHANGED_AFTER_ASSIGNMENT';
    END IF;

    IF v_task.deadline_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'TASK_DEADLINE_EXPIRED';
    END IF;

    SELECT COALESCE(
        jsonb_agg(
            prerequisite_task_id
            ORDER BY prerequisite_task_id
        ),
        '[]'::JSONB
    )
    INTO v_dependencies
    FROM tasks.dependencies
    WHERE project_id = v_task.project_id
        AND task_id = v_task.task_id;

    IF v_dependencies IS DISTINCT FROM
        (p_assignment->'dependencies')
    THEN
        RAISE EXCEPTION 'TASK_DEPENDENCIES_CHANGED';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM tasks.dependencies d
        JOIN tasks.tasks t
            ON t.project_id = d.project_id
            AND t.task_id = d.prerequisite_task_id
        WHERE d.project_id = v_task.project_id
            AND d.task_id = v_task.task_id
            AND t.status <> 'COMPLETED'
    ) OR EXISTS (
        SELECT 1
        FROM tasks.tasks
        WHERE project_id = v_task.project_id
            AND parent_task_id = v_task.task_id
            AND status <> 'COMPLETED'
    ) THEN
        RAISE EXCEPTION 'DEPENDENCIES_NOT_COMPLETED';
    END IF;

    PERFORM 1
    FROM execution.slots
    WHERE execution_id = v_execution
        AND lease_epoch = v_epoch
        AND kind = 'AGENT'
        AND enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_SLOT_NOT_FOUND';
    END IF;

    PERFORM 1
    FROM execution.resource_claims
    WHERE execution_id = v_execution
        AND lease_epoch = v_epoch
        AND resource_key =
            ('PROJECT:' || v_task.project_id::TEXT)
        AND released_at IS NULL
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'PROJECT_RESOURCE_LOCK_NOT_FOUND';
    END IF;

    v_expiry := execution.renew_agent_lease(
        v_lease.project_id,
        v_lease.task_id,
        v_execution,
        v_epoch,
        v_lease.owner_id
    );

    INSERT INTO execution.agent_starts (
        execution_id,
        lease_epoch,
        workflow_code,
        workflow_id,
        agent_execution_id,
        database_role
    )
    VALUES (
        v_execution,
        v_epoch,
        v_workflow_code,
        p_workflow_id,
        p_agent_execution_id,
        session_user
    );

    UPDATE tasks.tasks
    SET status = 'IN_PROGRESS',
        waiting_reason = NULL
    WHERE project_id = v_task.project_id
        AND task_id = v_task.task_id;

    RETURN jsonb_build_object(
        'status', 'AUTHORIZED',
        'execution_id', v_execution,
        'lease_epoch', v_epoch,
        'task_id', v_task.task_id,
        'role_code', v_lease.role_code,
        'expires_at', v_expiry
    );
END;
$$;


REVOKE ALL ON agents.workflow_principals FROM PUBLIC;

REVOKE ALL ON execution.agent_starts FROM PUBLIC;

REVOKE ALL ON FUNCTION
    execution.authorize_agent_start(JSONB, TEXT, TEXT)
FROM PUBLIC;

GRANT USAGE ON SCHEMA execution
TO agency_agent_wf01;

GRANT EXECUTE ON FUNCTION
    execution.authorize_agent_start(JSONB, TEXT, TEXT)
TO agency_agent_wf01;
