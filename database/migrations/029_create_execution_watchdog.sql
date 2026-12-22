CREATE FUNCTION execution.sweep_expired_leases()
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_lease execution.leases%ROWTYPE;
    v_count INTEGER := 0;
    v_now TIMESTAMPTZ := clock_timestamp();
BEGIN
    FOR v_lease IN
        SELECT l.*
        FROM execution.leases l
        WHERE l.state IN ('ACTIVE', 'STOPPING')
            AND l.released_at IS NULL
            AND l.expires_at <= v_now
        ORDER BY l.expires_at, l.execution_id
        LIMIT 100
        FOR UPDATE SKIP LOCKED
    LOOP
        UPDATE execution.leases
        SET state = 'RECONCILING'
        WHERE execution_id = v_lease.execution_id
            AND lease_epoch = v_lease.lease_epoch;

        INSERT INTO observability.errors (
            project_id,
            task_id,
            execution_id,
            correlation_id,
            error_code,
            error_category,
            error_message,
            retryable,
            evidence
        )
        SELECT
            v_lease.project_id,
            v_lease.task_id,
            v_lease.execution_id,
            t.correlation_id,
            'LEASE_EXPIRED',
            'EXECUTION',
            'Execution lease expired. Reconciliation required.',
            FALSE,
            jsonb_build_object(
                'lease_epoch', v_lease.lease_epoch,
                'previous_state', v_lease.state,
                'heartbeat_at', v_lease.heartbeat_at,
                'expires_at', v_lease.expires_at
            )
        FROM tasks.tasks t
        WHERE t.project_id = v_lease.project_id
            AND t.task_id = v_lease.task_id;

        v_count := v_count + 1;
    END LOOP;

    RETURN jsonb_build_object(
        'status', 'WATCHDOG_CHECK_COMPLETED',
        'expired_leases_detected', v_count,
        'checked_at', v_now
    );
END;
$$;

REVOKE ALL ON FUNCTION
    execution.sweep_expired_leases()
FROM PUBLIC;

GRANT USAGE ON SCHEMA execution
TO agency_error_handler;

GRANT EXECUTE ON FUNCTION
    execution.sweep_expired_leases()
TO agency_error_handler;
