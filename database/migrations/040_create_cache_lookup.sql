ALTER TABLE llm.requests
ADD COLUMN cache_key TEXT
    CHECK (cache_key ~ '^[a-f0-9]{64}$'),
ADD COLUMN cache_provider_policy_version INTEGER
    CHECK (cache_provider_policy_version > 0),
ADD CONSTRAINT chk_llm_cache_identity
CHECK (
    (cache_key IS NULL) =
    (cache_provider_policy_version IS NULL)
);


CREATE FUNCTION llm.prepare_local_cache(
    p_request_id UUID,
    p_worker_id TEXT,
    p_cache_key TEXT,
    p_provider_policy_version INTEGER
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_request llm.requests%ROWTYPE;
    v_artifact artifacts.artifacts%ROWTYPE;
    v_model llm.models%ROWTYPE;
    v_provider_policy INTEGER;
    v_auth JSONB;
    v_now TIMESTAMPTZ;
BEGIN
    IF p_worker_id IS NULL
        OR p_worker_id !~ '^[A-Za-z0-9_-]{1,100}$'
    THEN
        RAISE EXCEPTION 'INVALID_CACHE_WORKER';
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

    IF v_request.status <> 'RESERVED'
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
        OR v_request.provider_id IS DISTINCT FROM 'OLLAMA'
        OR v_request.policy_version IS DISTINCT FROM
            (v_auth->>'policy_version')::INTEGER
    THEN
        RAISE EXCEPTION 'CACHE_ACCESS_NOT_AUTHORIZED';
    END IF;

    SELECT m.*
    INTO v_model
    FROM llm.models m
    JOIN llm.providers p
        ON p.provider_id = m.provider_id
    WHERE m.model_id = v_request.model_id
        AND p.provider_id = 'OLLAMA'
        AND p.provider_type = 'LOCAL'
        AND p.is_enabled
        AND p.privacy_verified
        AND m.status = 'ACTIVE'
        AND m.stable_version
        AND m.configuration->'local_only' = 'true'::JSONB
    FOR SHARE OF m, p;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'CACHE_MODEL_NOT_AUTHORIZED';
    END IF;

    SELECT policy_version
    INTO v_provider_policy
    FROM llm.providers
    WHERE provider_id = 'OLLAMA';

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

    IF v_auth->>'instruction'
            IS DISTINCT FROM 'AGENCY_LLM_GATEWAY_SMOKE_TEST'
        OR v_request.request_payload->>'role_id'
            IS DISTINCT FROM 'PM'
        OR v_request.prompt_version
            IS DISTINCT FROM 'gateway-smoke-v1'
        OR v_request.request_payload->>'output_schema_id'
            IS DISTINCT FROM 'gateway-smoke-result-v1'
        OR v_request.request_payload->>'task_class'
            IS DISTINCT FROM 'CLASSIFICATION'
        OR v_request.request_payload->'context_refs'
            IS DISTINCT FROM '[]'::JSONB
    THEN
        IF v_request.cache_key IS NOT NULL THEN
            RAISE EXCEPTION 'CACHE_ELIGIBILITY_CHANGED';
        END IF;

        RETURN jsonb_build_object(
            'status', 'CACHE_DISABLED',
            'reason', 'REQUEST_NOT_APPROVED_FOR_CACHING'
        );
    END IF;

    IF p_cache_key IS NULL
        AND p_provider_policy_version IS NULL
    THEN
        RETURN jsonb_build_object(
            'status', 'CACHE_POLICY_READY',
            'model_id', v_model.model_id,
            'model_version', v_model.model_version,
            'policy_version', v_request.policy_version,
            'provider_policy_version', v_provider_policy
        );
    END IF;

    IF p_cache_key IS NULL
        OR p_cache_key !~ '^[a-f0-9]{64}$'
        OR p_provider_policy_version IS DISTINCT FROM
            v_provider_policy
    THEN
        RAISE EXCEPTION 'INVALID_CACHE_IDENTITY';
    END IF;

    IF v_request.cache_key IS NOT NULL
        AND (
            v_request.cache_key IS DISTINCT FROM p_cache_key
            OR v_request.cache_provider_policy_version
                IS DISTINCT FROM v_provider_policy
        )
    THEN
        RAISE EXCEPTION 'CACHE_IDENTITY_CHANGED';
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

    v_now := clock_timestamp();

    INSERT INTO llm.cache_claims (
        project_id,
        task_id,
        execution_id,
        lease_epoch,
        cache_key,
        claimed_at,
        expires_at
    )
    VALUES (
        v_request.project_id,
        v_request.task_id,
        v_request.execution_id,
        v_request.lease_epoch,
        p_cache_key,
        v_now,
        v_now + INTERVAL '10 minutes'
    )
    ON CONFLICT (project_id, cache_key)
        WHERE released_at IS NULL
    DO NOTHING;

    IF NOT FOUND THEN
        PERFORM 1
        FROM llm.cache_claims
        WHERE project_id = v_request.project_id
            AND task_id = v_request.task_id
            AND execution_id = v_request.execution_id
            AND lease_epoch = v_request.lease_epoch
            AND cache_key = p_cache_key
            AND released_at IS NULL
            AND expires_at > clock_timestamp()
        FOR UPDATE;

        IF NOT FOUND THEN
            RETURN jsonb_build_object(
                'status', 'CACHE_BUSY',
                'reason', 'EXISTING_CACHE_CLAIM'
            );
        END IF;
    END IF;

    UPDATE llm.requests
    SET cache_key = p_cache_key,
        cache_provider_policy_version = v_provider_policy
    WHERE request_id = p_request_id;

    SELECT a.*
    INTO v_artifact
    FROM llm.result_cache c
    JOIN artifacts.artifacts a
        ON a.project_id = c.project_id
        AND a.artifact_id = c.validated_artifact_id
    JOIN llm.requests source
        ON source.request_id = a.artifact_id
        AND source.result_artifact_id = a.artifact_id
    WHERE c.project_id = v_request.project_id
        AND c.cache_key = p_cache_key
        AND c.model_id = v_request.model_id
        AND c.prompt_version = v_request.prompt_version
        AND c.policy_version = v_request.policy_version
        AND c.invalidated_at IS NULL
        AND c.expires_at > clock_timestamp()
        AND a.task_id = v_request.task_id
        AND a.artifact_type = 'LLM_RESULT'
        AND a.validation_status = 'VALIDATED'
        AND source.project_id = v_request.project_id
        AND source.task_id = v_request.task_id
        AND source.model_id = v_request.model_id
        AND source.status = 'COMPLETED'
        AND source.cache_hit = FALSE
        AND source.cache_key = p_cache_key
        AND source.cache_provider_policy_version =
            v_provider_policy
        AND source.request_payload->>'role_id' =
            v_request.request_payload->>'role_id'
    FOR SHARE OF c, a, source;

    IF FOUND THEN
        RETURN jsonb_build_object(
            'status', 'CACHE_HIT_CANDIDATE',
            'artifact', jsonb_build_object(
                'artifact_id', v_artifact.artifact_id,
                'project_id', v_artifact.project_id,
                'relative_path', v_artifact.relative_path,
                'content_hash', v_artifact.content_hash,
                'file_size_bytes', v_artifact.file_size_bytes
            ),
            'verification_required', TRUE
        );
    END IF;

    RETURN jsonb_build_object(
        'status', 'CACHE_MISS',
        'request_id', p_request_id,
        'cache_key', p_cache_key,
        'cache_claim_acquired', TRUE
    );
END;
$$;


REVOKE ALL ON FUNCTION llm.prepare_local_cache(
    UUID, TEXT, TEXT, INTEGER
) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.prepare_local_cache(
    UUID, TEXT, TEXT, INTEGER
) TO agency_llm_gateway;
