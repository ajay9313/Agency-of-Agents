CREATE TABLE execution.release_evidence (
    execution_id UUID NOT NULL,
    lease_epoch BIGINT NOT NULL,
    stopped_at TIMESTAMPTZ NOT NULL,
    effects_reconciled BOOLEAN NOT NULL
        CHECK (effects_reconciled),
    evidence_ref TEXT NOT NULL
        CHECK (length(trim(evidence_ref)) > 0),
    verified_by TEXT NOT NULL
        CHECK (length(trim(verified_by)) > 0),
    verified_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    consumed_at TIMESTAMPTZ,
    PRIMARY KEY (execution_id, lease_epoch),
    FOREIGN KEY (execution_id, lease_epoch)
        REFERENCES execution.leases(execution_id, lease_epoch),
    CHECK (verified_at >= stopped_at)
);

CREATE FUNCTION execution.release_verified_attempt(
    p_execution UUID,
    p_epoch BIGINT
)
RETURNS VOID
LANGUAGE plpgsql
AS $$
DECLARE
    v_lease execution.leases%ROWTYPE;
    v_status tasks.task_state;
    v_now TIMESTAMPTZ;
BEGIN
    SELECT l.*
    INTO v_lease
    FROM execution.leases l
    WHERE l.execution_id = p_execution
        AND l.lease_epoch = p_epoch
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_LEASE_NOT_FOUND';
    END IF;

    IF v_lease.state NOT IN ('STOPPING', 'RECONCILING')
        OR v_lease.released_at IS NOT NULL
    THEN
        RAISE EXCEPTION 'EXECUTION_NOT_READY_FOR_RELEASE';
    END IF;

    PERFORM 1
    FROM execution.release_evidence e
    WHERE e.execution_id = p_execution
        AND e.lease_epoch = p_epoch
        AND e.effects_reconciled
        AND e.stopped_at >= v_lease.created_at
        AND e.verified_at <= clock_timestamp()
        AND e.consumed_at IS NULL
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'RELEASE_EVIDENCE_REQUIRED';
    END IF;

    SELECT status
    INTO v_status
    FROM tasks.tasks
    WHERE project_id = v_lease.project_id
        AND task_id = v_lease.task_id
    FOR UPDATE;

    IF NOT FOUND OR v_status IN ('ASSIGNED', 'IN_PROGRESS') THEN
        RAISE EXCEPTION 'TASK_STATE_NOT_READY_FOR_RELEASE';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM execution.operations
        WHERE execution_id = p_execution
            AND status IN (
                'PLANNED', 'IN_PROGRESS',
                'UNCERTAIN', 'RECONCILING'
            )
    ) THEN
        RAISE EXCEPTION 'UNRESOLVED_EXECUTION_OPERATIONS';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM llm.requests
        WHERE execution_id = p_execution
            AND status IN (
                'PENDING', 'RESERVED',
                'IN_PROGRESS', 'RECONCILING'
            )
    ) THEN
        RAISE EXCEPTION 'UNRESOLVED_LLM_REQUESTS';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM llm.reservations r
        JOIN llm.requests q
            ON q.request_id = r.request_id
        WHERE q.execution_id = p_execution
            AND r.status IN ('RESERVED', 'RECONCILING')
    ) THEN
        RAISE EXCEPTION 'UNRESOLVED_QUOTA_RESERVATIONS';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM llm.cache_claims
        WHERE execution_id = p_execution
            AND released_at IS NULL
    ) THEN
        RAISE EXCEPTION 'UNRESOLVED_CACHE_CLAIMS';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM execution.slots
        WHERE execution_id = p_execution
            AND kind IN ('LOCAL', 'ONLINE')
    ) THEN
        RAISE EXCEPTION 'INFERENCE_SLOT_STILL_OCCUPIED';
    END IF;

    v_now := clock_timestamp();

    UPDATE execution.resource_claims
    SET released_at = v_now
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch
        AND released_at IS NULL;

    UPDATE execution.slots
    SET execution_id = NULL,
        lease_epoch = NULL,
        claimed_at = NULL
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch
        AND kind = 'AGENT';

    IF NOT FOUND THEN
        RAISE EXCEPTION 'AGENT_SLOT_NOT_FOUND';
    END IF;

    UPDATE execution.leases
    SET state = 'RELEASED',
        released_at = v_now
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch;

    UPDATE execution.release_evidence
    SET consumed_at = v_now
    WHERE execution_id = p_execution
        AND lease_epoch = p_epoch;
END;
$$;

REVOKE ALL ON execution.release_evidence FROM PUBLIC;

REVOKE ALL ON FUNCTION execution.release_verified_attempt(
    UUID, BIGINT
) FROM PUBLIC;
