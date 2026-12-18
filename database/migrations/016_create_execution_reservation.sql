CREATE TABLE execution.dispatch_control (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE
        CHECK (singleton),
    enabled BOOLEAN NOT NULL DEFAULT FALSE
);

INSERT INTO execution.dispatch_control(singleton)
VALUES (TRUE);

CREATE FUNCTION execution.reserve_agent_attempt(
    p_project UUID,
    p_task UUID,
    p_expected_version INTEGER,
    p_owner TEXT,
    p_resource_keys TEXT[]
)
RETURNS JSONB
LANGUAGE plpgsql
AS $$
DECLARE
    v_task tasks.tasks%ROWTYPE;
    v_execution UUID;
    v_slot VARCHAR(30);
    v_attempt INTEGER;
    v_epoch BIGINT;
    v_version INTEGER;
    v_key TEXT;
    v_now TIMESTAMPTZ;
BEGIN
    PERFORM 1
    FROM execution.dispatch_control
    WHERE singleton = TRUE AND enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'DISPATCH_DISABLED';
    END IF;

    IF p_owner IS NULL OR trim(p_owner) = '' THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_OWNER';
    END IF;

    IF p_resource_keys IS NULL OR EXISTS (
        SELECT 1
        FROM unnest(p_resource_keys) AS k(resource_key)
        WHERE resource_key IS NULL
            OR trim(resource_key) = ''
    ) THEN
        RAISE EXCEPTION 'INVALID_RESOURCE_KEYS';
    END IF;

    IF cardinality(p_resource_keys) <> (
        SELECT COUNT(DISTINCT resource_key)
        FROM unnest(p_resource_keys) AS k(resource_key)
    ) THEN
        RAISE EXCEPTION 'DUPLICATE_RESOURCE_KEYS';
    END IF;

    PERFORM 1
    FROM tasks.dependency_graph_guard
    WHERE singleton = TRUE
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'DEPENDENCY_GUARD_MISSING';
    END IF;

    SELECT t.*
    INTO v_task
    FROM tasks.tasks t
    WHERE t.task_id = p_task
        AND t.project_id = p_project
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TASK_NOT_FOUND';
    END IF;

    v_now := clock_timestamp();

    IF v_task.version IS DISTINCT FROM p_expected_version THEN
        RAISE EXCEPTION 'STALE_TASK_VERSION';
    END IF;

    IF v_task.status <> 'PENDING'
        OR v_task.eligible_since IS NULL
        OR v_task.eligible_since > v_now
        OR v_task.next_eligible_at > v_now
        OR v_task.deadline_at <= v_now
    THEN
        RAISE EXCEPTION 'TASK_NOT_ELIGIBLE';
    END IF;

    PERFORM 1
    FROM agents.roles r
    JOIN agents.workflows w
        ON w.workflow_code = r.workflow_code
    WHERE r.role_code = v_task.assigned_role_code
        AND r.is_enabled
        AND w.is_enabled
        AND w.n8n_workflow_id IS NOT NULL
    FOR SHARE OF r, w;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'AGENT_NOT_ENABLED';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM tasks.dependencies d
        JOIN tasks.tasks t
            ON t.project_id = d.project_id
            AND t.task_id = d.prerequisite_task_id
        WHERE d.project_id = p_project
            AND d.task_id = p_task
            AND t.status <> 'COMPLETED'
    ) OR EXISTS (
        SELECT 1
        FROM tasks.tasks t
        WHERE t.project_id = p_project
            AND t.parent_task_id = p_task
            AND t.status <> 'COMPLETED'
    ) THEN
        RAISE EXCEPTION 'DEPENDENCIES_NOT_COMPLETED';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM execution.leases
        WHERE task_id = p_task
            AND released_at IS NULL
    ) THEN
        RAISE EXCEPTION 'ACTIVE_EXECUTION_EXISTS';
    END IF;

    SELECT s.slot_id
    INTO v_slot
    FROM execution.slots s
    WHERE s.kind = 'AGENT'
        AND s.enabled
        AND s.execution_id IS NULL
    ORDER BY s.slot_number
    LIMIT 1
    FOR UPDATE SKIP LOCKED;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'NO_AGENT_SLOT_AVAILABLE';
    END IF;

    SELECT
        COALESCE(MAX(attempt), 0) + 1,
        COALESCE(MAX(lease_epoch), 0) + 1
    INTO v_attempt, v_epoch
    FROM execution.leases
    WHERE task_id = p_task;

    v_now := clock_timestamp();

    INSERT INTO execution.leases (
        project_id, task_id, role_code,
        attempt, owner_id, lease_epoch,
        heartbeat_at, expires_at
    )
    VALUES (
        p_project, p_task, v_task.assigned_role_code,
        v_attempt, p_owner, v_epoch,
        v_now, v_now + INTERVAL '45 seconds'
    )
    RETURNING execution_id INTO v_execution;

    UPDATE execution.slots
    SET execution_id = v_execution,
        lease_epoch = v_epoch,
        claimed_at = v_now
    WHERE slot_id = v_slot;

    FOR v_key IN
        SELECT resource_key
        FROM unnest(p_resource_keys) AS k(resource_key)
        ORDER BY resource_key
    LOOP
        INSERT INTO execution.resource_claims (
            resource_key, execution_id, lease_epoch
        )
        VALUES (v_key, v_execution, v_epoch);
    END LOOP;

    UPDATE tasks.tasks
    SET status = 'ASSIGNED',
        waiting_reason = NULL,
        next_eligible_at = NULL
    WHERE task_id = p_task
        AND project_id = p_project
    RETURNING version INTO v_version;

    RETURN jsonb_build_object(
        'project_id', p_project,
        'task_id', p_task,
        'execution_id', v_execution,
        'role_code', v_task.assigned_role_code,
        'attempt', v_attempt,
        'lease_epoch', v_epoch,
        'slot_id', v_slot,
        'task_version', v_version
    );
END;
$$;

REVOKE ALL ON FUNCTION execution.reserve_agent_attempt(
    UUID, UUID, INTEGER, TEXT, TEXT[]
) FROM PUBLIC;
