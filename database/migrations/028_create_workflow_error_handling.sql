ALTER TABLE observability.errors
ADD COLUMN source_workflow_id TEXT,
ADD COLUMN source_execution_id TEXT,
ADD COLUMN source_event_id TEXT;

CREATE UNIQUE INDEX uq_errors_source_execution
ON observability.errors(
    source_workflow_id,
    source_execution_id
)
WHERE source_execution_id IS NOT NULL;

CREATE UNIQUE INDEX uq_errors_source_event
ON observability.errors(source_event_id)
WHERE source_event_id IS NOT NULL;


CREATE FUNCTION observability.record_workflow_error(
    p_workflow_id TEXT,
    p_execution_id TEXT,
    p_event_id TEXT,
    p_event_kind TEXT,
    p_node TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_workflow_code TEXT;
    v_matches UUID[];
    v_lease execution.leases%ROWTYPE;
    v_correlation UUID;
    v_error_id UUID;
    v_node TEXT;
    v_reconciliation BOOLEAN := FALSE;
BEGIN
    IF p_workflow_id IS NULL
        OR p_workflow_id !~ '^[A-Za-z0-9_-]{1,100}$'
        OR p_event_id IS NULL
        OR p_event_id !~ '^[A-Za-z0-9_-]{1,100}$'
    THEN
        RAISE EXCEPTION 'INVALID_ERROR_EVENT_IDENTITY';
    END IF;

    IF p_execution_id IS NOT NULL
        AND p_execution_id !~ '^[A-Za-z0-9_-]{1,100}$'
    THEN
        RAISE EXCEPTION 'INVALID_SOURCE_EXECUTION_ID';
    END IF;

    IF p_event_kind IS NULL
        OR p_event_kind NOT IN (
            'EXECUTION_ERROR', 'TRIGGER_ERROR'
        )
    THEN
        RAISE EXCEPTION 'INVALID_ERROR_EVENT_KIND';
    END IF;

    v_node := CASE
        WHEN p_node ~ '^[A-Za-z0-9 _-]{1,100}$'
            THEN p_node
        ELSE 'UNKNOWN_NODE'
    END;

    SELECT CASE
        WHEN COUNT(*) = 1 THEN MIN(workflow_code)
        ELSE NULL
    END
    INTO v_workflow_code
    FROM agents.workflows
    WHERE n8n_workflow_id = p_workflow_id;

    IF p_execution_id IS NOT NULL THEN
        IF v_workflow_code = 'WF-00' THEN
            SELECT array_agg(execution_id)
            INTO v_matches
            FROM execution.leases
            WHERE owner_id =
                ('WF-00:' || p_execution_id);

        ELSIF v_workflow_code IS NOT NULL
            AND v_workflow_code <> 'WF-13'
        THEN
            SELECT array_agg(execution_id)
            INTO v_matches
            FROM execution.agent_starts
            WHERE workflow_code = v_workflow_code
                AND workflow_id = p_workflow_id
                AND agent_execution_id = p_execution_id;
        END IF;
    END IF;

    IF cardinality(v_matches) = 1 THEN
        SELECT *
        INTO v_lease
        FROM execution.leases
        WHERE execution_id = v_matches[1]
        FOR UPDATE;

        SELECT correlation_id
        INTO v_correlation
        FROM tasks.tasks
        WHERE project_id = v_lease.project_id
            AND task_id = v_lease.task_id;
    END IF;

    INSERT INTO observability.errors (
        project_id,
        task_id,
        execution_id,
        correlation_id,
        error_code,
        error_category,
        error_message,
        retryable,
        evidence,
        source_workflow_id,
        source_execution_id,
        source_event_id
    )
    VALUES (
        v_lease.project_id,
        v_lease.task_id,
        v_lease.execution_id,
        v_correlation,
        p_event_kind,
        'WORKFLOW',
        'Workflow failure recorded. Inspect execution locally.',
        FALSE,
        jsonb_build_object(
            'workflow_code', v_workflow_code,
            'node', v_node,
            'source_execution_id', p_execution_id
        ),
        p_workflow_id,
        p_execution_id,
        p_event_id
    )
    ON CONFLICT DO NOTHING
    RETURNING error_id INTO v_error_id;

    IF v_error_id IS NULL THEN
        SELECT error_id
        INTO v_error_id
        FROM observability.errors
        WHERE source_event_id = p_event_id
            OR (
                source_workflow_id = p_workflow_id
                AND source_execution_id = p_execution_id
            )
        ORDER BY created_at
        LIMIT 1;

        IF NOT FOUND THEN
            RAISE EXCEPTION 'ERROR_RECORD_CONFLICT';
        END IF;

        RETURN jsonb_build_object(
            'status', 'ERROR_ALREADY_RECORDED',
            'error_id', v_error_id
        );
    END IF;

    IF v_lease.execution_id IS NOT NULL
        AND v_lease.released_at IS NULL
    THEN
        UPDATE execution.leases
        SET state = 'RECONCILING'
        WHERE execution_id = v_lease.execution_id
            AND state IN ('ACTIVE', 'STOPPING');

        v_reconciliation := TRUE;
    END IF;

    RETURN jsonb_build_object(
        'status', 'ERROR_RECORDED',
        'error_id', v_error_id,
        'execution_id', v_lease.execution_id,
        'reconciliation_required', v_reconciliation
    );
END;
$$;


REVOKE ALL ON FUNCTION
    observability.record_workflow_error(
        TEXT, TEXT, TEXT, TEXT, TEXT
    )
FROM PUBLIC;

GRANT USAGE ON SCHEMA observability
TO agency_error_handler;

GRANT EXECUTE ON FUNCTION
    observability.record_workflow_error(
        TEXT, TEXT, TEXT, TEXT, TEXT
    )
TO agency_error_handler;
