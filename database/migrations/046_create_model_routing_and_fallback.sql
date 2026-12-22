-- Migration 046: Policy-aware model routing, fallback selection, and circuit breakers

CREATE TABLE llm.routing_policies (
    policy_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL
        REFERENCES projects.projects(project_id),
    task_id UUID NULL,
    data_classification VARCHAR(30) NOT NULL DEFAULT 'UNCLASSIFIED'
        CHECK (data_classification IN (
            'UNCLASSIFIED',
            'CONFIDENTIAL',
            'INTERNAL',
            'NON_SENSITIVE',
            'PUBLIC'
        )),
    allow_external_processing BOOLEAN NOT NULL DEFAULT FALSE,
    routing_preference VARCHAR(20) NOT NULL DEFAULT 'LOCAL_FIRST'
        CHECK (routing_preference IN ('LOCAL_FIRST', 'ONLINE_FIRST')),
    allowed_providers VARCHAR(50)[] NOT NULL DEFAULT ARRAY[]::VARCHAR(50)[],
    approval_ref TEXT NULL,
    verified_at TIMESTAMPTZ NULL,
    expires_at TIMESTAMPTZ NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT routing_policies_project_task_fkey
        FOREIGN KEY (project_id, task_id)
        REFERENCES tasks.tasks(project_id, task_id),
    CONSTRAINT routing_policies_allowed_providers_check
        CHECK (allowed_providers <@ ARRAY['GROQ', 'GEMINI', 'OPENROUTER', 'CLOUDFLARE']::VARCHAR(50)[]),
    CONSTRAINT routing_policies_online_pref_check
        CHECK (routing_preference <> 'ONLINE_FIRST' OR allow_external_processing),
    CONSTRAINT routing_policies_external_auth_check
        CHECK (
            NOT allow_external_processing
            OR (
                data_classification IN ('INTERNAL', 'NON_SENSITIVE', 'PUBLIC')
                AND cardinality(allowed_providers) > 0
                AND approval_ref IS NOT NULL
                AND char_length(btrim(approval_ref)) BETWEEN 3 AND 255
                AND verified_at IS NOT NULL
                AND expires_at IS NOT NULL
                AND expires_at > verified_at
            )
        )
);

CREATE UNIQUE INDEX uq_llm_routing_policy_project
    ON llm.routing_policies (project_id)
    WHERE task_id IS NULL;

CREATE UNIQUE INDEX uq_llm_routing_policy_task
    ON llm.routing_policies (project_id, task_id)
    WHERE task_id IS NOT NULL;

CREATE TABLE llm.circuit_breakers (
    circuit_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    provider_id VARCHAR(50) NOT NULL
        REFERENCES llm.providers(provider_id),
    model_id UUID NULL,
    state VARCHAR(20) NOT NULL DEFAULT 'CLOSED'
        CHECK (state IN ('CLOSED', 'OPEN', 'HALF_OPEN')),
    failure_count INTEGER NOT NULL DEFAULT 0
        CHECK (failure_count >= 0),
    window_started_at TIMESTAMPTZ NULL,
    opened_at TIMESTAMPTZ NULL,
    cooldown_seconds INTEGER NOT NULL DEFAULT 120
        CHECK (cooldown_seconds > 0 AND cooldown_seconds <= 600),
    cooldown_until TIMESTAMPTZ NULL,
    consecutive_half_open_successes INTEGER NOT NULL DEFAULT 0
        CHECK (consecutive_half_open_successes BETWEEN 0 AND 2),
    probe_in_flight BOOLEAN NOT NULL DEFAULT FALSE,
    probe_request_id UUID NULL
        REFERENCES llm.requests(request_id),
    last_error_code VARCHAR(100) NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT circuit_breakers_provider_model_fkey
        FOREIGN KEY (provider_id, model_id)
        REFERENCES llm.models(provider_id, model_id),
    CONSTRAINT circuit_breakers_probe_pair_check
        CHECK (probe_in_flight OR probe_request_id IS NULL),
    CONSTRAINT circuit_breakers_open_cooldown_check
        CHECK (state <> 'OPEN' OR cooldown_until IS NOT NULL)
);

CREATE UNIQUE INDEX uq_llm_circuit_provider
    ON llm.circuit_breakers (provider_id)
    WHERE model_id IS NULL;

CREATE UNIQUE INDEX uq_llm_circuit_model
    ON llm.circuit_breakers (provider_id, model_id)
    WHERE model_id IS NOT NULL;

