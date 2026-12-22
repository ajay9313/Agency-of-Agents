-- Migration 045: Online quota consumption, pre-send release, 429 handling, and reconciliation

CREATE OR REPLACE FUNCTION llm.begin_online_inference(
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
    v_now TIMESTAMPTZ := clock_timestamp();
    v_request llm.requests%ROWTYPE;
    v_lease execution.leases%ROWTYPE;
    v_auth JSONB;
    v_res_count INTEGER;
    v_expiry TIMESTAMPTZ;
BEGIN
    SELECT r.*
    INTO v_request
    FROM llm.requests r
    WHERE r.request_id = p_request_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_FOUND';
    END IF;

    v_auth := llm.authorize_request_context(
        v_request.request_payload,
        v_request.request_payload->>'role_id',
        v_request.agent_execution_id
    );

    SELECT l.*
    INTO v_lease
    FROM execution.leases l
    WHERE l.execution_id = v_request.execution_id
      AND l.lease_epoch = v_request.lease_epoch
    FOR UPDATE;

    IF NOT FOUND OR v_lease.state <> 'ACTIVE' OR v_lease.released_at IS NOT NULL THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_LEASE';
    END IF;

    SELECT r.*
    INTO v_request
    FROM llm.requests r
    WHERE r.request_id = p_request_id
    FOR UPDATE;

    IF v_request.status <> 'RESERVED'
        OR v_request.started_at IS NOT NULL
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
        OR v_request.input_hash IS DISTINCT FROM p_input_hash
        OR v_request.policy_version IS DISTINCT FROM (v_auth->>'policy_version')::INTEGER
    THEN
        RAISE EXCEPTION 'INFERENCE_START_NOT_AUTHORIZED';
    END IF;

    PERFORM 1
    FROM llm.gateway_control gc
    WHERE gc.singleton = TRUE
      AND gc.enabled
      AND gc.online_enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'ONLINE_INFERENCE_DISABLED';
    END IF;

    PERFORM 1
    FROM llm.models m
    JOIN llm.providers p
        ON p.provider_id = m.provider_id
    WHERE m.model_id = v_request.model_id
      AND p.provider_id = v_request.provider_id
      AND p.provider_type = 'ONLINE'
      AND p.is_enabled
      AND p.privacy_verified
      AND p.free_eligibility_verified
      AND COALESCE(p.base_url, '') LIKE 'https://%'
      AND COALESCE(p.privacy_policy->'external_processing_allowed', 'false'::jsonb) = 'true'::jsonb
      AND COALESCE(p.free_policy->'no_automatic_paid_usage', 'false'::jsonb) = 'true'::jsonb
      AND m.status = 'ACTIVE'
      AND m.stable_version
      AND COALESCE(m.configuration->'local_only', 'false'::jsonb) <> 'true'::jsonb
    FOR SHARE OF m, p;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'MODEL_NOT_AUTHORIZED';
    END IF;

    SELECT COUNT(*)
    INTO v_res_count
    FROM llm.reservations res
    WHERE res.request_id = p_request_id
      AND res.provider_id = v_request.provider_id
      AND res.status = 'RESERVED';

    IF v_res_count = 0 OR EXISTS (
        SELECT 1
        FROM llm.reservations res
        WHERE res.request_id = p_request_id
          AND res.status <> 'RESERVED'
    ) THEN
        RAISE EXCEPTION 'INVALID_QUOTA_RESERVATION_STATE';
    END IF;

    PERFORM 1
    FROM execution.slots s
    WHERE s.execution_id = v_request.execution_id
      AND s.lease_epoch = v_request.lease_epoch
      AND s.kind = 'ONLINE'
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
    SET status = 'IN_PROGRESS',
        started_at = v_now,
        last_heartbeat_at = v_now
    WHERE request_id = p_request_id;

    RETURN jsonb_build_object(
        'status', 'INFERENCE_STARTED',
        'request_id', p_request_id,
        'provider_id', v_request.provider_id,
        'expires_at', v_expiry
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.release_online_reservation_pre_send(
    p_request_id UUID,
    p_worker_id TEXT,
    p_input_hash TEXT,
    p_reason TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_now TIMESTAMPTZ := clock_timestamp();
    v_request llm.requests%ROWTYPE;
    v_lease execution.leases%ROWTYPE;
    v_res RECORD;
    v_window llm.quota_windows%ROWTYPE;
    v_released_count INTEGER := 0;
    v_slot TEXT;
BEGIN
    IF p_reason IS NULL OR p_reason NOT IN (
        'PRE_SEND_CANCELLED',
        'PRE_SEND_LEASE_EXPIRED',
        'PRE_SEND_POLICY_CHANGED',
        'PRE_SEND_MODEL_CHANGED',
        'PRE_SEND_VALIDATION_FAILED',
        'PRE_SEND_SLOT_ABORT'
    ) THEN
        RAISE EXCEPTION 'INVALID_PRE_SEND_RELEASE_REASON';
    END IF;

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
        RAISE EXCEPTION 'INVALID_INFERENCE_LEASE';
    END IF;

    SELECT r.*
    INTO v_request
    FROM llm.requests r
    WHERE r.request_id = p_request_id
    FOR UPDATE;

    IF v_request.status <> 'RESERVED'
        OR v_request.started_at IS NOT NULL
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
        OR v_request.input_hash IS DISTINCT FROM p_input_hash
    THEN
        RAISE EXCEPTION 'PRE_SEND_RELEASE_NOT_ALLOWED';
    END IF;

    PERFORM 1
    FROM llm.providers p
    WHERE p.provider_id = v_request.provider_id
      AND p.provider_type = 'ONLINE';

    IF NOT FOUND THEN
        RAISE EXCEPTION 'PROVIDER_NOT_ONLINE';
    END IF;

    -- Lock affected windows in deterministic window_id ASC order
    PERFORM 1
    FROM llm.quota_windows w
    WHERE w.window_id IN (
        SELECT res.window_id
        FROM llm.reservations res
        WHERE res.request_id = p_request_id
          AND res.status = 'RESERVED'
    )
    ORDER BY w.window_id ASC
    FOR UPDATE;

    FOR v_res IN
        SELECT res.*
        FROM llm.reservations res
        WHERE res.request_id = p_request_id
          AND res.status = 'RESERVED'
        ORDER BY res.window_id ASC
        FOR UPDATE
    LOOP
        SELECT w.*
        INTO v_window
        FROM llm.quota_windows w
        WHERE w.window_id = v_res.window_id;

        IF v_window.reserved_usage < v_res.reserved_amount THEN
            RAISE EXCEPTION 'QUOTA_RESERVED_UNDERFLOW';
        END IF;

        UPDATE llm.quota_windows
        SET reserved_usage = reserved_usage - v_res.reserved_amount
        WHERE window_id = v_res.window_id;

        UPDATE llm.reservations
        SET status = 'RELEASED',
            reconciled_amount = 0,
            reconciled_at = v_now
        WHERE reservation_id = v_res.reservation_id;

        v_released_count := v_released_count + 1;
    END LOOP;

    SELECT s.slot_id
    INTO v_slot
    FROM execution.slots s
    WHERE s.execution_id = v_request.execution_id
      AND s.lease_epoch = v_request.lease_epoch
      AND s.kind = 'ONLINE'
    FOR UPDATE;

    IF FOUND THEN
        UPDATE execution.slots
        SET execution_id = NULL,
            lease_epoch = NULL,
            claimed_at = NULL
        WHERE slot_id = v_slot;
    END IF;

    UPDATE llm.requests
    SET status = 'CANCELLED',
        error_code = p_reason,
        completed_at = v_now,
        next_eligible_at = NULL
    WHERE request_id = p_request_id;

    RETURN jsonb_build_object(
        'status', 'RESERVATIONS_RELEASED',
        'request_id', p_request_id,
        'provider_id', v_request.provider_id,
        'released_reservations', v_released_count,
        'inference_slot_released', (v_slot IS NOT NULL),
        'reason', p_reason
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.complete_online_inference(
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
    v_now TIMESTAMPTZ := clock_timestamp();
    v_request llm.requests%ROWTYPE;
    v_lease execution.leases%ROWTYPE;
    v_model llm.models%ROWTYPE;
    v_auth JSONB;
    v_artifact UUID;
    v_size BIGINT;
    v_slot TEXT;
    v_res RECORD;
    v_window llm.quota_windows%ROWTYPE;
    v_actual_amount BIGINT;
    v_new_observed BIGINT;
    v_new_reserved BIGINT;
    v_over_estimate BOOLEAN := FALSE;
    v_settled_count INTEGER := 0;
    v_settlements JSONB := '[]'::jsonb;
BEGIN
    SELECT r.*
    INTO v_request
    FROM llm.requests r
    WHERE r.request_id = p_request_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_FOUND';
    END IF;

    v_auth := llm.authorize_request_context(
        v_request.request_payload,
        v_request.request_payload->>'role_id',
        v_request.agent_execution_id
    );

    SELECT l.*
    INTO v_lease
    FROM execution.leases l
    WHERE l.execution_id = v_request.execution_id
      AND l.lease_epoch = v_request.lease_epoch
    FOR UPDATE;

    IF NOT FOUND
        OR v_lease.state <> 'ACTIVE'
        OR v_lease.released_at IS NOT NULL
        OR v_lease.expires_at <= v_now
    THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_LEASE';
    END IF;

    SELECT r.*
    INTO v_request
    FROM llm.requests r
    WHERE r.request_id = p_request_id
    FOR UPDATE;

    IF v_request.status <> 'IN_PROGRESS'
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
        OR v_request.input_hash IS DISTINCT FROM p_input_hash
        OR v_request.policy_version IS DISTINCT FROM (v_auth->>'policy_version')::INTEGER
    THEN
        RAISE EXCEPTION 'INFERENCE_COMPLETION_NOT_AUTHORIZED';
    END IF;

    SELECT m.*
    INTO v_model
    FROM llm.models m
    JOIN llm.providers p
        ON p.provider_id = m.provider_id
    WHERE m.model_id = v_request.model_id
      AND p.provider_id = v_request.provider_id
      AND p.provider_type = 'ONLINE'
      AND m.model_version = p_model_version
      AND m.status = 'ACTIVE'
      AND p.is_enabled
      AND p.privacy_verified
      AND p.free_eligibility_verified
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
    THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_TOKEN_USAGE';
    END IF;

    IF p_actual_input > v_request.estimated_input_tokens
        OR p_actual_output > v_request.max_output_tokens
    THEN
        v_over_estimate := TRUE;
    END IF;

    IF jsonb_typeof(p_metadata) IS DISTINCT FROM 'object'
        OR jsonb_typeof(p_metadata->'content_hash') IS DISTINCT FROM 'string'
        OR jsonb_typeof(p_metadata->'file_size_bytes') IS DISTINCT FROM 'number'
        OR p_metadata->>'content_hash' !~ '^[a-f0-9]{64}$'
    THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_ARTIFACT';
    END IF;

    v_artifact := (p_metadata->>'artifact_id')::UUID;
    v_size := (p_metadata->>'file_size_bytes')::BIGINT;

    IF v_artifact IS DISTINCT FROM p_request_id
        OR (p_metadata->>'project_id')::UUID IS DISTINCT FROM v_request.project_id
        OR p_metadata->>'relative_path' IS DISTINCT FROM ('artifacts/' || v_artifact || '.bin')
        OR v_size NOT BETWEEN 1 AND 2097152
    THEN
        RAISE EXCEPTION 'INVALID_RESULT_ARTIFACT_SCOPE';
    END IF;

    -- Lock affected quota windows in deterministic window_id ASC order
    PERFORM 1
    FROM llm.quota_windows w
    WHERE w.window_id IN (
        SELECT res.window_id
        FROM llm.reservations res
        WHERE res.request_id = p_request_id
          AND res.status = 'RESERVED'
    )
    ORDER BY w.window_id ASC
    FOR UPDATE;

    SELECT s.slot_id
    INTO v_slot
    FROM execution.slots s
    WHERE s.execution_id = v_request.execution_id
      AND s.lease_epoch = v_request.lease_epoch
      AND s.kind = 'ONLINE'
      AND s.enabled
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'INFERENCE_SLOT_NOT_FOUND';
    END IF;

    FOR v_res IN
        SELECT
            res.reservation_id,
            res.window_id,
            res.reserved_amount,
            qr.unit,
            qr.dimension,
            qr.quota_scope
        FROM llm.reservations res
        JOIN llm.quota_windows w
            ON w.window_id = res.window_id
        JOIN llm.quota_rules qr
            ON qr.rule_id = w.rule_id
        WHERE res.request_id = p_request_id
          AND res.status = 'RESERVED'
        ORDER BY res.window_id ASC
        FOR UPDATE OF res
    LOOP
        IF v_res.unit = 'REQUESTS' THEN
            v_actual_amount := 1;
        ELSIF v_res.unit = 'INPUT_TOKENS' THEN
            v_actual_amount := p_actual_input;
        ELSIF v_res.unit = 'OUTPUT_TOKENS' THEN
            v_actual_amount := p_actual_output;
        ELSIF v_res.unit = 'TOTAL_TOKENS' THEN
            v_actual_amount := p_actual_input + p_actual_output;
        ELSE
            RAISE EXCEPTION 'UNSUPPORTED_QUOTA_UNIT';
        END IF;

        SELECT w.*
        INTO v_window
        FROM llm.quota_windows w
        WHERE w.window_id = v_res.window_id;

        IF v_window.reserved_usage < v_res.reserved_amount THEN
            RAISE EXCEPTION 'QUOTA_RESERVED_UNDERFLOW';
        END IF;

        v_new_observed := v_window.observed_usage + v_actual_amount;
        v_new_reserved := v_window.reserved_usage - v_res.reserved_amount;

        UPDATE llm.quota_windows
        SET observed_usage = v_new_observed,
            reserved_usage = v_new_reserved,
            status = CASE
                WHEN status = 'AVAILABLE'
                    AND quota_limit IS NOT NULL
                    AND (v_new_observed + v_new_reserved) >= quota_limit
                THEN 'EXHAUSTED'
                ELSE status
            END
        WHERE window_id = v_res.window_id;

        UPDATE llm.reservations
        SET status = 'CONSUMED',
            reconciled_amount = v_actual_amount,
            reconciled_at = v_now
        WHERE reservation_id = v_res.reservation_id;

        v_settled_count := v_settled_count + 1;
        v_settlements := v_settlements || jsonb_build_array(
            jsonb_build_object(
                'reservation_id', v_res.reservation_id,
                'window_id', v_res.window_id,
                'dimension', v_res.dimension,
                'unit', v_res.unit,
                'reserved_amount', v_res.reserved_amount,
                'consumed_amount', v_actual_amount,
                'released_unused', GREATEST(0, v_res.reserved_amount - v_actual_amount)
            )
        );
    END LOOP;

    IF v_settled_count = 0 THEN
        RAISE EXCEPTION 'MISSING_QUOTA_RESERVATIONS';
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
        v_now,
        'STRUCTURED_OUTPUT_VALIDATION_ONLY'
    );

    UPDATE llm.requests
    SET status = 'COMPLETED',
        result_artifact_id = v_artifact,
        actual_input_tokens = p_actual_input,
        actual_output_tokens = p_actual_output,
        duration_ms = p_duration_ms,
        completed_at = v_now,
        error_code = NULL
    WHERE request_id = p_request_id;

    INSERT INTO observability.inference_metrics (
        request_id,
        input_tokens,
        output_tokens,
        is_estimated,
        duration_ms,
        cache_hit,
        resource_metrics
    )
    VALUES (
        p_request_id,
        p_actual_input,
        p_actual_output,
        FALSE,
        p_duration_ms,
        FALSE,
        jsonb_build_object(
            'usage_over_estimate', v_over_estimate,
            'reserved_input', v_request.estimated_input_tokens,
            'reserved_output', v_request.max_output_tokens
        )
    );

    UPDATE execution.slots
    SET execution_id = NULL,
        lease_epoch = NULL,
        claimed_at = NULL
    WHERE slot_id = v_slot;

    RETURN jsonb_build_object(
        'status', 'INFERENCE_COMPLETED',
        'request_id', p_request_id,
        'provider_id', v_request.provider_id,
        'artifact_id', v_artifact,
        'input_tokens', p_actual_input,
        'output_tokens', p_actual_output,
        'over_estimate', v_over_estimate,
        'inference_slot_released', TRUE,
        'settled_reservations', v_settlements
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.mark_online_inference_reconciling(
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
    v_held_count INTEGER := 0;
BEGIN
    IF p_error_code IS NULL OR p_error_code NOT IN (
        'INFERENCE_TIMEOUT',
        'INFERENCE_TRANSPORT_ERROR',
        'INFERENCE_RESULT_INVALID',
        'INFERENCE_MODEL_CHANGED',
        'INFERENCE_HEARTBEAT_FAILED',
        'INFERENCE_COMPLETION_UNCERTAIN',
        'PROVIDER_RATE_LIMITED_429',
        'PROVIDER_SERVER_ERROR'
    ) THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_ERROR_CODE';
    END IF;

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

    IF NOT FOUND OR v_lease.released_at IS NOT NULL THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_LEASE';
    END IF;

    SELECT r.*
    INTO v_request
    FROM llm.requests r
    WHERE r.request_id = p_request_id
    FOR UPDATE;

    IF p_worker_id IS NULL
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
        OR v_request.status NOT IN ('RESERVED', 'IN_PROGRESS', 'RECONCILING')
    THEN
        RAISE EXCEPTION 'INFERENCE_RECOVERY_NOT_AUTHORIZED';
    END IF;

    UPDATE llm.reservations
    SET status = 'RECONCILING'
    WHERE request_id = p_request_id
      AND status = 'RESERVED';

    SELECT COUNT(*)
    INTO v_held_count
    FROM llm.reservations res
    WHERE res.request_id = p_request_id
      AND res.status = 'RECONCILING';

    IF v_request.status = 'RECONCILING' THEN
        RETURN jsonb_build_object(
            'status', 'ALREADY_RECONCILING',
            'request_id', p_request_id,
            'held_reservations', v_held_count,
            'resources_released', FALSE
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
        'Online inference requires quota reconciliation.',
        FALSE,
        jsonb_build_object(
            'request_id', p_request_id,
            'provider_id', v_request.provider_id,
            'lease_epoch', v_request.lease_epoch,
            'held_reservations', v_held_count
        )
    );

    RETURN jsonb_build_object(
        'status', 'INFERENCE_RECONCILING',
        'request_id', p_request_id,
        'held_reservations', v_held_count,
        'resources_released', FALSE
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.record_provider_rate_limit_429(
    p_request_id UUID,
    p_worker_id TEXT,
    p_window_id UUID,
    p_retry_after_seconds INTEGER DEFAULT NULL,
    p_provider_reset_at TIMESTAMPTZ DEFAULT NULL,
    p_quota_confirmed_unconsumed BOOLEAN DEFAULT FALSE
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_now TIMESTAMPTZ := clock_timestamp();
    v_request llm.requests%ROWTYPE;
    v_lease execution.leases%ROWTYPE;
    v_window llm.quota_windows%ROWTYPE;
    v_next TIMESTAMPTZ;
    v_res RECORD;
    v_count INTEGER := 0;
    v_slot TEXT;
BEGIN
    IF p_retry_after_seconds IS NOT NULL
        AND (p_retry_after_seconds < 0 OR p_retry_after_seconds > 604800)
    THEN
        RAISE EXCEPTION 'INVALID_RETRY_AFTER_SECONDS';
    END IF;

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

    IF NOT FOUND OR v_lease.released_at IS NOT NULL THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_LEASE';
    END IF;

    SELECT r.*
    INTO v_request
    FROM llm.requests r
    WHERE r.request_id = p_request_id
    FOR UPDATE;

    IF p_worker_id IS NULL
        OR v_request.worker_id IS DISTINCT FROM p_worker_id
        OR v_request.status NOT IN ('RESERVED', 'IN_PROGRESS', 'RECONCILING')
    THEN
        RAISE EXCEPTION 'RATE_LIMIT_RECORD_NOT_AUTHORIZED';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM llm.reservations res
        WHERE res.request_id = p_request_id
          AND res.window_id = p_window_id
          AND res.status IN ('RESERVED', 'RECONCILING')
    ) THEN
        RAISE EXCEPTION 'RATE_LIMIT_WINDOW_NOT_RESERVED_BY_REQUEST';
    END IF;

    -- Lock all affected quota windows in window_id ASC order
    PERFORM 1
    FROM llm.quota_windows w
    WHERE w.window_id IN (
        SELECT res.window_id
        FROM llm.reservations res
        WHERE res.request_id = p_request_id
          AND res.status IN ('RESERVED', 'RECONCILING')
    )
    ORDER BY w.window_id ASC
    FOR UPDATE;

    SELECT w.*
    INTO v_window
    FROM llm.quota_windows w
    WHERE w.window_id = p_window_id;

    v_next := GREATEST(
        COALESCE(p_provider_reset_at, v_now),
        v_now + make_interval(secs => COALESCE(p_retry_after_seconds, 0))
    );
    IF v_next <= v_now THEN
        v_next := v_window.window_end;
    END IF;

    UPDATE llm.quota_windows
    SET status = 'EXHAUSTED',
        refreshed_at = v_now
    WHERE window_id = p_window_id;

    IF COALESCE(p_quota_confirmed_unconsumed, FALSE) THEN
        FOR v_res IN
            SELECT res.*
            FROM llm.reservations res
            WHERE res.request_id = p_request_id
              AND res.status IN ('RESERVED', 'RECONCILING')
            ORDER BY res.window_id ASC
            FOR UPDATE
        LOOP
            SELECT w.*
            INTO v_window
            FROM llm.quota_windows w
            WHERE w.window_id = v_res.window_id;

            IF v_window.reserved_usage < v_res.reserved_amount THEN
                RAISE EXCEPTION 'QUOTA_RESERVED_UNDERFLOW';
            END IF;

            UPDATE llm.quota_windows
            SET reserved_usage = reserved_usage - v_res.reserved_amount
            WHERE window_id = v_res.window_id;

            UPDATE llm.reservations
            SET status = 'RELEASED',
                reconciled_amount = 0,
                reconciled_at = v_now
            WHERE reservation_id = v_res.reservation_id;

            v_count := v_count + 1;
        END LOOP;

        SELECT s.slot_id
        INTO v_slot
        FROM execution.slots s
        WHERE s.execution_id = v_request.execution_id
          AND s.lease_epoch = v_request.lease_epoch
          AND s.kind = 'ONLINE'
        FOR UPDATE;

        IF FOUND THEN
            UPDATE execution.slots
            SET execution_id = NULL,
                lease_epoch = NULL,
                claimed_at = NULL
            WHERE slot_id = v_slot;
        END IF;

        UPDATE llm.requests
        SET status = 'FAILED',
            error_code = 'PROVIDER_RATE_LIMITED_429',
            next_eligible_at = v_next,
            completed_at = v_now
        WHERE request_id = p_request_id;
    ELSE
        UPDATE llm.reservations
        SET status = 'RECONCILING'
        WHERE request_id = p_request_id
          AND status = 'RESERVED';

        SELECT COUNT(*)
        INTO v_count
        FROM llm.reservations res
        WHERE res.request_id = p_request_id
          AND res.status = 'RECONCILING';

        UPDATE llm.requests
        SET status = 'RECONCILING',
            error_code = 'PROVIDER_RATE_LIMITED_429',
            next_eligible_at = v_next
        WHERE request_id = p_request_id;

        UPDATE execution.leases
        SET state = 'RECONCILING'
        WHERE execution_id = v_lease.execution_id
          AND lease_epoch = v_lease.lease_epoch;
    END IF;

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
        'PROVIDER_RATE_LIMITED_429',
        'LLM',
        'Provider returned HTTP 429 rate limit.',
        COALESCE(p_quota_confirmed_unconsumed, FALSE),
        jsonb_build_object(
            'request_id', p_request_id,
            'provider_id', v_request.provider_id,
            'window_id', p_window_id,
            'next_eligible_at', v_next,
            'confirmed_unconsumed', COALESCE(p_quota_confirmed_unconsumed, FALSE)
        )
    );

    RETURN jsonb_build_object(
        'status', CASE
            WHEN COALESCE(p_quota_confirmed_unconsumed, FALSE) THEN 'RATE_LIMITED_RELEASED'
            ELSE 'RATE_LIMITED_RECONCILING'
        END,
        'request_id', p_request_id,
        'window_id', p_window_id,
        'window_status', 'EXHAUSTED',
        'next_eligible_at', v_next,
        'reservation_count', v_count,
        'resources_released', COALESCE(p_quota_confirmed_unconsumed, FALSE)
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.reconcile_uncertain_inference_admin(
    p_request_id UUID,
    p_resolution VARCHAR(30),
    p_evidence_ref TEXT,
    p_actual_input BIGINT DEFAULT NULL,
    p_actual_output BIGINT DEFAULT NULL,
    p_release_slot BOOLEAN DEFAULT TRUE
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_now TIMESTAMPTZ := clock_timestamp();
    v_request llm.requests%ROWTYPE;
    v_lease execution.leases%ROWTYPE;
    v_res RECORD;
    v_window llm.quota_windows%ROWTYPE;
    v_actual_amount BIGINT;
    v_new_observed BIGINT;
    v_new_reserved BIGINT;
    v_count INTEGER := 0;
    v_slot TEXT;
    v_cache_released INTEGER := 0;
BEGIN
    IF p_resolution IS NULL OR p_resolution NOT IN (
        'CONFIRMED_NOT_SENT',
        'CONFIRMED_CONSUMED',
        'WINDOW_EXPIRED_ASSUME_CONSUMED'
    ) THEN
        RAISE EXCEPTION 'INVALID_RECONCILIATION_RESOLUTION';
    END IF;

    IF p_evidence_ref IS NULL
        OR char_length(btrim(p_evidence_ref)) < 3
        OR char_length(btrim(p_evidence_ref)) > 255
    THEN
        RAISE EXCEPTION 'INVALID_RECONCILIATION_EVIDENCE';
    END IF;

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
        RAISE EXCEPTION 'INVALID_INFERENCE_LEASE';
    END IF;

    SELECT r.*
    INTO v_request
    FROM llm.requests r
    WHERE r.request_id = p_request_id
    FOR UPDATE;

    IF p_resolution = 'CONFIRMED_NOT_SENT' THEN
        IF p_actual_input IS NOT NULL OR p_actual_output IS NOT NULL THEN
            RAISE EXCEPTION 'UNEXPECTED_USAGE_FOR_NOT_SENT';
        END IF;
        IF v_request.status NOT IN ('PENDING', 'DEFERRED', 'RESERVED', 'RECONCILING') THEN
            RAISE EXCEPTION 'REQUEST_NOT_RECONCILABLE';
        END IF;
    ELSIF p_resolution = 'CONFIRMED_CONSUMED' THEN
        IF p_actual_input IS NULL OR p_actual_output IS NULL
            OR p_actual_input < 0 OR p_actual_output < 0
        THEN
            RAISE EXCEPTION 'ACTUAL_USAGE_REQUIRED';
        END IF;
        IF v_request.status NOT IN ('RESERVED', 'IN_PROGRESS', 'RECONCILING') THEN
            RAISE EXCEPTION 'REQUEST_NOT_RECONCILABLE';
        END IF;
    ELSE
        IF p_actual_input IS NOT NULL OR p_actual_output IS NOT NULL THEN
            RAISE EXCEPTION 'UNEXPECTED_USAGE_FOR_WINDOW_EXPIRY';
        END IF;
        IF v_request.status NOT IN ('RECONCILING') THEN
            RAISE EXCEPTION 'REQUEST_NOT_RECONCILABLE';
        END IF;
    END IF;

    -- Lock affected windows in deterministic window_id ASC order
    PERFORM 1
    FROM llm.quota_windows w
    WHERE w.window_id IN (
        SELECT res.window_id
        FROM llm.reservations res
        WHERE res.request_id = p_request_id
          AND res.status IN ('RESERVED', 'RECONCILING')
    )
    ORDER BY w.window_id ASC
    FOR UPDATE;

    IF p_resolution = 'WINDOW_EXPIRED_ASSUME_CONSUMED' AND EXISTS (
        SELECT 1
        FROM llm.reservations res
        JOIN llm.quota_windows w
            ON w.window_id = res.window_id
        WHERE res.request_id = p_request_id
          AND res.status IN ('RESERVED', 'RECONCILING')
          AND w.window_end > v_now
    ) THEN
        RAISE EXCEPTION 'QUOTA_WINDOW_NOT_YET_EXPIRED';
    END IF;

    FOR v_res IN
        SELECT
            res.reservation_id,
            res.window_id,
            res.reserved_amount,
            qr.unit
        FROM llm.reservations res
        JOIN llm.quota_windows w
            ON w.window_id = res.window_id
        LEFT JOIN llm.quota_rules qr
            ON qr.rule_id = w.rule_id
        WHERE res.request_id = p_request_id
          AND res.status IN ('RESERVED', 'RECONCILING')
        ORDER BY res.window_id ASC
        FOR UPDATE OF res
    LOOP
        SELECT w.*
        INTO v_window
        FROM llm.quota_windows w
        WHERE w.window_id = v_res.window_id;

        IF v_window.reserved_usage < v_res.reserved_amount THEN
            RAISE EXCEPTION 'QUOTA_RESERVED_UNDERFLOW';
        END IF;

        IF p_resolution = 'CONFIRMED_NOT_SENT' THEN
            UPDATE llm.quota_windows
            SET reserved_usage = reserved_usage - v_res.reserved_amount
            WHERE window_id = v_res.window_id;

            UPDATE llm.reservations
            SET status = 'RELEASED',
                reconciled_amount = 0,
                reconciled_at = v_now
            WHERE reservation_id = v_res.reservation_id;
        ELSIF p_resolution = 'CONFIRMED_CONSUMED' THEN
            IF v_res.unit = 'REQUESTS' THEN
                v_actual_amount := 1;
            ELSIF v_res.unit = 'INPUT_TOKENS' THEN
                v_actual_amount := p_actual_input;
            ELSIF v_res.unit = 'OUTPUT_TOKENS' THEN
                v_actual_amount := p_actual_output;
            ELSIF v_res.unit = 'TOTAL_TOKENS' THEN
                v_actual_amount := p_actual_input + p_actual_output;
            ELSE
                RAISE EXCEPTION 'UNSUPPORTED_QUOTA_UNIT';
            END IF;

            v_new_observed := v_window.observed_usage + v_actual_amount;
            v_new_reserved := v_window.reserved_usage - v_res.reserved_amount;

            UPDATE llm.quota_windows
            SET observed_usage = v_new_observed,
                reserved_usage = v_new_reserved,
                status = CASE
                    WHEN status = 'AVAILABLE'
                        AND quota_limit IS NOT NULL
                        AND (v_new_observed + v_new_reserved) >= quota_limit
                    THEN 'EXHAUSTED'
                    ELSE status
                END
            WHERE window_id = v_res.window_id;

            UPDATE llm.reservations
            SET status = 'CONSUMED',
                reconciled_amount = v_actual_amount,
                reconciled_at = v_now
            WHERE reservation_id = v_res.reservation_id;
        ELSE
            v_new_observed := v_window.observed_usage + v_res.reserved_amount;
            v_new_reserved := v_window.reserved_usage - v_res.reserved_amount;

            UPDATE llm.quota_windows
            SET observed_usage = v_new_observed,
                reserved_usage = v_new_reserved,
                status = CASE
                    WHEN status = 'AVAILABLE'
                        AND quota_limit IS NOT NULL
                        AND (v_new_observed + v_new_reserved) >= quota_limit
                    THEN 'EXHAUSTED'
                    ELSE status
                END
            WHERE window_id = v_res.window_id;

            UPDATE llm.reservations
            SET status = 'CONSUMED',
                reconciled_amount = v_res.reserved_amount,
                reconciled_at = v_now
            WHERE reservation_id = v_res.reservation_id;
        END IF;

        v_count := v_count + 1;
    END LOOP;

    IF v_request.cache_key IS NOT NULL THEN
        UPDATE llm.cache_claims
        SET released_at = v_now
        WHERE execution_id = v_request.execution_id
          AND lease_epoch = v_request.lease_epoch
          AND cache_key = v_request.cache_key
          AND released_at IS NULL;
        GET DIAGNOSTICS v_cache_released = ROW_COUNT;
    END IF;

    IF COALESCE(p_release_slot, TRUE) THEN
        SELECT s.slot_id
        INTO v_slot
        FROM execution.slots s
        WHERE s.execution_id = v_request.execution_id
          AND s.lease_epoch = v_request.lease_epoch
          AND s.kind IN ('LOCAL', 'ONLINE')
        FOR UPDATE;

        IF FOUND THEN
            UPDATE execution.slots
            SET execution_id = NULL,
                lease_epoch = NULL,
                claimed_at = NULL
            WHERE slot_id = v_slot;
        END IF;
    END IF;

    UPDATE llm.requests
    SET status = CASE
            WHEN p_resolution = 'CONFIRMED_NOT_SENT' THEN 'CANCELLED'
            ELSE 'FAILED'
        END,
        actual_input_tokens = CASE
            WHEN p_resolution = 'CONFIRMED_CONSUMED' THEN p_actual_input
            ELSE actual_input_tokens
        END,
        actual_output_tokens = CASE
            WHEN p_resolution = 'CONFIRMED_CONSUMED' THEN p_actual_output
            ELSE actual_output_tokens
        END,
        error_code = 'RECONCILED_' || p_resolution,
        completed_at = v_now,
        next_eligible_at = NULL
    WHERE request_id = p_request_id;

    UPDATE observability.errors
    SET resolved_at = v_now,
        corrective_action = p_resolution || ': ' || btrim(p_evidence_ref)
    WHERE execution_id = v_request.execution_id
      AND error_category = 'LLM'
      AND resolved_at IS NULL
      AND evidence->>'request_id' = p_request_id::TEXT;

    RETURN jsonb_build_object(
        'status', 'INFERENCE_RECONCILED',
        'request_id', p_request_id,
        'resolution', p_resolution,
        'reconciled_reservations', v_count,
        'cache_claims_released', v_cache_released,
        'inference_slot_released', (v_slot IS NOT NULL)
    );
END;
$$;

-- Close the gap where DEFERRED LLM requests were not checked during lease release
CREATE OR REPLACE FUNCTION execution.release_verified_attempt(
    p_execution UUID,
    p_epoch BIGINT
)
RETURNS VOID
LANGUAGE plpgsql
AS $function$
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
          AND status IN ('PLANNED', 'IN_PROGRESS', 'UNCERTAIN', 'RECONCILING')
    ) THEN
        RAISE EXCEPTION 'UNRESOLVED_EXECUTION_OPERATIONS';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM llm.requests
        WHERE execution_id = p_execution
          AND status IN ('PENDING', 'DEFERRED', 'RESERVED', 'IN_PROGRESS', 'RECONCILING')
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
$function$;

REVOKE ALL ON FUNCTION llm.begin_online_inference(UUID, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.release_online_reservation_pre_send(UUID, TEXT, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.complete_online_inference(UUID, TEXT, TEXT, TEXT, JSONB, BIGINT, BIGINT, BIGINT) FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.mark_online_inference_reconciling(UUID, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.record_provider_rate_limit_429(UUID, TEXT, UUID, INTEGER, TIMESTAMPTZ, BOOLEAN) FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.reconcile_uncertain_inference_admin(UUID, VARCHAR, TEXT, BIGINT, BIGINT, BOOLEAN) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.begin_online_inference(UUID, TEXT, TEXT) TO agency_llm_gateway;
GRANT EXECUTE ON FUNCTION llm.release_online_reservation_pre_send(UUID, TEXT, TEXT, TEXT) TO agency_llm_gateway;
GRANT EXECUTE ON FUNCTION llm.complete_online_inference(UUID, TEXT, TEXT, TEXT, JSONB, BIGINT, BIGINT, BIGINT) TO agency_llm_gateway;
GRANT EXECUTE ON FUNCTION llm.mark_online_inference_reconciling(UUID, TEXT, TEXT) TO agency_llm_gateway;
GRANT EXECUTE ON FUNCTION llm.record_provider_rate_limit_429(UUID, TEXT, UUID, INTEGER, TIMESTAMPTZ, BOOLEAN) TO agency_llm_gateway;