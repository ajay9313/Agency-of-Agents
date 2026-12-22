ALTER FUNCTION llm.complete_local_inference(
    UUID, TEXT, TEXT, TEXT, JSONB, BIGINT, BIGINT, BIGINT
)
RENAME TO complete_local_inference_uncached;


REVOKE ALL ON FUNCTION llm.complete_local_inference_uncached(
    UUID, TEXT, TEXT, TEXT, JSONB, BIGINT, BIGINT, BIGINT
) FROM agency_llm_gateway;


CREATE FUNCTION llm.complete_local_inference(
    p_request_id UUID,
    p_worker_id TEXT,
    p_input_hash TEXT,
    p_model_version TEXT,
    p_metadata JSONB,
    p_actual_input BIGINT,
    p_actual_output BIGINT,
    p_duration_ms BIGINT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_request llm.requests%ROWTYPE;
    v_result JSONB;
    v_cache_stored BOOLEAN := FALSE;
    v_now TIMESTAMPTZ;
BEGIN
    v_result := llm.complete_local_inference_uncached(
        p_request_id,
        p_worker_id,
        p_input_hash,
        p_model_version,
        p_metadata,
        p_actual_input,
        p_actual_output,
        p_duration_ms
    );

    SELECT *
    INTO v_request
    FROM llm.requests
    WHERE request_id = p_request_id
    FOR UPDATE;

    IF v_request.cache_key IS NULL THEN
        RETURN v_result || jsonb_build_object(
            'cache_stored', FALSE
        );
    END IF;

    PERFORM 1
    FROM llm.providers
    WHERE provider_id = v_request.provider_id
        AND policy_version =
            v_request.cache_provider_policy_version
        AND is_enabled
        AND privacy_verified
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'CACHE_POLICY_CHANGED';
    END IF;

    PERFORM 1
    FROM llm.cache_claims
    WHERE project_id = v_request.project_id
        AND task_id = v_request.task_id
        AND execution_id = v_request.execution_id
        AND lease_epoch = v_request.lease_epoch
        AND cache_key = v_request.cache_key
        AND released_at IS NULL
        AND expires_at > clock_timestamp()
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'VALID_CACHE_CLAIM_REQUIRED';
    END IF;

    v_now := clock_timestamp();

    INSERT INTO llm.result_cache AS c (
        cache_id,
        project_id,
        model_id,
        cache_key,
        prompt_version,
        policy_version,
        input_refs,
        validated_artifact_id,
        created_at,
        expires_at
    )
    VALUES (
        gen_random_uuid(),
        v_request.project_id,
        v_request.model_id,
        v_request.cache_key,
        v_request.prompt_version,
        v_request.policy_version,
        '[]'::JSONB,
        v_request.result_artifact_id,
        v_now,
        v_now + INTERVAL '1 hour'
    )
    ON CONFLICT (project_id, cache_key)
    DO UPDATE SET
        model_id = EXCLUDED.model_id,
        prompt_version = EXCLUDED.prompt_version,
        policy_version = EXCLUDED.policy_version,
        input_refs = EXCLUDED.input_refs,
        validated_artifact_id = EXCLUDED.validated_artifact_id,
        created_at = EXCLUDED.created_at,
        expires_at = EXCLUDED.expires_at,
        invalidated_at = NULL
    WHERE c.invalidated_at IS NOT NULL
        OR c.expires_at <= clock_timestamp();

    v_cache_stored := FOUND;

    UPDATE llm.cache_claims
    SET released_at = clock_timestamp()
    WHERE project_id = v_request.project_id
        AND task_id = v_request.task_id
        AND execution_id = v_request.execution_id
        AND lease_epoch = v_request.lease_epoch
        AND cache_key = v_request.cache_key
        AND released_at IS NULL;

    RETURN v_result || jsonb_build_object(
        'cache_stored', v_cache_stored,
        'cache_claim_released', TRUE
    );
END;
$$;


CREATE FUNCTION llm.complete_cached_local_inference(
    p_request_id UUID,
    p_worker_id TEXT,
    p_input_hash TEXT,
    p_artifact_id UUID,
    p_verified_hash TEXT,
    p_duration_ms BIGINT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_request llm.requests%ROWTYPE;
    v_cache JSONB;
BEGIN
    IF p_artifact_id IS NULL
        OR p_verified_hash IS NULL
        OR p_verified_hash !~ '^[a-f0-9]{64}$'
        OR p_input_hash IS NULL
        OR p_duration_ms IS NULL
        OR p_duration_ms < 0
    THEN
        RAISE EXCEPTION 'INVALID_CACHE_VERIFICATION';
    END IF;

    SELECT *
    INTO v_request
    FROM llm.requests
    WHERE request_id = p_request_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_FOUND';
    END IF;

    IF v_request.cache_key IS NULL
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
        OR v_request.input_hash IS DISTINCT FROM p_input_hash
    THEN
        RAISE EXCEPTION 'CACHE_COMPLETION_NOT_AUTHORIZED';
    END IF;

    v_cache := llm.prepare_local_cache(
        p_request_id,
        p_worker_id,
        v_request.cache_key,
        v_request.cache_provider_policy_version
    );

    IF v_cache->>'status'
            IS DISTINCT FROM 'CACHE_HIT_CANDIDATE'
        OR (v_cache->'artifact'->>'artifact_id')::UUID
            IS DISTINCT FROM p_artifact_id
        OR v_cache->'artifact'->>'content_hash'
            IS DISTINCT FROM p_verified_hash
    THEN
        RAISE EXCEPTION 'CACHE_VERIFICATION_FAILED';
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

    UPDATE llm.requests
    SET status = 'COMPLETED',
        result_artifact_id = p_artifact_id,
        actual_input_tokens = 0,
        actual_output_tokens = 0,
        duration_ms = p_duration_ms,
        cache_hit = TRUE,
        completed_at = clock_timestamp(),
        error_code = NULL
    WHERE request_id = p_request_id
        AND status = 'RESERVED';

    IF NOT FOUND THEN
        RAISE EXCEPTION 'INVALID_CACHE_REQUEST_STATE';
    END IF;

    INSERT INTO observability.inference_metrics (
        request_id,
        input_tokens,
        output_tokens,
        is_estimated,
        duration_ms,
        cache_hit
    )
    VALUES (
        p_request_id,
        0,
        0,
        FALSE,
        p_duration_ms,
        TRUE
    );

    UPDATE execution.slots
    SET execution_id = NULL,
        lease_epoch = NULL,
        claimed_at = NULL
    WHERE execution_id = v_request.execution_id
        AND lease_epoch = v_request.lease_epoch
        AND kind = 'LOCAL';

    IF NOT FOUND THEN
        RAISE EXCEPTION 'INFERENCE_SLOT_NOT_FOUND';
    END IF;

    UPDATE llm.cache_claims
    SET released_at = clock_timestamp()
    WHERE project_id = v_request.project_id
        AND task_id = v_request.task_id
        AND execution_id = v_request.execution_id
        AND lease_epoch = v_request.lease_epoch
        AND cache_key = v_request.cache_key
        AND released_at IS NULL;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'CACHE_CLAIM_NOT_FOUND';
    END IF;

    RETURN jsonb_build_object(
        'status', 'INFERENCE_COMPLETED',
        'request_id', p_request_id,
        'artifact_id', p_artifact_id,
        'cache_hit', TRUE,
        'input_tokens', 0,
        'output_tokens', 0,
        'inference_slot_released', TRUE,
        'cache_claim_released', TRUE
    );
END;
$$;


REVOKE ALL ON FUNCTION llm.complete_local_inference(
    UUID, TEXT, TEXT, TEXT, JSONB, BIGINT, BIGINT, BIGINT
) FROM PUBLIC;

REVOKE ALL ON FUNCTION llm.complete_cached_local_inference(
    UUID, TEXT, TEXT, UUID, TEXT, BIGINT
) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.complete_local_inference(
    UUID, TEXT, TEXT, TEXT, JSONB, BIGINT, BIGINT, BIGINT
) TO agency_llm_gateway;

GRANT EXECUTE ON FUNCTION llm.complete_cached_local_inference(
    UUID, TEXT, TEXT, UUID, TEXT, BIGINT
) TO agency_llm_gateway;
