CREATE FUNCTION execution.renew_agent_lease(
    p_project UUID,
    p_task UUID,
    p_execution UUID,
    p_epoch BIGINT,
    p_owner TEXT
)
RETURNS TIMESTAMPTZ
LANGUAGE plpgsql
AS $$
DECLARE
    v_lease execution.leases%ROWTYPE;
    v_now TIMESTAMPTZ;
    v_expiry TIMESTAMPTZ;
BEGIN
    SELECT l.*
    INTO v_lease
    FROM execution.leases l
    WHERE l.project_id = p_project
        AND l.task_id = p_task
        AND l.execution_id = p_execution
        AND l.lease_epoch = p_epoch
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_LEASE_NOT_FOUND';
    END IF;

    IF v_lease.owner_id IS DISTINCT FROM p_owner THEN
        RAISE EXCEPTION 'INVALID_LEASE_OWNER';
    END IF;

    v_now := clock_timestamp();

    IF v_lease.state <> 'ACTIVE'
        OR v_lease.released_at IS NOT NULL
        OR v_lease.expires_at <= v_now
    THEN
        RAISE EXCEPTION 'LEASE_NOT_RENEWABLE';
    END IF;

    PERFORM 1
    FROM execution.slots s
    WHERE s.execution_id = p_execution
        AND s.lease_epoch = p_epoch
        AND s.kind = 'AGENT'
        AND s.enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_SLOT_NOT_FOUND';
    END IF;

    v_now := clock_timestamp();

    IF v_lease.expires_at <= v_now THEN
        RAISE EXCEPTION 'LEASE_EXPIRED';
    END IF;

    UPDATE execution.leases
    SET heartbeat_at = v_now,
        expires_at = v_now + INTERVAL '45 seconds'
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch
    RETURNING expires_at INTO v_expiry;

    RETURN v_expiry;
END;
$$;

CREATE FUNCTION execution.mark_expired_leases()
RETURNS INTEGER
LANGUAGE plpgsql
AS $$
DECLARE
    affected INTEGER;
BEGIN
    UPDATE execution.leases
    SET state = 'RECONCILING'
    WHERE state IN ('ACTIVE', 'STOPPING')
        AND released_at IS NULL
        AND expires_at <= clock_timestamp();

    GET DIAGNOSTICS affected = ROW_COUNT;

    RETURN affected;
END;
$$;

REVOKE ALL ON FUNCTION execution.renew_agent_lease(
    UUID, UUID, UUID, BIGINT, TEXT
) FROM PUBLIC;

REVOKE ALL ON FUNCTION execution.mark_expired_leases()
FROM PUBLIC;