CREATE OR REPLACE FUNCTION llm.register_routing_policy(
    p_project_id UUID,
    p_data_classification VARCHAR(30),
    p_allow_external_processing BOOLEAN DEFAULT FALSE,
    p_routing_preference VARCHAR(20) DEFAULT 'LOCAL_FIRST',
    p_allowed_providers VARCHAR(50)[] DEFAULT ARRAY[]::VARCHAR(50)[],
    p_approval_ref TEXT DEFAULT NULL,
    p_verified_at TIMESTAMPTZ DEFAULT NULL,
    p_expires_at TIMESTAMPTZ DEFAULT NULL,
    p_task_id UUID DEFAULT NULL,
    p_is_active BOOLEAN DEFAULT TRUE
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_policy llm.routing_policies%ROWTYPE;
    v_providers VARCHAR(50)[];
BEGIN
    SELECT COALESCE(array_agg(DISTINCT upper(btrim(x)) ORDER BY upper(btrim(x))), ARRAY[]::VARCHAR(50)[])
    INTO v_providers
    FROM unnest(COALESCE(p_allowed_providers, ARRAY[]::VARCHAR(50)[])) AS x
    WHERE NULLIF(btrim(x), '') IS NOT NULL;

    IF p_task_id IS NULL THEN
        INSERT INTO llm.routing_policies (
            project_id,
            task_id,
            data_classification,
            allow_external_processing,
            routing_preference,
            allowed_providers,
            approval_ref,
            verified_at,
            expires_at,
            is_active,
            updated_at
        )
        VALUES (
            p_project_id,
            NULL,
            p_data_classification,
            COALESCE(p_allow_external_processing, FALSE),
            COALESCE(p_routing_preference, 'LOCAL_FIRST'),
            v_providers,
            p_approval_ref,
            p_verified_at,
            p_expires_at,
            COALESCE(p_is_active, TRUE),
            now()
        )
        ON CONFLICT (project_id) WHERE task_id IS NULL
        DO UPDATE SET
            data_classification = EXCLUDED.data_classification,
            allow_external_processing = EXCLUDED.allow_external_processing,
            routing_preference = EXCLUDED.routing_preference,
            allowed_providers = EXCLUDED.allowed_providers,
            approval_ref = EXCLUDED.approval_ref,
            verified_at = EXCLUDED.verified_at,
            expires_at = EXCLUDED.expires_at,
            is_active = EXCLUDED.is_active,
            updated_at = now()
        RETURNING * INTO v_policy;
    ELSE
        INSERT INTO llm.routing_policies (
            project_id,
            task_id,
            data_classification,
            allow_external_processing,
            routing_preference,
            allowed_providers,
            approval_ref,
            verified_at,
            expires_at,
            is_active,
            updated_at
        )
        VALUES (
            p_project_id,
            p_task_id,
            p_data_classification,
            COALESCE(p_allow_external_processing, FALSE),
            COALESCE(p_routing_preference, 'LOCAL_FIRST'),
            v_providers,
            p_approval_ref,
            p_verified_at,
            p_expires_at,
            COALESCE(p_is_active, TRUE),
            now()
        )
        ON CONFLICT (project_id, task_id) WHERE task_id IS NOT NULL
        DO UPDATE SET
            data_classification = EXCLUDED.data_classification,
            allow_external_processing = EXCLUDED.allow_external_processing,
            routing_preference = EXCLUDED.routing_preference,
            allowed_providers = EXCLUDED.allowed_providers,
            approval_ref = EXCLUDED.approval_ref,
            verified_at = EXCLUDED.verified_at,
            expires_at = EXCLUDED.expires_at,
            is_active = EXCLUDED.is_active,
            updated_at = now()
        RETURNING * INTO v_policy;
    END IF;

    RETURN jsonb_build_object(
        'status', 'ROUTING_POLICY_REGISTERED',
        'policy_id', v_policy.policy_id,
        'project_id', v_policy.project_id,
        'task_id', v_policy.task_id,
        'data_classification', v_policy.data_classification,
        'allow_external_processing', v_policy.allow_external_processing,
        'routing_preference', v_policy.routing_preference,
        'allowed_providers', to_jsonb(v_policy.allowed_providers),
        'expires_at', v_policy.expires_at,
        'is_active', v_policy.is_active
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.record_circuit_outcome(
    p_request_id UUID,
    p_worker_id TEXT,
    p_success BOOLEAN,
    p_error_code TEXT DEFAULT NULL,
    p_security_failure BOOLEAN DEFAULT FALSE
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_now TIMESTAMPTZ := clock_timestamp();
    v_request llm.requests%ROWTYPE;
    v_base_cooldown INTEGER;
    v_circuit llm.circuit_breakers%ROWTYPE;
    v_target_model UUID;
    v_new_count INTEGER;
    v_window_start TIMESTAMPTZ;
    v_new_cooldown INTEGER;
    v_results JSONB := '[]'::jsonb;
    v_scope_idx INTEGER;
BEGIN
    IF p_request_id IS NULL
        OR p_worker_id IS NULL
        OR p_success IS NULL
    THEN
        RAISE EXCEPTION 'INVALID_CIRCUIT_OUTCOME_INPUT';
    END IF;

    IF NOT p_success AND p_error_code = 'PROVIDER_RATE_LIMITED_429' THEN
        RAISE EXCEPTION 'RATE_LIMIT_USES_QUOTA_WINDOW_NOT_CIRCUIT_BREAKER';
    END IF;

    SELECT r.*
    INTO v_request
    FROM llm.requests r
    WHERE r.request_id = p_request_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_FOUND';
    END IF;

    IF v_request.worker_id IS DISTINCT FROM p_worker_id
        OR v_request.provider_id IS NULL
        OR v_request.model_id IS NULL
    THEN
        RAISE EXCEPTION 'CIRCUIT_OUTCOME_NOT_AUTHORIZED';
    END IF;

    v_base_cooldown := CASE
        WHEN v_request.provider_id = 'OLLAMA' THEN 60
        ELSE 120
    END;

    -- Deterministic lock order: provider-level circuit first, model-level circuit second
    FOR v_scope_idx IN 1..2 LOOP
        v_target_model := CASE WHEN v_scope_idx = 1 THEN NULL ELSE v_request.model_id END;

        IF v_target_model IS NULL THEN
            INSERT INTO llm.circuit_breakers (provider_id, model_id, cooldown_seconds)
            VALUES (v_request.provider_id, NULL, v_base_cooldown)
            ON CONFLICT (provider_id) WHERE model_id IS NULL DO NOTHING;

            SELECT cb.*
            INTO v_circuit
            FROM llm.circuit_breakers cb
            WHERE cb.provider_id = v_request.provider_id
              AND cb.model_id IS NULL
            FOR UPDATE;
        ELSE
            INSERT INTO llm.circuit_breakers (provider_id, model_id, cooldown_seconds)
            VALUES (v_request.provider_id, v_target_model, v_base_cooldown)
            ON CONFLICT (provider_id, model_id) WHERE model_id IS NOT NULL DO NOTHING;

            SELECT cb.*
            INTO v_circuit
            FROM llm.circuit_breakers cb
            WHERE cb.provider_id = v_request.provider_id
              AND cb.model_id = v_target_model
            FOR UPDATE;
        END IF;

        IF p_success THEN
            IF v_circuit.state = 'HALF_OPEN'
                AND (v_circuit.probe_request_id IS NULL OR v_circuit.probe_request_id = p_request_id)
            THEN
                IF v_circuit.consecutive_half_open_successes + 1 >= 2 THEN
                    UPDATE llm.circuit_breakers
                    SET state = 'CLOSED',
                        failure_count = 0,
                        window_started_at = NULL,
                        opened_at = NULL,
                        cooldown_seconds = v_base_cooldown,
                        cooldown_until = NULL,
                        consecutive_half_open_successes = 0,
                        probe_in_flight = FALSE,
                        probe_request_id = NULL,
                        last_error_code = NULL,
                        updated_at = v_now
                    WHERE circuit_id = v_circuit.circuit_id
                    RETURNING * INTO v_circuit;
                ELSE
                    UPDATE llm.circuit_breakers
                    SET consecutive_half_open_successes = v_circuit.consecutive_half_open_successes + 1,
                        probe_in_flight = FALSE,
                        probe_request_id = NULL,
                        updated_at = v_now
                    WHERE circuit_id = v_circuit.circuit_id
                    RETURNING * INTO v_circuit;
                END IF;
            ELSIF v_circuit.state = 'CLOSED' THEN
                UPDATE llm.circuit_breakers
                SET failure_count = 0,
                    window_started_at = NULL,
                    cooldown_seconds = v_base_cooldown,
                    last_error_code = NULL,
                    updated_at = v_now
                WHERE circuit_id = v_circuit.circuit_id
                RETURNING * INTO v_circuit;
            END IF;
        ELSE
            IF COALESCE(p_security_failure, FALSE) THEN
                v_new_cooldown := 600;
                UPDATE llm.circuit_breakers
                SET state = 'OPEN',
                    failure_count = GREATEST(v_circuit.failure_count + 1, 3),
                    window_started_at = COALESCE(v_circuit.window_started_at, v_now),
                    opened_at = v_now,
                    cooldown_seconds = v_new_cooldown,
                    cooldown_until = v_now + make_interval(secs => v_new_cooldown),
                    consecutive_half_open_successes = 0,
                    probe_in_flight = FALSE,
                    probe_request_id = NULL,
                    last_error_code = COALESCE(p_error_code, 'SECURITY_FAILURE'),
                    updated_at = v_now
                WHERE circuit_id = v_circuit.circuit_id
                RETURNING * INTO v_circuit;
            ELSIF v_circuit.state = 'HALF_OPEN'
                AND (v_circuit.probe_request_id IS NULL OR v_circuit.probe_request_id = p_request_id)
            THEN
                v_new_cooldown := LEAST(600, v_circuit.cooldown_seconds * 2);
                UPDATE llm.circuit_breakers
                SET state = 'OPEN',
                    failure_count = v_circuit.failure_count + 1,
                    opened_at = v_now,
                    cooldown_seconds = v_new_cooldown,
                    cooldown_until = v_now + make_interval(secs => v_new_cooldown),
                    consecutive_half_open_successes = 0,
                    probe_in_flight = FALSE,
                    probe_request_id = NULL,
                    last_error_code = p_error_code,
                    updated_at = v_now
                WHERE circuit_id = v_circuit.circuit_id
                RETURNING * INTO v_circuit;
            ELSIF v_circuit.state = 'CLOSED' THEN
                IF v_circuit.window_started_at IS NULL
                    OR EXTRACT(EPOCH FROM (v_now - v_circuit.window_started_at)) > 300
                THEN
                    v_window_start := v_now;
                    v_new_count := 1;
                ELSE
                    v_window_start := v_circuit.window_started_at;
                    v_new_count := v_circuit.failure_count + 1;
                END IF;

                IF v_new_count >= 3 THEN
                    UPDATE llm.circuit_breakers
                    SET state = 'OPEN',
                        failure_count = v_new_count,
                        window_started_at = v_window_start,
                        opened_at = v_now,
                        cooldown_seconds = v_base_cooldown,
                        cooldown_until = v_now + make_interval(secs => v_base_cooldown),
                        consecutive_half_open_successes = 0,
                        probe_in_flight = FALSE,
                        probe_request_id = NULL,
                        last_error_code = p_error_code,
                        updated_at = v_now
                    WHERE circuit_id = v_circuit.circuit_id
                    RETURNING * INTO v_circuit;
                ELSE
                    UPDATE llm.circuit_breakers
                    SET failure_count = v_new_count,
                        window_started_at = v_window_start,
                        last_error_code = p_error_code,
                        updated_at = v_now
                    WHERE circuit_id = v_circuit.circuit_id
                    RETURNING * INTO v_circuit;
                END IF;
            END IF;
        END IF;

        v_results := v_results || jsonb_build_array(
            jsonb_build_object(
                'circuit_id', v_circuit.circuit_id,
                'provider_id', v_circuit.provider_id,
                'model_id', v_circuit.model_id,
                'state', v_circuit.state,
                'failure_count', v_circuit.failure_count,
                'consecutive_half_open_successes', v_circuit.consecutive_half_open_successes,
                'cooldown_until', v_circuit.cooldown_until,
                'probe_in_flight', v_circuit.probe_in_flight
            )
        );
    END LOOP;

    RETURN jsonb_build_object(
        'status', 'CIRCUIT_OUTCOME_RECORDED',
        'request_id', p_request_id,
        'circuits', v_results
    );
END;
$$;

CREATE OR REPLACE FUNCTION llm.select_and_reserve_route(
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
    v_now TIMESTAMPTZ := clock_timestamp();
    v_request llm.requests%ROWTYPE;
    v_auth JSONB;
    v_control llm.gateway_control%ROWTYPE;
    v_policy llm.routing_policies%ROWTYPE;
    v_policy_found BOOLEAN := FALSE;
    v_data_class VARCHAR(30) := 'UNCLASSIFIED';
    v_allow_external BOOLEAN := FALSE;
    v_routing_pref VARCHAR(20) := 'LOCAL_FIRST';
    v_allowed_providers VARCHAR(50)[] := ARRAY[]::VARCHAR(50)[];
    v_role_id TEXT;
    v_task_class TEXT;
    v_input_budget INTEGER;
    v_has_prior_attempt BOOLEAN := FALSE;
    v_cand RECORD;
    v_cand_index INTEGER := 0;
    v_provider_cb llm.circuit_breakers%ROWTYPE;
    v_model_cb llm.circuit_breakers%ROWTYPE;
    v_cb_blocked_reason TEXT;
    v_cb_retry_at TIMESTAMPTZ;
    v_is_probe BOOLEAN;
    v_reserve_res JSONB;
    v_cand_next TIMESTAMPTZ;
    v_earliest_next TIMESTAMPTZ := NULL;
    v_skipped JSONB := '[]'::jsonb;
    v_fallback_used BOOLEAN := FALSE;
    v_defer_reason TEXT;
    v_local_slot_available BOOLEAN := FALSE;
    v_policy_note TEXT := NULL;
BEGIN
    IF p_request_id IS NULL
        OR p_worker_id IS NULL
        OR p_worker_id !~ '^[A-Za-z0-9_-]{1,100}$'
        OR p_input_hash IS NULL
        OR p_input_hash !~ '^[a-f0-9]{64}$'
        OR p_estimated_input IS NULL
        OR p_estimated_input < 1
    THEN
        RAISE EXCEPTION 'INVALID_ROUTE_SELECTION_INPUT';
    END IF;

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

    SELECT r.*
    INTO v_request
    FROM llm.requests r
    WHERE r.request_id = p_request_id
    FOR UPDATE;

    IF v_request.status NOT IN ('PENDING', 'DEFERRED') THEN
        RAISE EXCEPTION 'LLM_REQUEST_NOT_ELIGIBLE';
    END IF;

    IF v_request.next_eligible_at IS NOT NULL
        AND v_request.next_eligible_at > v_now
    THEN
        RETURN jsonb_build_object(
            'status', 'REQUEST_DEFERRED',
            'request_id', p_request_id,
            'reason', v_request.error_code,
            'next_eligible_at', v_request.next_eligible_at
        );
    END IF;

    IF v_request.policy_version IS DISTINCT FROM (v_auth->>'policy_version')::INTEGER THEN
        RAISE EXCEPTION 'LLM_POLICY_VERSION_CHANGED';
    END IF;

    v_role_id := v_request.request_payload->>'role_id';
    v_task_class := v_request.request_payload->>'task_class';
    v_input_budget := (v_request.request_payload->>'input_budget')::INTEGER;

    IF p_estimated_input > v_input_budget THEN
        RAISE EXCEPTION 'INPUT_TOKEN_BUDGET_EXCEEDED';
    END IF;

    -- Never fall back while any request or quota reservation on this execution is uncertain
    IF EXISTS (
        SELECT 1
        FROM llm.requests prior
        WHERE prior.execution_id = v_request.execution_id
          AND prior.status = 'RECONCILING'
    ) OR EXISTS (
        SELECT 1
        FROM llm.reservations res
        JOIN llm.requests prior
            ON prior.request_id = res.request_id
        WHERE prior.execution_id = v_request.execution_id
          AND res.status = 'RECONCILING'
    ) THEN
        RETURN jsonb_build_object(
            'status', 'ROUTE_BLOCKED',
            'request_id', p_request_id,
            'reason', 'UNCERTAIN_PRIOR_ATTEMPT_REQUIRES_RECONCILIATION'
        );
    END IF;

    SELECT EXISTS (
        SELECT 1
        FROM llm.requests prior
        WHERE prior.execution_id = v_request.execution_id
          AND prior.request_id <> p_request_id
          AND prior.status IN ('FAILED', 'CANCELLED')
    )
    INTO v_has_prior_attempt;

    SELECT gc.*
    INTO v_control
    FROM llm.gateway_control gc
    WHERE gc.singleton = TRUE
    FOR SHARE;

    IF NOT FOUND OR NOT v_control.enabled THEN
        RETURN jsonb_build_object(
            'status', 'ROUTE_BLOCKED',
            'request_id', p_request_id,
            'reason', 'LLM_GATEWAY_DISABLED'
        );
    END IF;

    -- Resolve task-level policy first, then project-level policy, else fail-closed local-only
    SELECT rp.*
    INTO v_policy
    FROM llm.routing_policies rp
    WHERE rp.project_id = v_request.project_id
      AND rp.task_id = v_request.task_id
      AND rp.is_active
    FOR SHARE;

    IF FOUND THEN
        v_policy_found := TRUE;
    ELSE
        SELECT rp.*
        INTO v_policy
        FROM llm.routing_policies rp
        WHERE rp.project_id = v_request.project_id
          AND rp.task_id IS NULL
          AND rp.is_active
        FOR SHARE;
        IF FOUND THEN
            v_policy_found := TRUE;
        END IF;
    END IF;

    IF v_policy_found THEN
        v_data_class := v_policy.data_classification;
        IF v_policy.allow_external_processing THEN
            IF v_policy.expires_at IS NOT NULL AND v_policy.expires_at > v_now THEN
                v_allow_external := TRUE;
                v_allowed_providers := v_policy.allowed_providers;
                v_routing_pref := v_policy.routing_preference;
            ELSE
                v_allow_external := FALSE;
                v_routing_pref := 'LOCAL_FIRST';
                v_policy_note := 'EXTERNAL_POLICY_EXPIRED';
            END IF;
        END IF;
    END IF;

    IF NOT v_control.online_enabled THEN
        IF v_allow_external THEN
            v_policy_note := COALESCE(v_policy_note, 'ONLINE_INFERENCE_DISABLED');
        END IF;
    END IF;

    -- Build deterministic ordered candidate set:
    -- ONLINE_FIRST (authorized + online_enabled): GROQ -> GEMINI -> OPENROUTER -> CLOUDFLARE -> OLLAMA
    -- LOCAL_FIRST (default / private): OLLAMA -> (authorized online providers in preference order)
    FOR v_cand IN
        SELECT
            m.provider_id,
            p.provider_type,
            m.model_id,
            m.model_name,
            CASE
                WHEN v_routing_pref = 'ONLINE_FIRST' AND p.provider_type = 'ONLINE' THEN 1
                WHEN v_routing_pref = 'LOCAL_FIRST' AND p.provider_type = 'LOCAL' THEN 1
                ELSE 2
            END AS tier_rank,
            CASE p.provider_id
                WHEN 'GROQ' THEN 1
                WHEN 'GEMINI' THEN 2
                WHEN 'OPENROUTER' THEN 3
                WHEN 'CLOUDFLARE' THEN 4
                WHEN 'OLLAMA' THEN 5
                ELSE 99
            END AS provider_rank,
            CASE
                WHEN (m.configuration->>'route_priority') ~ '^[0-9]+$'
                THEN (m.configuration->>'route_priority')::INTEGER
                ELSE 100
            END AS model_priority,
            CASE
                WHEN (m.benchmark_results->>'score') ~ '^[0-9]+(\.[0-9]+)?$'
                THEN (m.benchmark_results->>'score')::NUMERIC
                ELSE 0
            END AS benchmark_score
        FROM llm.models m
        JOIN llm.providers p
            ON p.provider_id = m.provider_id
        WHERE m.status = 'ACTIVE'
          AND m.stable_version
          AND COALESCE(m.capabilities->'completion', 'false'::jsonb) = 'true'::jsonb
          AND (m.capabilities->'task_classes') ? v_task_class
          AND (
              NOT (m.capabilities ? 'roles')
              OR (m.capabilities->'roles') ? v_role_id
          )
          AND m.context_limit >= v_input_budget + v_request.max_output_tokens
          AND m.output_limit >= v_request.max_output_tokens
          AND (
              (
                  p.provider_type = 'LOCAL'
                  AND p.provider_id = 'OLLAMA'
                  AND p.is_enabled
                  AND p.privacy_verified
                  AND p.base_url = 'http://127.0.0.1:11434'
                  AND COALESCE(m.configuration->'local_only', 'false'::jsonb) = 'true'::jsonb
              )
              OR (
                  p.provider_type = 'ONLINE'
                  AND v_allow_external
                  AND v_control.online_enabled
                  AND p.provider_id = ANY(v_allowed_providers)
                  AND COALESCE(m.configuration->'local_only', 'false'::jsonb) <> 'true'::jsonb
              )
          )
        ORDER BY tier_rank ASC, provider_rank ASC, model_priority ASC, benchmark_score DESC, m.model_id ASC
    LOOP
        v_cand_index := v_cand_index + 1;
        v_cb_blocked_reason := NULL;
        v_cb_retry_at := NULL;
        v_is_probe := FALSE;
        v_provider_cb.circuit_id := NULL;
        v_model_cb.circuit_id := NULL;

        -- Lock existing provider-level then model-level circuit rows if present
        SELECT cb.*
        INTO v_provider_cb
        FROM llm.circuit_breakers cb
        WHERE cb.provider_id = v_cand.provider_id
          AND cb.model_id IS NULL
        FOR UPDATE;

        SELECT cb.*
        INTO v_model_cb
        FROM llm.circuit_breakers cb
        WHERE cb.provider_id = v_cand.provider_id
          AND cb.model_id = v_cand.model_id
        FOR UPDATE;

        IF v_provider_cb.circuit_id IS NOT NULL THEN
            IF v_provider_cb.state = 'OPEN' AND v_provider_cb.cooldown_until > v_now THEN
                v_cb_blocked_reason := 'PROVIDER_CIRCUIT_OPEN';
                v_cb_retry_at := v_provider_cb.cooldown_until;
            ELSIF v_provider_cb.state = 'HALF_OPEN' AND v_provider_cb.probe_in_flight THEN
                v_cb_blocked_reason := 'PROVIDER_CIRCUIT_PROBE_IN_FLIGHT';
                v_cb_retry_at := v_now + INTERVAL '30 seconds';
            ELSIF v_provider_cb.state IN ('OPEN', 'HALF_OPEN') THEN
                v_is_probe := TRUE;
            END IF;
        END IF;

        IF v_cb_blocked_reason IS NULL AND v_model_cb.circuit_id IS NOT NULL THEN
            IF v_model_cb.state = 'OPEN' AND v_model_cb.cooldown_until > v_now THEN
                v_cb_blocked_reason := 'MODEL_CIRCUIT_OPEN';
                v_cb_retry_at := v_model_cb.cooldown_until;
            ELSIF v_model_cb.state = 'HALF_OPEN' AND v_model_cb.probe_in_flight THEN
                v_cb_blocked_reason := 'MODEL_CIRCUIT_PROBE_IN_FLIGHT';
                v_cb_retry_at := v_now + INTERVAL '30 seconds';
            ELSIF v_model_cb.state IN ('OPEN', 'HALF_OPEN') THEN
                v_is_probe := TRUE;
            END IF;
        END IF;

        IF v_cb_blocked_reason IS NOT NULL THEN
            IF v_cb_retry_at IS NOT NULL
                AND (v_earliest_next IS NULL OR v_cb_retry_at < v_earliest_next)
            THEN
                v_earliest_next := v_cb_retry_at;
            END IF;

            v_skipped := v_skipped || jsonb_build_array(
                jsonb_build_object(
                    'provider_id', v_cand.provider_id,
                    'model_id', v_cand.model_id,
                    'reason', v_cb_blocked_reason,
                    'next_eligible_at', v_cb_retry_at
                )
            );
            CONTINUE;
        END IF;

        IF v_cand.provider_type = 'LOCAL' THEN
            SELECT EXISTS (
                SELECT 1
                FROM execution.slots s
                WHERE s.kind = 'LOCAL'
                  AND s.enabled
                  AND s.execution_id IS NULL
            )
            INTO v_local_slot_available;

            IF NOT v_local_slot_available THEN
                v_cand_next := v_now + INTERVAL '30 seconds';
                IF v_earliest_next IS NULL OR v_cand_next < v_earliest_next THEN
                    v_earliest_next := v_cand_next;
                END IF;
                v_skipped := v_skipped || jsonb_build_array(
                    jsonb_build_object(
                        'provider_id', v_cand.provider_id,
                        'model_id', v_cand.model_id,
                        'reason', 'NO_LOCAL_INFERENCE_SLOT',
                        'next_eligible_at', v_cand_next
                    )
                );
                CONTINUE;
            END IF;

            v_reserve_res := llm.reserve_local_inference(
                p_request_id,
                p_worker_id,
                p_estimated_input,
                p_input_hash
            );

            IF v_reserve_res->>'status' = 'REQUEST_DEFERRED' THEN
                -- Undo deferral flag so subsequent fallback candidates can be evaluated
                UPDATE llm.requests
                SET status = 'PENDING',
                    error_code = NULL,
                    next_eligible_at = NULL
                WHERE request_id = p_request_id;

                v_cand_next := NULLIF(v_reserve_res->>'next_eligible_at', '')::TIMESTAMPTZ;
                IF v_cand_next IS NOT NULL
                    AND (v_earliest_next IS NULL OR v_cand_next < v_earliest_next)
                THEN
                    v_earliest_next := v_cand_next;
                END IF;

                v_skipped := v_skipped || jsonb_build_array(
                    jsonb_build_object(
                        'provider_id', v_cand.provider_id,
                        'model_id', v_cand.model_id,
                        'reason', v_reserve_res->>'reason',
                        'next_eligible_at', v_reserve_res->>'next_eligible_at'
                    )
                );
                CONTINUE;
            END IF;
        ELSE
            v_reserve_res := llm.reserve_online_inference(
                p_request_id,
                p_worker_id,
                v_cand.provider_id,
                v_cand.model_id,
                p_estimated_input,
                p_input_hash
            );

            IF v_reserve_res->>'status' <> 'INFERENCE_RESERVED' THEN
                v_cand_next := NULLIF(v_reserve_res->>'next_eligible_at', '')::TIMESTAMPTZ;
                IF v_cand_next IS NOT NULL
                    AND v_cand_next > v_now
                    AND (v_earliest_next IS NULL OR v_cand_next < v_earliest_next)
                THEN
                    v_earliest_next := v_cand_next;
                END IF;

                v_skipped := v_skipped || jsonb_build_array(
                    jsonb_build_object(
                        'provider_id', v_cand.provider_id,
                        'model_id', v_cand.model_id,
                        'reason', v_reserve_res->>'reason',
                        'next_eligible_at', v_reserve_res->>'next_eligible_at'
                    )
                );
                CONTINUE;
            END IF;
        END IF;

        -- Winning candidate reserved! Record fallback flag and claim single HALF_OPEN probe if applicable
        v_fallback_used := (v_cand_index > 1 OR v_has_prior_attempt);

        UPDATE llm.requests
        SET fallback_used = v_fallback_used
        WHERE request_id = p_request_id;

        IF v_provider_cb.circuit_id IS NOT NULL
            AND v_provider_cb.state IN ('OPEN', 'HALF_OPEN')
        THEN
            UPDATE llm.circuit_breakers
            SET state = 'HALF_OPEN',
                probe_in_flight = TRUE,
                probe_request_id = p_request_id,
                updated_at = v_now
            WHERE circuit_id = v_provider_cb.circuit_id;
        END IF;

        IF v_model_cb.circuit_id IS NOT NULL
            AND v_model_cb.state IN ('OPEN', 'HALF_OPEN')
        THEN
            UPDATE llm.circuit_breakers
            SET state = 'HALF_OPEN',
                probe_in_flight = TRUE,
                probe_request_id = p_request_id,
                updated_at = v_now
            WHERE circuit_id = v_model_cb.circuit_id;
        END IF;

        RETURN v_reserve_res || jsonb_build_object(
            'data_classification', v_data_class,
            'external_processing_allowed', v_allow_external,
            'routing_preference', v_routing_pref,
            'fallback_used', v_fallback_used,
            'circuit_probe', v_is_probe,
            'skipped_candidates', v_skipped
        );
    END LOOP;

    -- No candidate route succeeded -> durable pre-dispatch deferral (does not consume retries)
    IF v_cand_index = 0 THEN
        IF NOT v_allow_external THEN
            v_defer_reason := COALESCE(v_policy_note, 'NO_ELIGIBLE_LOCAL_ROUTE_EXTERNAL_DENIED');
        ELSE
            v_defer_reason := COALESCE(v_policy_note, 'NO_ELIGIBLE_ROUTE');
        END IF;
    ELSE
        v_defer_reason := 'NO_AVAILABLE_ROUTE_CAPACITY';
    END IF;

    IF v_earliest_next IS NULL OR v_earliest_next <= v_now THEN
        v_earliest_next := v_now + INTERVAL '30 seconds';
    END IF;

    UPDATE llm.requests
    SET status = 'DEFERRED',
        error_code = v_defer_reason,
        next_eligible_at = v_earliest_next
    WHERE request_id = p_request_id;

    RETURN jsonb_build_object(
        'status', 'ROUTE_DEFERRED',
        'request_id', p_request_id,
        'reason', v_defer_reason,
        'next_eligible_at', v_earliest_next,
        'data_classification', v_data_class,
        'external_processing_allowed', v_allow_external,
        'routing_preference', v_routing_pref,
        'skipped_candidates', v_skipped
    );
END;
$$;

REVOKE ALL ON TABLE llm.routing_policies FROM PUBLIC;
REVOKE ALL ON TABLE llm.circuit_breakers FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.register_routing_policy(
    UUID, VARCHAR, BOOLEAN, VARCHAR, VARCHAR[], TEXT, TIMESTAMPTZ, TIMESTAMPTZ, UUID, BOOLEAN
) FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.record_circuit_outcome(
    UUID, TEXT, BOOLEAN, TEXT, BOOLEAN
) FROM PUBLIC;
REVOKE ALL ON FUNCTION llm.select_and_reserve_route(
    UUID, TEXT, INTEGER, TEXT
) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION llm.record_circuit_outcome(
    UUID, TEXT, BOOLEAN, TEXT, BOOLEAN
) TO agency_llm_gateway;
GRANT EXECUTE ON FUNCTION llm.select_and_reserve_route(
    UUID, TEXT, INTEGER, TEXT
) TO agency_llm_gateway;