-- Migration 044: Atomic online quota admission and reservation

CREATE OR REPLACE FUNCTION llm.reserve_online_inference(
    p_request_id UUID,
    p_worker_id TEXT,
    p_provider_id VARCHAR(50),
    p_model_id UUID,
    p_estimated_input INTEGER,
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
    v_auth JSONB;
    v_control llm.gateway_control%ROWTYPE;
    v_task RECORD;
    v_provider llm.providers%ROWTYPE;
    v_model llm.models%ROWTYPE;
    v_task_class TEXT;
    v_input_budget INTEGER;
    v_rule RECORD;
    v_window_count INTEGER;
    v_window_id UUID;
    v_rule_ids UUID[] := ARRAY[]::UUID[];
    v_window_ids UUID[] := ARRAY[]::UUID[];
    v_locked RECORD;
    v_amount BIGINT;
    v_projected BIGINT;
    v_ratio NUMERIC;
    v_pct NUMERIC;
    v_band TEXT;
    v_max_ratio NUMERIC := 0;
    v_max_pct NUMERIC := 0;
    v_worst_band TEXT := 'NORMAL';
    v_slot TEXT;
    v_reservation_id UUID;
    v_reservations JSONB := '[]'::jsonb;
BEGIN
    IF p_request_id IS NULL
        OR p_worker_id IS NULL
        OR p_worker_id !~ '^[A-Za-z0-9_-]{1,100}$'
        OR p_provider_id IS NULL
        OR btrim(p_provider_id) = ''
        OR p_model_id IS NULL
        OR p_input_hash IS NULL
        OR p_input_hash !~ '^[a-f0-9]{64}$'
        OR p_estimated_input IS NULL
        OR p_estimated_input < 1
    THEN
        RAISE EXCEPTION 'INVALID_ONLINE_INFERENCE_RESERVATION';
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

    IF EXISTS (
        SELECT 1
        FROM llm.reservations
        WHERE request_id = p_request_id
          AND status IN ('RESERVED', 'RECONCILING')
    ) THEN
        RAISE EXCEPTION 'ACTIVE_QUOTA_RESERVATIONS_EXIST';
    END IF;

    IF v_request.next_eligible_at IS NOT NULL
        AND v_request.next_eligible_at > v_now
    THEN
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

    v_task_class := v_request.request_payload->>'task_class';
    v_input_budget := (v_request.request_payload->>'input_budget')::INTEGER;

    IF p_estimated_input > v_input_budget THEN
        RAISE EXCEPTION 'INPUT_TOKEN_BUDGET_EXCEEDED';
    END IF;

    SELECT *
    INTO v_control
    FROM llm.gateway_control
    WHERE singleton = TRUE
    FOR SHARE;

    IF NOT FOUND OR NOT v_control.enabled OR NOT v_control.online_enabled THEN
        RETURN jsonb_build_object(
            'status', 'ONLINE_RESERVATION_REJECTED',
            'reason', 'ONLINE_INFERENCE_DISABLED',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    SELECT priority, operational_class
    INTO v_task
    FROM tasks.tasks
    WHERE task_id = v_request.task_id
      AND project_id = v_request.project_id
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TASK_NOT_FOUND';
    END IF;

    SELECT *
    INTO v_provider
    FROM llm.providers
    WHERE provider_id = p_provider_id
    FOR SHARE;

    IF NOT FOUND THEN
        RETURN jsonb_build_object(
            'status', 'ONLINE_RESERVATION_REJECTED',
            'reason', 'UNKNOWN_PROVIDER',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    IF v_provider.provider_type <> 'ONLINE' THEN
        RETURN jsonb_build_object(
            'status', 'ONLINE_RESERVATION_REJECTED',
            'reason', 'PROVIDER_NOT_ONLINE',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    IF NOT v_provider.is_enabled THEN
        RETURN jsonb_build_object(
            'status', 'ONLINE_RESERVATION_REJECTED',
            'reason', 'PROVIDER_DISABLED',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    IF NOT v_provider.privacy_verified OR NOT v_provider.free_eligibility_verified THEN
        RETURN jsonb_build_object(
            'status', 'ONLINE_RESERVATION_REJECTED',
            'reason', 'PROVIDER_NOT_VERIFIED',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    IF COALESCE(v_provider.base_url, '') NOT LIKE 'https://%' THEN
        RETURN jsonb_build_object(
            'status', 'ONLINE_RESERVATION_REJECTED',
            'reason', 'INVALID_ONLINE_PROVIDER_URL',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    IF COALESCE(v_provider.privacy_policy->'external_processing_allowed', 'false'::jsonb) <> 'true'::jsonb THEN
        RETURN jsonb_build_object(
            'status', 'ONLINE_RESERVATION_REJECTED',
            'reason', 'EXTERNAL_PROCESSING_NOT_AUTHORIZED',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    IF COALESCE(v_provider.free_policy->'no_automatic_paid_usage', 'false'::jsonb) <> 'true'::jsonb THEN
        RETURN jsonb_build_object(
            'status', 'ONLINE_RESERVATION_REJECTED',
            'reason', 'FREE_ONLY_ENFORCEMENT_NOT_VERIFIED',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    SELECT *
    INTO v_model
    FROM llm.models
    WHERE provider_id = p_provider_id
      AND model_id = p_model_id
    FOR SHARE;

    IF NOT FOUND THEN
        RETURN jsonb_build_object(
            'status', 'ONLINE_RESERVATION_REJECTED',
            'reason', 'UNKNOWN_MODEL',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    IF v_model.status <> 'ACTIVE'
        OR NOT v_model.stable_version
        OR COALESCE(v_model.configuration->'local_only', 'false'::jsonb) = 'true'::jsonb
        OR COALESCE(v_model.capabilities->'completion', 'false'::jsonb) <> 'true'::jsonb
        OR NOT ((v_model.capabilities->'task_classes') ? v_task_class)
        OR v_model.context_limit < v_input_budget + v_request.max_output_tokens
        OR v_model.output_limit < v_request.max_output_tokens
    THEN
        RETURN jsonb_build_object(
            'status', 'ONLINE_RESERVATION_REJECTED',
            'reason', 'MODEL_NOT_ELIGIBLE',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    -- Collect and share-lock all applicable required quota rules deterministically
    FOR v_rule IN
        SELECT *
        FROM llm.quota_rules r
        WHERE r.provider_id = v_provider.provider_id
          AND r.is_active
          AND r.is_required
          AND (
              r.scope_type = 'PROVIDER_ACCOUNT'
              OR (r.scope_type = 'MODEL' AND r.model_id = v_model.model_id)
              OR (
                  r.scope_type = 'PROJECT'
                  AND r.quota_scope = 'PROJECT:' || v_request.project_id::TEXT
              )
          )
        ORDER BY r.quota_scope ASC, r.dimension ASC, r.rule_id ASC
        FOR SHARE
    LOOP
        IF NOT v_rule.is_verified THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'UNVERIFIED_QUOTA_RULE',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_rule.rule_id
            );
        END IF;

        IF v_rule.policy_version <> v_provider.policy_version THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'STALE_QUOTA_RULE_POLICY',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_rule.rule_id
            );
        END IF;

        IF v_rule.verification_expires_at IS NULL
            OR v_rule.verification_expires_at <= v_now
        THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'EXPIRED_QUOTA_RULE_VERIFICATION',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_rule.rule_id
            );
        END IF;

        IF NOT v_rule.metering_supported
            OR v_rule.unit NOT IN (
                'REQUESTS',
                'INPUT_TOKENS',
                'OUTPUT_TOKENS',
                'TOTAL_TOKENS'
            )
        THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'UNSUPPORTED_QUOTA_UNIT',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_rule.rule_id,
                'unit', v_rule.unit
            );
        END IF;

        IF v_rule.reset_strategy = 'UNKNOWN' THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'UNKNOWN_RESET_STRATEGY',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_rule.rule_id
            );
        END IF;

        IF v_rule.quota_limit IS NULL OR v_rule.quota_limit <= 0 THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'INVALID_QUOTA_LIMIT',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_rule.rule_id
            );
        END IF;

        SELECT COUNT(*), MIN(w.window_id::TEXT)::UUID
        INTO v_window_count, v_window_id
        FROM llm.quota_windows w
        WHERE w.rule_id = v_rule.rule_id
          AND w.window_start <= v_now
          AND w.window_end > v_now;

        IF v_window_count = 0 THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'MISSING_ACTIVE_QUOTA_WINDOW',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_rule.rule_id,
                'quota_scope', v_rule.quota_scope,
                'dimension', v_rule.dimension
            );
        END IF;

        IF v_window_count > 1 THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'AMBIGUOUS_QUOTA_WINDOW',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_rule.rule_id
            );
        END IF;

        v_rule_ids := array_append(v_rule_ids, v_rule.rule_id);
        v_window_ids := array_append(v_window_ids, v_window_id);
    END LOOP;

    IF cardinality(v_rule_ids) = 0 THEN
        RETURN jsonb_build_object(
            'status', 'ONLINE_RESERVATION_REJECTED',
            'reason', 'NO_VERIFIED_QUOTA_RULES',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    -- Acquire FOR UPDATE locks on all target quota windows in global window_id ASC order
    PERFORM 1
    FROM llm.quota_windows w
    WHERE w.window_id = ANY(v_window_ids)
    ORDER BY w.window_id ASC
    FOR UPDATE;

    -- Re-verify every locked window and enforce hard limits + SDD/SOP policy bands before any write
    FOR v_locked IN
        SELECT
            w.window_id,
            w.window_start,
            w.window_end,
            w.quota_limit AS window_limit,
            w.observed_usage,
            w.reserved_usage,
            w.status AS window_status,
            w.refreshed_at,
            w.rule_policy_version,
            r.rule_id,
            r.scope_type,
            r.quota_scope,
            r.dimension,
            r.unit,
            r.quota_limit AS rule_limit,
            r.max_stale_seconds
        FROM llm.quota_windows w
        JOIN llm.quota_rules r
            ON r.rule_id = w.rule_id
        WHERE w.window_id = ANY(v_window_ids)
          AND r.rule_id = ANY(v_rule_ids)
        ORDER BY w.window_id ASC
    LOOP
        IF v_locked.window_start > v_now OR v_locked.window_end <= v_now THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'QUOTA_WINDOW_EXPIRED',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_locked.rule_id,
                'window_id', v_locked.window_id
            );
        END IF;

        IF v_locked.rule_policy_version IS DISTINCT FROM v_provider.policy_version THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'STALE_QUOTA_WINDOW_POLICY',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_locked.rule_id,
                'window_id', v_locked.window_id
            );
        END IF;

        IF v_locked.window_status <> 'AVAILABLE' THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'QUOTA_WINDOW_NOT_AVAILABLE',
                'window_status', v_locked.window_status,
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_locked.rule_id,
                'window_id', v_locked.window_id,
                'next_eligible_at', v_locked.window_end
            );
        END IF;

        IF v_locked.window_limit IS NULL
            OR v_locked.window_limit <> v_locked.rule_limit
        THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'QUOTA_WINDOW_LIMIT_MISMATCH',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_locked.rule_id,
                'window_id', v_locked.window_id
            );
        END IF;

        IF v_locked.refreshed_at > v_now THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'INVALID_QUOTA_WINDOW_TIMESTAMP',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_locked.rule_id,
                'window_id', v_locked.window_id
            );
        END IF;

        IF EXTRACT(EPOCH FROM (v_now - v_locked.refreshed_at)) > v_locked.max_stale_seconds THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'STALE_QUOTA_WINDOW',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_locked.rule_id,
                'window_id', v_locked.window_id
            );
        END IF;

        IF v_locked.unit = 'REQUESTS' THEN
            v_amount := 1;
        ELSIF v_locked.unit = 'INPUT_TOKENS' THEN
            v_amount := p_estimated_input::BIGINT;
        ELSIF v_locked.unit = 'OUTPUT_TOKENS' THEN
            v_amount := v_request.max_output_tokens::BIGINT;
        ELSIF v_locked.unit = 'TOTAL_TOKENS' THEN
            v_amount := p_estimated_input::BIGINT + v_request.max_output_tokens::BIGINT;
        ELSE
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'UNSUPPORTED_QUOTA_UNIT',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_locked.rule_id,
                'unit', v_locked.unit
            );
        END IF;

        v_projected := v_locked.observed_usage + v_locked.reserved_usage + v_amount;

        IF v_projected > v_locked.window_limit THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'QUOTA_INSUFFICIENT',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_locked.rule_id,
                'window_id', v_locked.window_id,
                'dimension', v_locked.dimension,
                'required_amount', v_amount,
                'remaining', GREATEST(0, v_locked.window_limit - (v_locked.observed_usage + v_locked.reserved_usage)),
                'next_eligible_at', v_locked.window_end
            );
        END IF;

        v_ratio := v_projected::NUMERIC / v_locked.window_limit::NUMERIC;
        v_pct := ROUND(v_ratio * 100.0, 2);

        IF v_ratio < 0.50 THEN
            v_band := 'NORMAL';
        ELSIF v_ratio < 0.70 THEN
            v_band := 'OPTIMIZE';
        ELSIF v_ratio < 0.85 THEN
            v_band := 'COMPLEX_ONLY';
        ELSIF v_ratio < 0.95 THEN
            v_band := 'CRITICAL_ONLY';
        ELSE
            v_band := 'SWITCH_OR_DEFER';
        END IF;

        IF v_band = 'SWITCH_OR_DEFER' THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'QUOTA_BAND_SWITCH_OR_DEFER',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_locked.rule_id,
                'window_id', v_locked.window_id,
                'dimension', v_locked.dimension,
                'projected_utilization_pct', v_pct,
                'next_eligible_at', v_locked.window_end
            );
        END IF;

        IF v_band = 'CRITICAL_ONLY' AND v_task.priority < 100 THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'QUOTA_BAND_CRITICAL_ONLY',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_locked.rule_id,
                'window_id', v_locked.window_id,
                'dimension', v_locked.dimension,
                'projected_utilization_pct', v_pct,
                'next_eligible_at', v_locked.window_end
            );
        END IF;

        IF v_band = 'COMPLEX_ONLY'
            AND v_task_class NOT IN ('CODING', 'COMPLEX_DESIGN')
            AND v_task.priority < 100
        THEN
            RETURN jsonb_build_object(
                'status', 'ONLINE_RESERVATION_REJECTED',
                'reason', 'QUOTA_BAND_COMPLEX_ONLY',
                'provider_id', p_provider_id,
                'model_id', p_model_id,
                'rule_id', v_locked.rule_id,
                'window_id', v_locked.window_id,
                'dimension', v_locked.dimension,
                'projected_utilization_pct', v_pct,
                'next_eligible_at', v_locked.window_end
            );
        END IF;

        IF v_ratio >= v_max_ratio THEN
            v_max_ratio := v_ratio;
            v_max_pct := v_pct;
            v_worst_band := v_band;
        END IF;
    END LOOP;

    -- Claim an enabled free ONLINE slot only after all quota checks pass
    IF EXISTS (
        SELECT 1
        FROM execution.slots
        WHERE kind IN ('LOCAL', 'ONLINE')
          AND execution_id = v_request.execution_id
    ) THEN
        RAISE EXCEPTION 'INFERENCE_SLOT_ALREADY_CLAIMED';
    END IF;

    SELECT slot_id
    INTO v_slot
    FROM execution.slots
    WHERE kind = 'ONLINE'
      AND enabled
      AND execution_id IS NULL
    ORDER BY slot_number ASC
    LIMIT 1
    FOR UPDATE SKIP LOCKED;

    IF NOT FOUND THEN
        RETURN jsonb_build_object(
            'status', 'ONLINE_RESERVATION_REJECTED',
            'reason', 'NO_ONLINE_INFERENCE_SLOT',
            'provider_id', p_provider_id,
            'model_id', p_model_id
        );
    END IF;

    PERFORM 1
    FROM execution.leases
    WHERE execution_id = v_request.execution_id
      AND lease_epoch = v_request.lease_epoch
      AND state = 'ACTIVE'
      AND released_at IS NULL
      AND expires_at > v_now
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'INVALID_INFERENCE_LEASE';
    END IF;

    -- Atomic mutation phase: slot -> request route -> quota windows + reservations
    UPDATE execution.slots
    SET execution_id = v_request.execution_id,
        lease_epoch = v_request.lease_epoch,
        claimed_at = v_now
    WHERE slot_id = v_slot;

    UPDATE llm.requests
    SET provider_id = v_model.provider_id,
        model_id = v_model.model_id,
        estimated_input_tokens = p_estimated_input,
        worker_id = p_worker_id,
        input_hash = p_input_hash,
        reserved_at = v_now,
        status = 'RESERVED',
        error_code = NULL,
        next_eligible_at = NULL
    WHERE request_id = p_request_id;

    FOR v_locked IN
        SELECT
            w.window_id,
            w.window_end,
            r.rule_id,
            r.scope_type,
            r.quota_scope,
            r.dimension,
            r.unit
        FROM llm.quota_windows w
        JOIN llm.quota_rules r
            ON r.rule_id = w.rule_id
        WHERE w.window_id = ANY(v_window_ids)
          AND r.rule_id = ANY(v_rule_ids)
        ORDER BY w.window_id ASC
    LOOP
        IF v_locked.unit = 'REQUESTS' THEN
            v_amount := 1;
        ELSIF v_locked.unit = 'INPUT_TOKENS' THEN
            v_amount := p_estimated_input::BIGINT;
        ELSIF v_locked.unit = 'OUTPUT_TOKENS' THEN
            v_amount := v_request.max_output_tokens::BIGINT;
        ELSE
            v_amount := p_estimated_input::BIGINT + v_request.max_output_tokens::BIGINT;
        END IF;

        UPDATE llm.quota_windows
        SET reserved_usage = reserved_usage + v_amount
        WHERE window_id = v_locked.window_id;

        INSERT INTO llm.reservations (
            request_id,
            window_id,
            provider_id,
            reserved_amount,
            status
        )
        VALUES (
            p_request_id,
            v_locked.window_id,
            v_provider.provider_id,
            v_amount,
            'RESERVED'
        )
        RETURNING reservation_id
        INTO v_reservation_id;

        v_reservations := v_reservations || jsonb_build_array(
            jsonb_build_object(
                'reservation_id', v_reservation_id,
                'window_id', v_locked.window_id,
                'rule_id', v_locked.rule_id,
                'scope_type', v_locked.scope_type,
                'quota_scope', v_locked.quota_scope,
                'dimension', v_locked.dimension,
                'unit', v_locked.unit,
                'reserved_amount', v_amount,
                'window_end', v_locked.window_end
            )
        );
    END LOOP;

    RETURN jsonb_build_object(
        'status', 'INFERENCE_RESERVED',
        'request_id', p_request_id,
        'provider_id', v_model.provider_id,
        'provider_policy_version', v_provider.policy_version,
        'model_id', v_model.model_id,
        'model_name', v_model.model_name,
        'model_version', v_model.model_version,
        'context_limit', v_model.context_limit,
        'output_limit', v_model.output_limit,
        'slot_id', v_slot,
        'policy_band', v_worst_band,
        'max_utilization_pct', v_max_pct,
        'reservations', v_reservations
    );
END;
$$;

REVOKE ALL ON FUNCTION llm.reserve_online_inference(
    UUID, TEXT, VARCHAR, UUID, INTEGER, TEXT
) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.reserve_online_inference(
    UUID, TEXT, VARCHAR, UUID, INTEGER, TEXT
) TO agency_llm_gateway;