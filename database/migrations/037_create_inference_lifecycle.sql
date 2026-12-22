ALTER TABLE llm.requests
ADD COLUMN started_at TIMESTAMPTZ,
ADD COLUMN last_heartbeat_at TIMESTAMPTZ;


CREATE FUNCTION llm.begin_local_inference(
    p_request_id UUID,
    p_worker_id TEXT,
    p_input_hash TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_request llm.requests%ROWTYPE;
    v_lease execution.leases%ROWTYPE;
    v_auth JSONB;
    v_expiry TIMESTAMPTZ;
BEGIN
    SELECT *
    INTO v_request
    FROM llm.requests
    WHERE request_id = p_request_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_FOUND';
    END IF;

    v_auth := llm.authorize_request_context(
        v_request.request_payload,
        v_request.request_payload->>'role_id',
        v_request.agent_execution_id
    );

    SELECT *
    INTO v_request
    FROM llm.requests
    WHERE request_id = p_request_id
    FOR UPDATE;

    IF v_request.status <> 'RESERVED'
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
        OR v_request.input_hash IS DISTINCT FROM p_input_hash
        OR v_request.policy_version IS DISTINCT FROM
            (v_auth->>'policy_version')::INTEGER
    THEN
        RAISE EXCEPTION 'INFERENCE_START_NOT_AUTHORIZED';
    END IF;

    PERFORM 1
    FROM llm.models m
    JOIN llm.providers p
        ON p.provider_id = m.provider_id
    WHERE m.model_id = v_request.model_id
        AND p.provider_id = 'OLLAMA'
        AND p.is_enabled
        AND p.privacy_verified
        AND p.base_url = 'http://127.0.0.1:11434'
        AND m.status = 'ACTIVE'
        AND m.stable_version
        AND m.configuration->'local_only' = 'true'::JSONB
    FOR SHARE OF m, p;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'MODEL_NOT_AUTHORIZED';
    END IF;

    PERFORM 1
    FROM execution.slots
    WHERE execution_id = v_request.execution_id
        AND lease_epoch = v_request.lease_epoch
        AND kind = 'LOCAL'
        AND enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'INFERENCE_SLOT_NOT_FOUND';
    END IF;

    SELECT *
    INTO v_lease
    FROM execution.leases
    WHERE execution_id = v_request.execution_id
        AND lease_epoch = v_request.lease_epoch;

    v_expiry := execution.renew_agent_lease(
        v_lease.project_id,
        v_lease.task_id,
        v_lease.execution_id,
        v_lease.lease_epoch,
        v_lease.owner_id
    );

    UPDATE llm.requests
    SET status = 'IN_PROGRESS',
        started_at = clock_timestamp(),
        last_heartbeat_at = clock_timestamp()
    WHERE request_id = p_request_id;

    RETURN jsonb_build_object(
        'status', 'INFERENCE_STARTED',
        'request_id', p_request_id,
        'expires_at', v_expiry
    );
END;
$$;


CREATE FUNCTION llm.renew_inference_heartbeat(
    p_request_id UUID,
    p_worker_id TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_request llm.requests%ROWTYPE;
    v_lease execution.leases%ROWTYPE;
    v_expiry TIMESTAMPTZ;
BEGIN
    SELECT *
    INTO v_request
    FROM llm.requests
    WHERE request_id = p_request_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_FOUND';
    END IF;

    SELECT *
    INTO v_lease
    FROM execution.leases
    WHERE execution_id = v_request.execution_id
        AND lease_epoch = v_request.lease_epoch
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_LEASE_NOT_FOUND';
    END IF;

    SELECT *
    INTO v_request
    FROM llm.requests
    WHERE request_id = p_request_id
    FOR UPDATE;

    IF v_request.status <> 'IN_PROGRESS'
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
    THEN
        RAISE EXCEPTION 'INFERENCE_HEARTBEAT_NOT_AUTHORIZED';
    END IF;

    PERFORM 1
    FROM tasks.tasks
    WHERE project_id = v_lease.project_id
        AND task_id = v_lease.task_id
        AND status = 'IN_PROGRESS'
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TASK_NOT_IN_PROGRESS';
    END IF;

    PERFORM 1
    FROM execution.slots
    WHERE execution_id = v_lease.execution_id
        AND lease_epoch = v_lease.lease_epoch
        AND kind = 'LOCAL'
        AND enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'INFERENCE_SLOT_NOT_FOUND';
    END IF;

    v_expiry := execution.renew_agent_lease(
        v_lease.project_id,
        v_lease.task_id,
        v_lease.execution_id,
        v_lease.lease_epoch,
        v_lease.owner_id
    );

    UPDATE llm.requests
    SET last_heartbeat_at = clock_timestamp()
    WHERE request_id = p_request_id;

    RETURN jsonb_build_object(
        'status', 'INFERENCE_HEARTBEAT_RENEWED',
        'request_id', p_request_id,
        'expires_at', v_expiry
    );
END;
$$;


REVOKE ALL ON FUNCTION llm.begin_local_inference(
    UUID, TEXT, TEXT
) FROM PUBLIC;

REVOKE ALL ON FUNCTION llm.renew_inference_heartbeat(
    UUID, TEXT
) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.begin_local_inference(
    UUID, TEXT, TEXT
) TO agency_llm_gateway;

GRANT EXECUTE ON FUNCTION llm.renew_inference_heartbeat(
    UUID, TEXT
) TO agency_llm_gateway;
