-- Migration 047: Least-privilege gateway service read/worker access functions and dual-mode heartbeat

CREATE OR REPLACE FUNCTION llm.get_gateway_status()
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_control llm.gateway_control%ROWTYPE;
    v_dispatch BOOLEAN := FALSE;
    v_local_enabled INTEGER := 0;
    v_local_occupied INTEGER := 0;
    v_online_enabled INTEGER := 0;
    v_online_occupied INTEGER := 0;
BEGIN
    SELECT gc.*
    INTO v_control
    FROM llm.gateway_control gc
    WHERE gc.singleton = TRUE;

    SELECT COALESCE(dc.enabled, FALSE)
    INTO v_dispatch
    FROM execution.dispatch_control dc
    WHERE dc.singleton = TRUE;

    SELECT
        COUNT(*) FILTER (WHERE s.kind = 'LOCAL' AND s.enabled),
        COUNT(*) FILTER (WHERE s.kind = 'LOCAL' AND s.execution_id IS NOT NULL),
        COUNT(*) FILTER (WHERE s.kind = 'ONLINE' AND s.enabled),
        COUNT(*) FILTER (WHERE s.kind = 'ONLINE' AND s.execution_id IS NOT NULL)
    INTO v_local_enabled, v_local_occupied, v_online_enabled, v_online_occupied
    FROM execution.slots s;

    RETURN jsonb_build_object(
        'gateway_enabled', COALESCE(v_control.enabled, FALSE),
        'online_enabled', COALESCE(v_control.online_enabled, FALSE),
        'dispatch_enabled', v_dispatch,
        'policy_version', COALESCE(v_control.policy_version, 1),
        'slots', jsonb_build_object(
            'local_enabled', v_local_enabled,
            'local_occupied', v_local_occupied,
            'online_enabled', v_online_enabled,
            'online_occupied', v_online_occupied
        )
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.get_inference_request_status(
    p_request_id UUID,
    p_authenticated_role TEXT,
    p_agent_execution_id TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_req llm.requests%ROWTYPE;
    v_artifact JSONB := NULL;
BEGIN
    IF p_request_id IS NULL
        OR p_authenticated_role IS NULL
        OR p_authenticated_role !~ '^[A-Z][A-Z0-9-]{0,49}$'
        OR p_agent_execution_id IS NULL
        OR p_agent_execution_id !~ '^[A-Za-z0-9_-]{1,100}$'
    THEN
        RAISE EXCEPTION 'INVALID_STATUS_QUERY';
    END IF;

    SELECT r.*
    INTO v_req
    FROM llm.requests r
    WHERE r.request_id = p_request_id;

    IF NOT FOUND
        OR (v_req.request_payload->>'role_id') IS DISTINCT FROM p_authenticated_role
        OR v_req.agent_execution_id IS DISTINCT FROM p_agent_execution_id
    THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_FOUND';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM execution.agent_starts s
        WHERE s.execution_id = v_req.execution_id
          AND s.lease_epoch = v_req.lease_epoch
          AND s.agent_execution_id = p_agent_execution_id
    ) THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_FOUND';
    END IF;

    IF v_req.status = 'COMPLETED' AND v_req.result_artifact_id IS NOT NULL THEN
        SELECT jsonb_build_object(
            'artifact_id', a.artifact_id,
            'project_id', a.project_id,
            'relative_path', a.relative_path,
            'content_hash', a.content_hash,
            'file_size_bytes', a.file_size_bytes,
            'validation_status', a.validation_status
        )
        INTO v_artifact
        FROM artifacts.artifacts a
        WHERE a.project_id = v_req.project_id
          AND a.artifact_id = v_req.result_artifact_id
          AND a.validation_status = 'VALIDATED';
    END IF;

    RETURN jsonb_build_object(
        'request_id', v_req.request_id,
        'project_id', v_req.project_id,
        'task_id', v_req.task_id,
        'execution_id', v_req.execution_id,
        'lease_epoch', v_req.lease_epoch,
        'role_id', v_req.request_payload->>'role_id',
        'status', v_req.status,
        'provider_id', v_req.provider_id,
        'model_id', v_req.model_id,
        'prompt_version', v_req.prompt_version,
        'output_schema_id', v_req.request_payload->>'output_schema_id',
        'policy_version', v_req.policy_version,
        'cache_hit', v_req.cache_hit,
        'fallback_used', v_req.fallback_used,
        'estimated_input_tokens', v_req.estimated_input_tokens,
        'max_output_tokens', v_req.max_output_tokens,
        'actual_input_tokens', v_req.actual_input_tokens,
        'actual_output_tokens', v_req.actual_output_tokens,
        'duration_ms', v_req.duration_ms,
        'error_code', v_req.error_code,
        'next_eligible_at', v_req.next_eligible_at,
        'created_at', v_req.created_at,
        'completed_at', v_req.completed_at,
        'artifact', v_artifact
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.list_eligible_requests(
    p_limit INTEGER DEFAULT 5
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_now TIMESTAMPTZ := clock_timestamp();
    v_enabled BOOLEAN := FALSE;
    v_limit INTEGER := GREATEST(1, LEAST(COALESCE(p_limit, 5), 20));
    v_items JSONB := '[]'::jsonb;
BEGIN
    SELECT COALESCE(gc.enabled, FALSE)
    INTO v_enabled
    FROM llm.gateway_control gc
    WHERE gc.singleton = TRUE;

    IF NOT v_enabled THEN
        RETURN jsonb_build_object(
            'gateway_enabled', FALSE,
            'requests', '[]'::jsonb
        );
    END IF;

    SELECT COALESCE(jsonb_agg(item ORDER BY op_class DESC, prio DESC, created_at ASC, req_id ASC), '[]'::jsonb)
    INTO v_items
    FROM (
        SELECT
            t.operational_class AS op_class,
            t.priority AS prio,
            r.created_at AS created_at,
            r.request_id AS req_id,
            jsonb_build_object(
                'request_id', r.request_id,
                'project_id', r.project_id,
                'task_id', r.task_id,
                'execution_id', r.execution_id,
                'lease_epoch', r.lease_epoch,
                'role_id', r.request_payload->>'role_id',
                'prompt_version', r.prompt_version,
                'output_schema_id', r.request_payload->>'output_schema_id',
                'task_class', r.request_payload->>'task_class',
                'input_budget', (r.request_payload->>'input_budget')::INTEGER,
                'output_budget', r.max_output_tokens,
                'context_refs', r.request_payload->'context_refs',
                'policy_version', r.policy_version,
                'status', r.status,
                'instruction', t.instruction,
                'acceptance_criteria', t.acceptance_criteria,
                'request_payload', r.request_payload
            ) AS item
        FROM llm.requests r
        JOIN execution.leases l
            ON l.execution_id = r.execution_id
           AND l.lease_epoch = r.lease_epoch
        JOIN tasks.tasks t
            ON t.project_id = r.project_id
           AND t.task_id = r.task_id
        WHERE r.status IN ('PENDING', 'DEFERRED')
          AND (r.next_eligible_at IS NULL OR r.next_eligible_at <= v_now)
          AND l.state = 'ACTIVE'
          AND l.released_at IS NULL
          AND l.expires_at > v_now
          AND t.status = 'IN_PROGRESS'
        ORDER BY t.operational_class DESC, t.priority DESC, r.created_at ASC, r.request_id ASC
        LIMIT v_limit
    ) sub;

    RETURN jsonb_build_object(
        'gateway_enabled', TRUE,
        'requests', v_items
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.get_reserved_execution_plan(
    p_request_id UUID,
    p_worker_id TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_req llm.requests%ROWTYPE;
    v_prov llm.providers%ROWTYPE;
    v_model llm.models%ROWTYPE;
    v_reservations JSONB := '[]'::jsonb;
BEGIN
    IF p_request_id IS NULL
        OR p_worker_id IS NULL
        OR p_worker_id !~ '^[A-Za-z0-9_-]{1,100}$'
    THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_PLAN_QUERY';
    END IF;

    SELECT r.*
    INTO v_req
    FROM llm.requests r
    WHERE r.request_id = p_request_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_FOUND';
    END IF;

    IF v_req.worker_id IS DISTINCT FROM p_worker_id
        OR v_req.status NOT IN ('RESERVED', 'IN_PROGRESS')
        OR v_req.provider_id IS NULL
        OR v_req.model_id IS NULL
    THEN
        RAISE EXCEPTION 'EXECUTION_PLAN_NOT_AUTHORIZED';
    END IF;

    SELECT p.*
    INTO v_prov
    FROM llm.providers p
    WHERE p.provider_id = v_req.provider_id;

    SELECT m.*
    INTO v_model
    FROM llm.models m
    WHERE m.provider_id = v_req.provider_id
      AND m.model_id = v_req.model_id;

    SELECT COALESCE(
        jsonb_agg(
            jsonb_build_object(
                'reservation_id', res.reservation_id,
                'window_id', res.window_id,
                'dimension', w.dimension,
                'quota_scope', w.quota_scope,
                'reserved_amount', res.reserved_amount,
                'status', res.status
            )
            ORDER BY res.window_id ASC
        ),
        '[]'::jsonb
    )
    INTO v_reservations
    FROM llm.reservations res
    JOIN llm.quota_windows w
        ON w.window_id = res.window_id
    WHERE res.request_id = p_request_id
      AND res.status IN ('RESERVED', 'RECONCILING');

    RETURN jsonb_build_object(
        'request_id', v_req.request_id,
        'project_id', v_req.project_id,
        'task_id', v_req.task_id,
        'execution_id', v_req.execution_id,
        'lease_epoch', v_req.lease_epoch,
        'status', v_req.status,
        'provider_id', v_prov.provider_id,
        'provider_type', v_prov.provider_type,
        'base_url', v_prov.base_url,
        'credential_ref', v_prov.credential_ref,
        'privacy_policy', v_prov.privacy_policy,
        'free_policy', v_prov.free_policy,
        'provider_policy_version', v_prov.policy_version,
        'model_id', v_model.model_id,
        'model_name', v_model.model_name,
        'model_version', v_model.model_version,
        'context_limit', v_model.context_limit,
        'output_limit', v_model.output_limit,
        'configuration', v_model.configuration,
        'estimated_input_tokens', v_req.estimated_input_tokens,
        'input_budget', (v_req.request_payload->>'input_budget')::INTEGER,
        'max_output_tokens', v_req.max_output_tokens,
        'input_hash', v_req.input_hash,
        'task_class', v_req.request_payload->>'task_class',
        'prompt_version', v_req.prompt_version,
        'output_schema_id', v_req.request_payload->>'output_schema_id',
        'policy_version', v_req.policy_version,
        'fallback_used', v_req.fallback_used,
        'reservations', v_reservations
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.renew_inference_heartbeat(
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
    v_provider_type VARCHAR(20);
    v_expiry TIMESTAMPTZ;
BEGIN
    SELECT r.*
    INTO v_request
    FROM llm.requests r
    WHERE r.request_id = p_request_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_FOUND';
    END IF;

    SELECT l.*
    INTO v_lease
    FROM execution.leases l
    WHERE l.execution_id = v_request.execution_id
      AND l.lease_epoch = v_request.lease_epoch
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_LEASE_NOT_FOUND';
    END IF;

    SELECT r.*
    INTO v_request
    FROM llm.requests r
    WHERE r.request_id = p_request_id
    FOR UPDATE;

    IF v_request.status <> 'IN_PROGRESS'
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
        OR v_request.provider_id IS NULL
    THEN
        RAISE EXCEPTION 'INFERENCE_HEARTBEAT_NOT_AUTHORIZED';
    END IF;

    SELECT p.provider_type
    INTO v_provider_type
    FROM llm.providers p
    WHERE p.provider_id = v_request.provider_id;

    IF NOT FOUND OR v_provider_type NOT IN ('LOCAL', 'ONLINE') THEN
        RAISE EXCEPTION 'INFERENCE_SLOT_NOT_FOUND';
    END IF;

    PERFORM 1
    FROM tasks.tasks t
    WHERE t.project_id = v_lease.project_id
      AND t.task_id = v_lease.task_id
      AND t.status = 'IN_PROGRESS'
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TASK_NOT_IN_PROGRESS';
    END IF;

    PERFORM 1
    FROM execution.slots s
    WHERE s.execution_id = v_lease.execution_id
      AND s.lease_epoch = v_lease.lease_epoch
      AND s.kind = v_provider_type
      AND s.enabled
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
        'slot_kind', v_provider_type,
        'expires_at', v_expiry
    );
END;
$$;

REVOKE ALL ON FUNCTION llm.get_gateway_status() FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.get_inference_request_status(UUID, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.list_eligible_requests(INTEGER) FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.get_reserved_execution_plan(UUID, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.renew_inference_heartbeat(UUID, TEXT) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.get_gateway_status() TO agency_llm_gateway;
GRANT EXECUTE ON FUNCTION llm.get_inference_request_status(UUID, TEXT, TEXT) TO agency_llm_gateway;
GRANT EXECUTE ON FUNCTION llm.list_eligible_requests(INTEGER) TO agency_llm_gateway;
GRANT EXECUTE ON FUNCTION llm.get_reserved_execution_plan(UUID, TEXT) TO agency_llm_gateway;
GRANT EXECUTE ON FUNCTION llm.renew_inference_heartbeat(UUID, TEXT) TO agency_llm_gateway;