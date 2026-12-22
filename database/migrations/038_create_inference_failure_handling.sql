CREATE FUNCTION llm.mark_inference_reconciling(
    p_request_id UUID,
    p_worker_id TEXT,
    p_error_code TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_request llm.requests%ROWTYPE;
    v_lease execution.leases%ROWTYPE;
BEGIN
    IF p_error_code IS NULL OR p_error_code NOT IN (
        'INFERENCE_TIMEOUT',
        'INFERENCE_TRANSPORT_ERROR',
        'INFERENCE_RESULT_INVALID',
        'INFERENCE_MODEL_CHANGED',
        'INFERENCE_HEARTBEAT_FAILED',
        'INFERENCE_COMPLETION_UNCERTAIN'
    ) THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_ERROR_CODE';
    END IF;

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

    IF NOT FOUND OR v_lease.released_at IS NOT NULL THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_LEASE';
    END IF;

    SELECT *
    INTO v_request
    FROM llm.requests
    WHERE request_id = p_request_id
    FOR UPDATE;

    IF p_worker_id IS NULL
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
        OR v_request.status NOT IN (
            'RESERVED', 'IN_PROGRESS', 'RECONCILING'
        )
    THEN
        RAISE EXCEPTION 'INFERENCE_RECOVERY_NOT_AUTHORIZED';
    END IF;

    IF v_request.status = 'RECONCILING' THEN
        RETURN jsonb_build_object(
            'status', 'ALREADY_RECONCILING',
            'request_id', p_request_id
        );
    END IF;

    UPDATE llm.requests
    SET status = 'RECONCILING',
        error_code = p_error_code
    WHERE request_id = p_request_id;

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
    VALUES (
        v_request.project_id,
        v_request.task_id,
        v_request.execution_id,
        v_request.correlation_id,
        p_error_code,
        'LLM',
        'Inference requires reconciliation.',
        FALSE,
        jsonb_build_object(
            'request_id', p_request_id,
            'lease_epoch', v_request.lease_epoch
        )
    );

    RETURN jsonb_build_object(
        'status', 'INFERENCE_RECONCILING',
        'request_id', p_request_id,
        'resources_released', FALSE
    );
END;
$$;

REVOKE ALL ON FUNCTION llm.mark_inference_reconciling(
    UUID, TEXT, TEXT
) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.mark_inference_reconciling(
    UUID, TEXT, TEXT
) TO agency_llm_gateway;
