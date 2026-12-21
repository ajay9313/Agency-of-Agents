CREATE FUNCTION execution.try_release_task_resources(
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
    v_reason TEXT;
BEGIN
    IF p_owner_id IS NULL
        OR p_owner_id !~ '^[A-Za-z0-9_-]{1,100}$'
    THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_OWNER';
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

    PERFORM 1
    FROM execution.task_results
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch
        AND processed_at IS NOT NULL;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TASK_RESULT_NOT_PROCESSED';
    END IF;

    IF v_lease.state = 'RELEASED'
        AND v_lease.released_at IS NOT NULL
    THEN
        RETURN jsonb_build_object(
            'status', 'RESOURCES_ALREADY_RELEASED',
            'execution_id', p_execution,
            'task_id', v_lease.task_id,
            'reason', NULL
        );
    END IF;

    IF v_lease.state NOT IN (
        'STOPPING', 'RECONCILING'
    ) THEN
        RAISE EXCEPTION
            'EXECUTION_NOT_READY_FOR_RELEASE';
    END IF;

    BEGIN
        PERFORM execution.release_verified_attempt(
            p_execution,
            p_epoch
        );

    EXCEPTION WHEN raise_exception THEN
        v_reason := SQLERRM;

        IF v_reason IN (
            'RELEASE_EVIDENCE_REQUIRED',
            'UNRESOLVED_EXECUTION_OPERATIONS',
            'UNRESOLVED_LLM_REQUESTS',
            'UNRESOLVED_QUOTA_RESERVATIONS',
            'UNRESOLVED_CACHE_CLAIMS',
            'INFERENCE_SLOT_STILL_OCCUPIED'
        ) THEN
            RETURN jsonb_build_object(
                'status', 'RELEASE_VERIFICATION_REQUIRED',
                'execution_id', p_execution,
                'task_id', v_lease.task_id,
                'reason', v_reason
            );
        END IF;

        RAISE;
    END;

    RETURN jsonb_build_object(
        'status', 'RESOURCES_RELEASED',
        'execution_id', p_execution,
        'task_id', v_lease.task_id,
        'reason', NULL
    );
END;
$$;


REVOKE ALL ON FUNCTION
    execution.try_release_task_resources(
        UUID, BIGINT, TEXT
    )
FROM PUBLIC;

GRANT EXECUTE ON FUNCTION
    execution.try_release_task_resources(
        UUID, BIGINT, TEXT
    )
TO agency_orchestrator;
