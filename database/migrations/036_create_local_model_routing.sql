ALTER TABLE llm.requests
ADD COLUMN worker_id TEXT
    CHECK (worker_id ~ '^[A-Za-z0-9_-]{1,100}$'),
ADD COLUMN input_hash TEXT
    CHECK (input_hash ~ '^[a-f0-9]{64}$'),
ADD COLUMN reserved_at TIMESTAMPTZ;


CREATE FUNCTION llm.reserve_local_inference(
    p_request_id UUID,
    p_worker_id TEXT,
    p_estimated_input INTEGER,
    p_input_hash TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_request llm.requests%ROWTYPE;
    v_model llm.models%ROWTYPE;
    v_auth JSONB;
    v_slot TEXT;
    v_reason TEXT;
    v_next TIMESTAMPTZ;
BEGIN
    IF p_worker_id IS NULL
        OR p_worker_id !~ '^[A-Za-z0-9_-]{1,100}$'
        OR p_input_hash IS NULL
        OR p_input_hash !~ '^[a-f0-9]{64}$'
        OR p_estimated_input IS NULL
        OR p_estimated_input < 1
    THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_RESERVATION';
    END IF;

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

    IF v_request.status NOT IN ('PENDING', 'DEFERRED') THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_ELIGIBLE';
    END IF;

    IF v_request.next_eligible_at > clock_timestamp() THEN
        RETURN jsonb_build_object(
            'status', 'REQUEST_DEFERRED',
            'reason', v_request.error_code,
            'next_eligible_at', v_request.next_eligible_at
        );
    END IF;

    IF v_request.policy_version IS DISTINCT FROM
        (v_auth->>'policy_version')::INTEGER
    THEN
        RAISE EXCEPTION 'LLM_POLICY_VERSION_CHANGED';
    END IF;

    IF p_estimated_input >
        (v_request.request_payload->>'input_budget')::INTEGER
    THEN
        RAISE EXCEPTION 'INPUT_TOKEN_BUDGET_EXCEEDED';
    END IF;

    SELECT m.*
    INTO v_model
    FROM llm.models m
    JOIN llm.providers p
        ON p.provider_id = m.provider_id
    WHERE p.provider_type = 'LOCAL'
        AND p.provider_id = 'OLLAMA'
        AND p.is_enabled
        AND p.privacy_verified
        AND p.base_url = 'http://127.0.0.1:11434'
        AND m.status = 'ACTIVE'
        AND m.stable_version
        AND m.configuration->'local_only' = 'true'::JSONB
        AND m.capabilities->'completion' = 'true'::JSONB
        AND (m.capabilities->'task_classes') ?
            (v_request.request_payload->>'task_class')
        AND m.context_limit >=
            (v_request.request_payload->>'input_budget')::INTEGER
            + v_request.max_output_tokens
        AND m.output_limit >= v_request.max_output_tokens
    ORDER BY m.model_id
    LIMIT 1
    FOR SHARE OF m, p;

    IF NOT FOUND THEN
        v_reason := 'NO_ELIGIBLE_LOCAL_MODEL';
    ELSE
        SELECT slot_id
        INTO v_slot
        FROM execution.slots
        WHERE kind = 'LOCAL'
            AND enabled
            AND execution_id IS NULL
        ORDER BY slot_number
        LIMIT 1
        FOR UPDATE SKIP LOCKED;

        IF NOT FOUND THEN
            v_reason := 'NO_LOCAL_INFERENCE_SLOT';
        END IF;
    END IF;

    IF v_reason IS NOT NULL THEN
        v_next := clock_timestamp() + INTERVAL '30 seconds';

        UPDATE llm.requests
        SET status = 'DEFERRED',
            error_code = v_reason,
            next_eligible_at = v_next
        WHERE request_id = p_request_id;

        RETURN jsonb_build_object(
            'status', 'REQUEST_DEFERRED',
            'reason', v_reason,
            'next_eligible_at', v_next
        );
    END IF;

    PERFORM 1
    FROM execution.leases
    WHERE execution_id = v_request.execution_id
        AND lease_epoch = v_request.lease_epoch
        AND state = 'ACTIVE'
        AND released_at IS NULL
        AND expires_at > clock_timestamp();

    IF NOT FOUND THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_LEASE';
    END IF;

    UPDATE execution.slots
    SET execution_id = v_request.execution_id,
        lease_epoch = v_request.lease_epoch,
        claimed_at = clock_timestamp()
    WHERE slot_id = v_slot;

    UPDATE llm.requests
    SET provider_id = v_model.provider_id,
        model_id = v_model.model_id,
        estimated_input_tokens = p_estimated_input,
        worker_id = p_worker_id,
        input_hash = p_input_hash,
        reserved_at = clock_timestamp(),
        status = 'RESERVED',
        error_code = NULL,
        next_eligible_at = NULL
    WHERE request_id = p_request_id;

    RETURN jsonb_build_object(
        'status', 'INFERENCE_RESERVED',
        'request_id', p_request_id,
        'provider_id', v_model.provider_id,
        'model_id', v_model.model_id,
        'model_name', v_model.model_name,
        'model_version', v_model.model_version,
        'context_limit', v_model.context_limit,
        'output_limit', v_model.output_limit,
        'slot_id', v_slot
    );
END;
$$;

REVOKE ALL ON FUNCTION llm.reserve_local_inference(
    UUID, TEXT, INTEGER, TEXT
) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.reserve_local_inference(
    UUID, TEXT, INTEGER, TEXT
) TO agency_llm_gateway;
