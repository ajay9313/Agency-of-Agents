CREATE FUNCTION execution.reserve_polled_task(
    p_project UUID,
    p_task UUID,
    p_expected_version INTEGER,
    p_owner_id TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_reservation JSONB;
    v_constraint TEXT;
BEGIN
    IF p_owner_id IS NULL
        OR p_owner_id !~ '^[A-Za-z0-9_-]{1,100}$'
    THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_OWNER';
    END IF;

    v_reservation := execution.reserve_agent_attempt(
        p_project,
        p_task,
        p_expected_version,
        'WF-00:' || p_owner_id,
        ARRAY['PROJECT:' || p_project::TEXT]
    );

    RETURN jsonb_build_object(
        'status', 'TASK_RESERVED',
        'reservation', v_reservation
    );

EXCEPTION
    WHEN raise_exception THEN
        IF SQLERRM IN (
            'DISPATCH_DISABLED',
            'TASK_NOT_FOUND',
            'STALE_TASK_VERSION',
            'TASK_NOT_ELIGIBLE',
            'AGENT_NOT_ENABLED',
            'DEPENDENCIES_NOT_COMPLETED',
            'ACTIVE_EXECUTION_EXISTS',
            'NO_AGENT_SLOT_AVAILABLE'
        ) THEN
            RETURN jsonb_build_object(
                'status', 'RESERVATION_SKIPPED',
                'reason', SQLERRM,
                'reservation', NULL
            );
        END IF;

        RAISE;

    WHEN unique_violation THEN
        GET STACKED DIAGNOSTICS
            v_constraint = CONSTRAINT_NAME;

        IF v_constraint = 'uq_active_resource_claim' THEN
            RETURN jsonb_build_object(
                'status', 'RESERVATION_SKIPPED',
                'reason', 'RESOURCE_BUSY',
                'reservation', NULL
            );
        END IF;

        RAISE;
END;
$$;

REVOKE ALL ON FUNCTION
    execution.reserve_polled_task(UUID, UUID, INTEGER, TEXT)
FROM PUBLIC;

GRANT EXECUTE ON FUNCTION
    execution.reserve_polled_task(UUID, UUID, INTEGER, TEXT)
TO agency_orchestrator;
