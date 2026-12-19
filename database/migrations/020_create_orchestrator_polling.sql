CREATE FUNCTION execution.poll_next_task()
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_enabled BOOLEAN;
    v_candidate RECORD;
BEGIN
    SELECT enabled
    INTO v_enabled
    FROM execution.dispatch_control
    WHERE singleton = TRUE
    FOR SHARE;

    IF NOT FOUND OR v_enabled IS DISTINCT FROM TRUE THEN
        RETURN jsonb_build_object(
            'status', 'DISPATCH_DISABLED',
            'candidate', NULL
        );
    END IF;

    PERFORM tasks.refresh_queue_eligibility();

    IF NOT EXISTS (
        SELECT 1
        FROM execution.slots
        WHERE kind = 'AGENT'
            AND enabled
            AND execution_id IS NULL
    ) THEN
        RETURN jsonb_build_object(
            'status', 'NO_AGENT_SLOT',
            'candidate', NULL
        );
    END IF;

    SELECT *
    INTO v_candidate
    FROM tasks.select_next_task();

    IF NOT FOUND THEN
        RETURN jsonb_build_object(
            'status', 'NO_ELIGIBLE_TASK',
            'candidate', NULL
        );
    END IF;

    RETURN jsonb_build_object(
        'status', 'TASK_READY',
        'candidate', to_jsonb(v_candidate)
    );
END;
$$;

REVOKE ALL ON FUNCTION
    execution.poll_next_task()
FROM PUBLIC;

GRANT USAGE ON SCHEMA execution
TO agency_orchestrator;

GRANT EXECUTE ON FUNCTION
    execution.poll_next_task()
TO agency_orchestrator;
