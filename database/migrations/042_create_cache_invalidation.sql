CREATE FUNCTION llm.invalidate_local_cache(
    p_request_id UUID,
    p_worker_id TEXT,
    p_artifact_id UUID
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
    SELECT *
    INTO v_request
    FROM llm.requests
    WHERE request_id = p_request_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_FOUND';
    END IF;

    IF v_request.cache_key IS NULL
        OR p_artifact_id IS NULL
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
    THEN
        RAISE EXCEPTION 'CACHE_INVALIDATION_NOT_AUTHORIZED';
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
    THEN
        RAISE EXCEPTION 'CACHE_ENTRY_CHANGED';
    END IF;

    UPDATE llm.result_cache
    SET invalidated_at = clock_timestamp()
    WHERE project_id = v_request.project_id
        AND cache_key = v_request.cache_key
        AND validated_artifact_id = p_artifact_id
        AND invalidated_at IS NULL;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'CACHE_INVALIDATION_FAILED';
    END IF;

    RETURN jsonb_build_object(
        'status', 'CACHE_INVALIDATED',
        'request_id', p_request_id,
        'artifact_id', p_artifact_id,
        'cache_claim_retained', TRUE
    );
END;
$$;


REVOKE ALL ON FUNCTION llm.invalidate_local_cache(
    UUID, TEXT, UUID
) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.invalidate_local_cache(
    UUID, TEXT, UUID
) TO agency_llm_gateway;
