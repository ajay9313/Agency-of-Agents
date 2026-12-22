-- Rollback-only verification for Migration 044: Atomic online quota admission and reservation

BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
SET LOCAL client_min_messages = NOTICE;

DO $$
DECLARE
    p UUID;
    t UUID;
    e UUID;
    epoch BIGINT;
    task_version INTEGER;
    correlation UUID;
    v_workflow_id TEXT;
    v_request_id UUID := gen_random_uuid();
    v_model_id UUID := gen_random_uuid();
    v_owner_id TEXT := 'QUOTA-TEST-' || gen_random_uuid()::TEXT;
    v_agent_id TEXT := 'QUOTA-AGENT-' || gen_random_uuid()::TEXT;
    v_worker_id TEXT := 'QUOTA-TEST-WORKER';
    v_input_hash TEXT := repeat('e', 64);
    v_win_start TIMESTAMPTZ := clock_timestamp() - INTERVAL '5 seconds';
    v_day_start TIMESTAMPTZ := clock_timestamp() - INTERVAL '10 seconds';
    v_rpm_rule UUID;
    v_ipm_rule UUID;
    v_opm_rule UUID;
    v_tpd_rule UUID;
    payload JSONB;
    result JSONB;
    v_blocked BOOLEAN := FALSE;
BEGIN
    PERFORM 1
    FROM execution.dispatch_control
    WHERE singleton AND NOT enabled
    FOR UPDATE;

    IF NOT FOUND
        OR EXISTS (SELECT 1 FROM execution.leases WHERE released_at IS NULL)
        OR EXISTS (SELECT 1 FROM tasks.tasks WHERE status = 'PENDING')
    THEN
        RAISE EXCEPTION 'TEST_REQUIRES_IDLE_SYSTEM';
    END IF;

    PERFORM 1
    FROM llm.gateway_control
    WHERE singleton AND NOT enabled AND NOT online_enabled
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'GATEWAY_MUST_BE_DISABLED';
    END IF;

    IF NOT has_function_privilege(
        'agency_llm_gateway',
        'llm.reserve_online_inference(uuid,text,varchar,uuid,integer,text)',
        'EXECUTE'
    ) THEN
        RAISE EXCEPTION 'MISSING_GATEWAY_EXECUTE_GRANT';
    END IF;

    -- Enable dispatch and gateway (keep online_enabled = FALSE first for TEST 01)
    UPDATE execution.dispatch_control SET enabled = TRUE WHERE singleton;
    UPDATE llm.gateway_control SET enabled = TRUE, online_enabled = FALSE WHERE singleton;

    SELECT n8n_workflow_id
    INTO v_workflow_id
    FROM agents.workflows
    WHERE workflow_code = 'WF-01'
      AND is_enabled;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'WF01_NOT_FOUND';
    END IF;

    INSERT INTO projects.projects(name)
    VALUES ('Rollback Online Quota Test')
    RETURNING project_id INTO p;

    INSERT INTO tasks.tasks (
        project_id,
        title,
        instruction,
        assigned_role_code
    )
    VALUES (
        p,
        'Online Quota Reservation Test',
        'AGENCY_LLM_GATEWAY_SMOKE_TEST',
        'PM'
    )
    RETURNING task_id, correlation_id
    INTO t, correlation;

    UPDATE tasks.tasks SET status = 'PENDING' WHERE task_id = t;
    UPDATE tasks.tasks SET eligible_since = clock_timestamp() WHERE task_id = t
    RETURNING version INTO task_version;

    result := execution.reserve_agent_attempt(
        p,
        t,
        task_version,
        'WF-00:' || v_owner_id,
        ARRAY['PROJECT:' || p::TEXT]
    );
    e := (result->>'execution_id')::UUID;
    epoch := (result->>'lease_epoch')::BIGINT;

    PERFORM execution.prepare_task_assignment(e, epoch, v_owner_id);

    INSERT INTO execution.agent_starts (
        execution_id,
        lease_epoch,
        workflow_code,
        workflow_id,
        agent_execution_id,
        database_role
    )
    VALUES (
        e, epoch, 'WF-01', v_workflow_id, v_agent_id, 'agency_agent_wf01'
    );

    UPDATE tasks.tasks SET status = 'IN_PROGRESS' WHERE task_id = t;

    payload := jsonb_build_object(
        'schema_version', '1.0',
        'request_id', v_request_id,
        'project_id', p,
        'task_id', t,
        'execution_id', e,
        'lease_epoch', epoch,
        'role_id', 'PM',
        'attempt', 1,
        'correlation_id', correlation,
        'idempotency_key', 'quota-test:' || v_request_id,
        'prompt_version', 'gateway-smoke-v1',
        'context_refs', '[]'::JSONB,
        'output_schema_id', 'gateway-smoke-result-v1',
        'task_class', 'CLASSIFICATION',
        'input_budget', 512,
        'output_budget', 64
    );

    result := llm.create_inference_request(payload, 'PM', v_agent_id);
    IF result->>'status' IS DISTINCT FROM 'REQUEST_CREATED' THEN
        RAISE EXCEPTION 'REQUEST_CREATION_FAILED: %', result;
    END IF;

    -- Synthetic online model on GROQ (rolled back at end of script)
    INSERT INTO llm.models (
        model_id,
        provider_id,
        model_name,
        model_version,
        capabilities,
        configuration,
        benchmark_results,
        stable_version,
        context_limit,
        output_limit,
        status
    ) VALUES (
        v_model_id,
        'GROQ',
        'synthetic-online-model',
        'v1-synthetic',
        '{"completion": true, "task_classes": ["CLASSIFICATION", "CODING"]}'::jsonb,
        '{"local_only": false, "test_only": true}'::jsonb,
        '{}'::jsonb,
        TRUE,
        4096,
        1024,
        'ACTIVE'
    );

    -- TEST 01: online_enabled = FALSE fails closed
    result := llm.reserve_online_inference(v_request_id, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    IF result->>'status' <> 'ONLINE_RESERVATION_REJECTED'
       OR result->>'reason' <> 'ONLINE_INFERENCE_DISABLED' THEN
        RAISE EXCEPTION 'TEST 01 FAILED: expected ONLINE_INFERENCE_DISABLED, got %', result;
    END IF;
    RAISE NOTICE 'TEST 01 PASSED: Online inference disabled guard verified';

    -- Enable online switch inside rollback transaction
    UPDATE llm.gateway_control SET online_enabled = TRUE WHERE singleton;

    -- TEST 02: Explicit external privacy & zero-paid-usage policy gates
    UPDATE llm.providers
    SET base_url = 'https://synthetic.groq.example/openai/v1',
        privacy_verified = TRUE,
        free_eligibility_verified = TRUE,
        is_enabled = TRUE,
        privacy_policy = '{}'::jsonb,
        free_policy = '{}'::jsonb
    WHERE provider_id = 'GROQ';

    result := llm.reserve_online_inference(v_request_id, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    IF result->>'reason' <> 'EXTERNAL_PROCESSING_NOT_AUTHORIZED' THEN
        RAISE EXCEPTION 'TEST 02 FAILED: expected EXTERNAL_PROCESSING_NOT_AUTHORIZED, got %', result;
    END IF;

    UPDATE llm.providers
    SET privacy_policy = '{"external_processing_allowed": true}'::jsonb
    WHERE provider_id = 'GROQ';

    result := llm.reserve_online_inference(v_request_id, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    IF result->>'reason' <> 'FREE_ONLY_ENFORCEMENT_NOT_VERIFIED' THEN
        RAISE EXCEPTION 'TEST 02 FAILED: expected FREE_ONLY_ENFORCEMENT_NOT_VERIFIED, got %', result;
    END IF;

    UPDATE llm.providers
    SET free_policy = '{"no_automatic_paid_usage": true}'::jsonb
    WHERE provider_id = 'GROQ';
    RAISE NOTICE 'TEST 02 PASSED: External privacy and free-only policy gates verified';

    -- Register 4 verified rules covering all 3 scopes and all 4 metered units
    v_rpm_rule := (llm.register_quota_rule(
        p_provider_id => 'GROQ',
        p_scope_type => 'PROVIDER_ACCOUNT',
        p_dimension => 'RPM',
        p_unit => 'REQUESTS',
        p_window_seconds => 60,
        p_reset_strategy => 'FIXED_UTC',
        p_quota_limit => 30,
        p_max_stale_seconds => 300,
        p_source_evidence => '{"source_type":"SYNTHETIC_TEST","evidence_ref":"044-rpm"}'::jsonb,
        p_is_verified => TRUE,
        p_verified_at => v_win_start,
        p_verification_expires_at => v_win_start + INTERVAL '7 days'
    )->>'rule_id')::UUID;

    v_ipm_rule := (llm.register_quota_rule(
        p_provider_id => 'GROQ',
        p_scope_type => 'MODEL',
        p_model_id => v_model_id,
        p_dimension => 'IPM',
        p_unit => 'INPUT_TOKENS',
        p_window_seconds => 60,
        p_reset_strategy => 'FIXED_UTC',
        p_quota_limit => 10000,
        p_max_stale_seconds => 300,
        p_source_evidence => '{"source_type":"SYNTHETIC_TEST","evidence_ref":"044-ipm"}'::jsonb,
        p_is_verified => TRUE,
        p_verified_at => v_win_start,
        p_verification_expires_at => v_win_start + INTERVAL '7 days'
    )->>'rule_id')::UUID;

    v_opm_rule := (llm.register_quota_rule(
        p_provider_id => 'GROQ',
        p_scope_type => 'MODEL',
        p_model_id => v_model_id,
        p_dimension => 'OPM',
        p_unit => 'OUTPUT_TOKENS',
        p_window_seconds => 60,
        p_reset_strategy => 'FIXED_UTC',
        p_quota_limit => 5000,
        p_max_stale_seconds => 300,
        p_source_evidence => '{"source_type":"SYNTHETIC_TEST","evidence_ref":"044-opm"}'::jsonb,
        p_is_verified => TRUE,
        p_verified_at => v_win_start,
        p_verification_expires_at => v_win_start + INTERVAL '7 days'
    )->>'rule_id')::UUID;

    v_tpd_rule := (llm.register_quota_rule(
        p_provider_id => 'GROQ',
        p_scope_type => 'PROJECT',
        p_project_id => p,
        p_dimension => 'TPD',
        p_unit => 'TOTAL_TOKENS',
        p_window_seconds => 86400,
        p_reset_strategy => 'FIXED_UTC',
        p_quota_limit => 10000,
        p_max_stale_seconds => 300,
        p_source_evidence => '{"source_type":"SYNTHETIC_TEST","evidence_ref":"044-tpd"}'::jsonb,
        p_is_verified => TRUE,
        p_verified_at => v_day_start,
        p_verification_expires_at => v_day_start + INTERVAL '7 days'
    )->>'rule_id')::UUID;

    -- Record active windows for first 3 rules with ample headroom
    PERFORM llm.record_quota_window_snapshot(v_rpm_rule, v_win_start, v_win_start + INTERVAL '60 seconds', 30, 0, 'AVAILABLE', v_win_start);
    PERFORM llm.record_quota_window_snapshot(v_ipm_rule, v_win_start, v_win_start + INTERVAL '60 seconds', 10000, 0, 'AVAILABLE', v_win_start);
    PERFORM llm.record_quota_window_snapshot(v_opm_rule, v_win_start, v_win_start + INTERVAL '60 seconds', 5000, 0, 'AVAILABLE', v_win_start);

    -- TEST 03: SDD/SOP policy bands (70-85% COMPLEX_ONLY, 85-95% CRITICAL_ONLY, >=95% SWITCH_OR_DEFER)
    PERFORM llm.record_quota_window_snapshot(v_tpd_rule, v_day_start, v_day_start + INTERVAL '86400 seconds', 10000, 7000, 'AVAILABLE', v_win_start);
    result := llm.reserve_online_inference(v_request_id, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    IF result->>'reason' <> 'QUOTA_BAND_COMPLEX_ONLY' THEN
        RAISE EXCEPTION 'TEST 03 FAILED: expected QUOTA_BAND_COMPLEX_ONLY, got %', result;
    END IF;

    PERFORM llm.record_quota_window_snapshot(v_tpd_rule, v_day_start, v_day_start + INTERVAL '86400 seconds', 10000, 8500, 'AVAILABLE', v_win_start);
    result := llm.reserve_online_inference(v_request_id, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    IF result->>'reason' <> 'QUOTA_BAND_CRITICAL_ONLY' THEN
        RAISE EXCEPTION 'TEST 03 FAILED: expected QUOTA_BAND_CRITICAL_ONLY, got %', result;
    END IF;

    PERFORM llm.record_quota_window_snapshot(v_tpd_rule, v_day_start, v_day_start + INTERVAL '86400 seconds', 10000, 9400, 'AVAILABLE', v_win_start);
    result := llm.reserve_online_inference(v_request_id, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    IF result->>'reason' <> 'QUOTA_BAND_SWITCH_OR_DEFER' THEN
        RAISE EXCEPTION 'TEST 03 FAILED: expected QUOTA_BAND_SWITCH_OR_DEFER, got %', result;
    END IF;
    RAISE NOTICE 'TEST 03 PASSED: Policy bands (COMPLEX_ONLY, CRITICAL_ONLY, SWITCH_OR_DEFER) enforced';

    -- TEST 04: Hard-limit failure on 4th window causes zero partial mutations
    PERFORM llm.record_quota_window_snapshot(v_tpd_rule, v_day_start, v_day_start + INTERVAL '86400 seconds', 10000, 9900, 'AVAILABLE', v_win_start);
    result := llm.reserve_online_inference(v_request_id, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    IF result->>'reason' <> 'QUOTA_INSUFFICIENT' THEN
        RAISE EXCEPTION 'TEST 04 FAILED: expected QUOTA_INSUFFICIENT, got %', result;
    END IF;

    IF EXISTS (SELECT 1 FROM llm.reservations res WHERE res.request_id = v_request_id)
       OR EXISTS (SELECT 1 FROM llm.quota_windows w WHERE w.provider_id = 'GROQ' AND w.reserved_usage <> 0)
       OR EXISTS (SELECT 1 FROM llm.requests r WHERE r.request_id = v_request_id AND (r.status <> 'PENDING' OR r.provider_id IS NOT NULL))
       OR EXISTS (SELECT 1 FROM execution.slots s WHERE s.kind = 'ONLINE' AND s.execution_id IS NOT NULL)
    THEN
        RAISE EXCEPTION 'TEST 04 FAILED: partial mutation detected after quota rejection';
    END IF;
    RAISE NOTICE 'TEST 04 PASSED: Hard-limit rejection left zero partial reservations or slot claims';

    -- Reset TPD observed_usage to 1000 (projected 1192/10000 = 11.92% NORMAL)
    UPDATE llm.quota_windows SET observed_usage = 1000 WHERE rule_id = v_tpd_rule;

    -- TEST 05: All ONLINE slots disabled -> NO_ONLINE_INFERENCE_SLOT with zero partial mutations
    result := llm.reserve_online_inference(v_request_id, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    IF result->>'reason' <> 'NO_ONLINE_INFERENCE_SLOT' THEN
        RAISE EXCEPTION 'TEST 05 FAILED: expected NO_ONLINE_INFERENCE_SLOT, got %', result;
    END IF;

    IF EXISTS (SELECT 1 FROM llm.reservations res WHERE res.request_id = v_request_id)
       OR EXISTS (SELECT 1 FROM llm.quota_windows w WHERE w.provider_id = 'GROQ' AND w.reserved_usage <> 0)
    THEN
        RAISE EXCEPTION 'TEST 05 FAILED: quota modified despite missing ONLINE slot';
    END IF;
    RAISE NOTICE 'TEST 05 PASSED: Missing ONLINE slot rejected with zero partial quota reservations';

    -- Enable one ONLINE slot inside rollback transaction
    UPDATE execution.slots
    SET enabled = TRUE
    WHERE kind = 'ONLINE'
      AND slot_number = 1;

    -- TEST 06: Successful atomic reservation across all 3 scopes, 4 units, and ONLINE slot
    result := llm.reserve_online_inference(v_request_id, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    IF result->>'status' <> 'INFERENCE_RESERVED'
       OR result->>'provider_id' <> 'GROQ'
       OR result->>'policy_band' <> 'NORMAL'
       OR jsonb_array_length(result->'reservations') <> 4 THEN
        RAISE EXCEPTION 'TEST 06 FAILED: unexpected reservation result %', result;
    END IF;

    IF (SELECT reserved_usage FROM llm.quota_windows WHERE rule_id = v_rpm_rule) <> 1
       OR (SELECT reserved_usage FROM llm.quota_windows WHERE rule_id = v_ipm_rule) <> 128
       OR (SELECT reserved_usage FROM llm.quota_windows WHERE rule_id = v_opm_rule) <> 64
       OR (SELECT reserved_usage FROM llm.quota_windows WHERE rule_id = v_tpd_rule) <> 192 THEN
        RAISE EXCEPTION 'TEST 06 FAILED: reserved_usage amounts did not match expected unit math';
    END IF;

    IF (SELECT COUNT(*) FROM llm.reservations res WHERE res.request_id = v_request_id AND res.status = 'RESERVED') <> 4 THEN
        RAISE EXCEPTION 'TEST 06 FAILED: expected 4 RESERVED rows in llm.reservations';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM execution.slots s
        WHERE s.slot_id = result->>'slot_id'
          AND s.kind = 'ONLINE'
          AND s.execution_id = e
          AND s.lease_epoch = epoch
    ) THEN
        RAISE EXCEPTION 'TEST 06 FAILED: ONLINE slot not bound to execution lease';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM llm.requests r
        WHERE r.request_id = v_request_id
          AND r.status = 'RESERVED'
          AND r.provider_id = 'GROQ'
          AND r.model_id = v_model_id
          AND r.estimated_input_tokens = 128
          AND r.worker_id = v_worker_id
    ) THEN
        RAISE EXCEPTION 'TEST 06 FAILED: llm.requests row not updated to RESERVED';
    END IF;
    RAISE NOTICE 'TEST 06 PASSED: Atomic multi-scope, 4-unit quota + ONLINE slot reservation verified';

    -- TEST 07: Duplicate reservation attempt rejected without double-counting
    BEGIN
        PERFORM llm.reserve_online_inference(v_request_id, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM = 'LLM_REQUEST_NOT_ELIGIBLE' THEN
            v_blocked := TRUE;
        ELSE
            RAISE;
        END IF;
    END;

    IF NOT v_blocked OR (SELECT reserved_usage FROM llm.quota_windows WHERE rule_id = v_tpd_rule) <> 192 THEN
        RAISE EXCEPTION 'TEST 07 FAILED: duplicate reservation must fail without double counting';
    END IF;
    RAISE NOTICE 'TEST 07 PASSED: Duplicate reservation rejected with zero double-counting';

    RAISE NOTICE 'ALL 7 ONLINE QUOTA RESERVATION TESTS PASSED';
END;
$$;

ROLLBACK;