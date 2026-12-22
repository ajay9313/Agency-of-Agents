ALTER TABLE llm.requests
ALTER COLUMN provider_id DROP NOT NULL,
ALTER COLUMN model_id DROP NOT NULL,
ADD COLUMN request_payload JSONB NOT NULL
    CHECK (jsonb_typeof(request_payload) = 'object'),
ADD COLUMN agent_execution_id TEXT NOT NULL
    CHECK (agent_execution_id ~ '^[A-Za-z0-9_-]{1,100}$'),
ADD COLUMN next_eligible_at TIMESTAMPTZ,
ADD CONSTRAINT chk_llm_route_pair
    CHECK (
        (provider_id IS NULL) = (model_id IS NULL)
    ),
ADD CONSTRAINT chk_llm_active_route
    CHECK (
        status NOT IN (
            'RESERVED',
            'IN_PROGRESS',
            'RECONCILING',
            'COMPLETED'
        )
        OR provider_id IS NOT NULL
    );

DROP INDEX llm.uq_llm_outstanding_request;

CREATE UNIQUE INDEX uq_llm_outstanding_request
ON llm.requests(execution_id)
WHERE status IN (
    'PENDING',
    'DEFERRED',
    'RESERVED',
    'IN_PROGRESS',
    'RECONCILING'
);


CREATE FUNCTION llm.create_inference_request(
    p_request JSONB,
    p_authenticated_role TEXT,
    p_agent_execution_id TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_auth JSONB;
    v_existing llm.requests%ROWTYPE;
    v_request_id UUID;
    v_input INTEGER;
    v_output INTEGER;
    v_limit INTEGER;
BEGIN
    IF jsonb_typeof(p_request) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'INVALID_LLM_REQUEST';
    END IF;

    IF NOT (
        p_request ?& ARRAY[
            'schema_version', 'request_id',
            'project_id', 'task_id', 'execution_id',
            'lease_epoch', 'role_id', 'attempt',
            'correlation_id', 'idempotency_key',
            'prompt_version', 'context_refs',
            'output_schema_id', 'task_class',
            'input_budget', 'output_budget'
        ]
    ) OR (
        SELECT COUNT(*) FROM jsonb_object_keys(p_request)
    ) <> 16 THEN
        RAISE EXCEPTION 'INVALID_LLM_REQUEST_FIELDS';
    END IF;

    IF jsonb_typeof(p_request->'input_budget')
            IS DISTINCT FROM 'number'
        OR jsonb_typeof(p_request->'output_budget')
            IS DISTINCT FROM 'number'
        OR jsonb_typeof(p_request->'idempotency_key')
            IS DISTINCT FROM 'string'
        OR p_request->>'idempotency_key'
            !~ '^[A-Za-z0-9._:-]{1,255}$'
    THEN
        RAISE EXCEPTION 'INVALID_LLM_REQUEST_VALUES';
    END IF;

    v_input := (p_request->>'input_budget')::INTEGER;
    v_output := (p_request->>'output_budget')::INTEGER;

    v_limit := CASE p_request->>'task_class'
        WHEN 'CLASSIFICATION' THEN 2048
        WHEN 'ROUTINE' THEN 4096
        WHEN 'CODING' THEN 8192
        WHEN 'COMPLEX_DESIGN' THEN 16384
        ELSE NULL
    END;

    IF v_limit IS NULL
        OR v_input NOT BETWEEN 1 AND 16384
        OR v_output NOT BETWEEN 1 AND 16384
        OR v_input + v_output > v_limit
    THEN
        RAISE EXCEPTION 'TOKEN_BUDGET_EXCEEDED';
    END IF;

    v_auth := llm.authorize_request_context(
        p_request,
        p_authenticated_role,
        p_agent_execution_id
    );

    SELECT *
    INTO v_existing
    FROM llm.requests
    WHERE project_id = (p_request->>'project_id')::UUID
        AND idempotency_key = p_request->>'idempotency_key'
    FOR UPDATE;

    IF FOUND THEN
        IF v_existing.request_payload IS DISTINCT FROM p_request
            OR v_existing.agent_execution_id
                IS DISTINCT FROM p_agent_execution_id
        THEN
            RAISE EXCEPTION 'CONFLICTING_LLM_REQUEST';
        END IF;

        RETURN jsonb_build_object(
            'status', 'REQUEST_ALREADY_EXISTS',
            'request_id', v_existing.request_id,
            'request_status', v_existing.status
        );
    END IF;

    INSERT INTO llm.requests (
        request_id,
        project_id,
        task_id,
        execution_id,
        lease_epoch,
        correlation_id,
        idempotency_key,
        prompt_version,
        policy_version,
        max_output_tokens,
        request_payload,
        agent_execution_id,
        status
    )
    VALUES (
        (p_request->>'request_id')::UUID,
        (p_request->>'project_id')::UUID,
        (p_request->>'task_id')::UUID,
        (p_request->>'execution_id')::UUID,
        (p_request->>'lease_epoch')::BIGINT,
        (p_request->>'correlation_id')::UUID,
        p_request->>'idempotency_key',
        p_request->>'prompt_version',
        (v_auth->>'policy_version')::INTEGER,
        v_output,
        p_request,
        p_agent_execution_id,
        'PENDING'
    )
    RETURNING request_id INTO v_request_id;

    RETURN jsonb_build_object(
        'status', 'REQUEST_CREATED',
        'request_id', v_request_id,
        'request_status', 'PENDING'
    );
END;
$$;

REVOKE ALL ON FUNCTION llm.create_inference_request(
    JSONB, TEXT, TEXT
) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.create_inference_request(
    JSONB, TEXT, TEXT
) TO agency_llm_gateway;
