ALTER TABLE llm.requests
ADD COLUMN result_artifact_id UUID,
ADD CONSTRAINT fk_llm_request_result_artifact
FOREIGN KEY (project_id, result_artifact_id)
REFERENCES artifacts.artifacts(project_id, artifact_id);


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
    v_model llm.models%ROWTYPE;
    v_auth JSONB;
    v_artifact UUID;
    v_slot TEXT;
    v_size BIGINT;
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

    IF v_request.status <> 'IN_PROGRESS'
        OR v_request.provider_id IS DISTINCT FROM 'OLLAMA'
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
        OR v_request.input_hash IS DISTINCT FROM p_input_hash
        OR v_request.policy_version IS DISTINCT FROM
            (v_auth->>'policy_version')::INTEGER
    THEN
        RAISE EXCEPTION 'INFERENCE_COMPLETION_NOT_AUTHORIZED';
    END IF;

    SELECT m.*
    INTO v_model
    FROM llm.models m
    JOIN llm.providers p
        ON p.provider_id = m.provider_id
    WHERE m.model_id = v_request.model_id
        AND m.model_version = p_model_version
        AND m.status = 'ACTIVE'
        AND p.is_enabled
        AND p.privacy_verified
    FOR SHARE OF m, p;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'MODEL_VERSION_NOT_AUTHORIZED';
    END IF;

    IF p_actual_input IS NULL
        OR p_actual_output IS NULL
        OR p_duration_ms IS NULL
        OR p_actual_input < 1
        OR p_actual_output < 1
        OR p_duration_ms < 0
        OR p_actual_input > v_request.estimated_input_tokens
        OR p_actual_output > v_request.max_output_tokens
        OR p_actual_input + p_actual_output > v_model.context_limit
    THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_TOKEN_USAGE';
    END IF;

    IF jsonb_typeof(p_metadata) IS DISTINCT FROM 'object'
        OR jsonb_typeof(p_metadata->'content_hash')
            IS DISTINCT FROM 'string'
        OR jsonb_typeof(p_metadata->'file_size_bytes')
            IS DISTINCT FROM 'number'
        OR p_metadata->>'content_hash' !~ '^[a-f0-9]{64}$'
    THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_ARTIFACT';
    END IF;

    v_artifact := (p_metadata->>'artifact_id')::UUID;
    v_size := (p_metadata->>'file_size_bytes')::BIGINT;

    IF v_artifact IS DISTINCT FROM p_request_id
        OR (p_metadata->>'project_id')::UUID
            IS DISTINCT FROM v_request.project_id
        OR p_metadata->>'relative_path'
            IS DISTINCT FROM ('artifacts/' || v_artifact || '.bin')
        OR v_size NOT BETWEEN 1 AND 2097152
    THEN
        RAISE EXCEPTION 'INVALID_RESULT_ARTIFACT_SCOPE';
    END IF;

    SELECT slot_id
    INTO v_slot
    FROM execution.slots
    WHERE execution_id = v_request.execution_id
        AND lease_epoch = v_request.lease_epoch
        AND kind = 'LOCAL'
        AND enabled
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'INFERENCE_SLOT_NOT_FOUND';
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

    INSERT INTO artifacts.artifacts (
        artifact_id,
        project_id,
        task_id,
        artifact_type,
        name,
        relative_path,
        content_hash,
        file_size_bytes,
        created_by,
        validation_status,
        validated_at,
        change_reason
    )
    VALUES (
        v_artifact,
        v_request.project_id,
        v_request.task_id,
        'LLM_RESULT',
        'LLM result ' || p_request_id::TEXT,
        p_metadata->>'relative_path',
        p_metadata->>'content_hash',
        v_size,
        'agency_llm_gateway',
        'VALIDATED',
        clock_timestamp(),
        'STRUCTURED_OUTPUT_VALIDATION_ONLY'
    );

    UPDATE llm.requests
    SET status = 'COMPLETED',
        result_artifact_id = v_artifact,
        actual_input_tokens = p_actual_input,
        actual_output_tokens = p_actual_output,
        duration_ms = p_duration_ms,
        completed_at = clock_timestamp(),
        error_code = NULL
    WHERE request_id = p_request_id;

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
        p_actual_input,
        p_actual_output,
        FALSE,
        p_duration_ms,
        FALSE
    );

    UPDATE execution.slots
    SET execution_id = NULL,
        lease_epoch = NULL,
        claimed_at = NULL
    WHERE slot_id = v_slot;

    RETURN jsonb_build_object(
        'status', 'INFERENCE_COMPLETED',
        'request_id', p_request_id,
        'artifact_id', v_artifact,
        'input_tokens', p_actual_input,
        'output_tokens', p_actual_output,
        'inference_slot_released', TRUE
    );
END;
$$;

REVOKE ALL ON FUNCTION llm.complete_local_inference(
    UUID, TEXT, TEXT, TEXT, JSONB, BIGINT, BIGINT, BIGINT
) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.complete_local_inference(
    UUID, TEXT, TEXT, TEXT, JSONB, BIGINT, BIGINT, BIGINT
) TO agency_llm_gateway;
