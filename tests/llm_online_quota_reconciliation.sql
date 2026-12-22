-- Rollback-only verification for Migration 045:
-- Online quota consumption, pre-send release, 429 handling, reconciliation, and DEFERRED release guard

BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
SET LOCAL client_min_messages = NOTICE;

DO $$
DECLARE
    v_p UUID;
    v_t UUID;
    v_e UUID;
    v_epoch BIGINT;
    v_task_version INTEGER;
    v_correlation UUID;
    v_workflow_id TEXT;
    v_model_id UUID := gen_random_uuid();
    v_model_version TEXT := 'v1-synthetic';
    v_owner_id TEXT;
    v_agent_id TEXT;
    v_worker_id TEXT := 'QUOTA-RECON-WORKER';
    v_input_hash TEXT := repeat('e', 64);
    v_content_hash TEXT := repeat('a', 64);
    v_now TIMESTAMPTZ := clock_timestamp();
    v_win_start TIMESTAMPTZ := v_now - INTERVAL '5 seconds';
    v_day_start TIMESTAMPTZ := v_now - INTERVAL '10 seconds';
    v_rpm_rule UUID;
    v_ipm_rule UUID;
    v_opm_rule UUID;
    v_tpd_rule UUID;
    v_rpm_win UUID;
    v_ipm_win UUID;
    v_opm_win UUID;
    v_tpd_win UUID;
    v_req UUID;
    v_payload JSONB;
    v_res JSONB;
    v_blocked BOOLEAN;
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

    -- TEST 01: Least-privilege grants
    IF has_function_privilege(
        'agency_llm_gateway',
        'llm.reconcile_uncertain_inference_admin(uuid,varchar,text,bigint,bigint,boolean)',
        'EXECUTE'
    ) THEN
        RAISE EXCEPTION 'TEST 01 FAILED: gateway must not execute reconcile_uncertain_inference_admin';
    END IF;

    IF NOT has_function_privilege('agency_llm_gateway', 'llm.begin_online_inference(uuid,text,text)', 'EXECUTE')
        OR NOT has_function_privilege('agency_llm_gateway', 'llm.release_online_reservation_pre_send(uuid,text,text,text)', 'EXECUTE')
        OR NOT has_function_privilege('agency_llm_gateway', 'llm.complete_online_inference(uuid,text,text,text,jsonb,bigint,bigint,bigint)', 'EXECUTE')
        OR NOT has_function_privilege('agency_llm_gateway', 'llm.mark_online_inference_reconciling(uuid,text,text)', 'EXECUTE')
        OR NOT has_function_privilege('agency_llm_gateway', 'llm.record_provider_rate_limit_429(uuid,text,uuid,integer,timestamptz,boolean)', 'EXECUTE')
    THEN
        RAISE EXCEPTION 'TEST 01 FAILED: missing gateway EXECUTE grants from Migration 045';
    END IF;
    RAISE NOTICE 'TEST 01 PASSED: Least-privilege reconciliation grants verified';

    -- Enable synthetic online controls inside rollback transaction only
    UPDATE execution.dispatch_control SET enabled = TRUE WHERE singleton;
    UPDATE llm.gateway_control SET enabled = TRUE, online_enabled = TRUE WHERE singleton;
    UPDATE execution.slots SET enabled = TRUE WHERE kind = 'ONLINE' AND slot_number = 1;

    UPDATE llm.providers
    SET base_url = 'https://synthetic.groq.example/openai/v1',
        privacy_verified = TRUE,
        free_eligibility_verified = TRUE,
        is_enabled = TRUE,
        privacy_policy = '{"external_processing_allowed": true}'::jsonb,
        free_policy = '{"no_automatic_paid_usage": true}'::jsonb
    WHERE provider_id = 'GROQ';

    SELECT n8n_workflow_id
    INTO v_workflow_id
    FROM agents.workflows
    WHERE workflow_code = 'WF-01' AND is_enabled;

    INSERT INTO llm.models (
        model_id, provider_id, model_name, model_version,
        capabilities, configuration, benchmark_results,
        stable_version, context_limit, output_limit, status
    ) VALUES (
        v_model_id, 'GROQ', 'synthetic-online-recon', v_model_version,
        '{"completion": true, "task_classes": ["CLASSIFICATION", "CODING"]}'::jsonb,
        '{"local_only": false, "test_only": true}'::jsonb,
        '{}'::jsonb,
        TRUE, 8192, 5000, 'ACTIVE'
    );

    INSERT INTO projects.projects(name)
    VALUES ('Rollback Online Quota Reconciliation Test')
    RETURNING project_id INTO v_p;

    -- Register 4 verified rules (account, model input, model output, project total)
    v_rpm_rule := (llm.register_quota_rule(
        'GROQ', 'PROVIDER_ACCOUNT', 'RPM', 'REQUESTS', 60, 'FIXED_UTC', 30, 300,
        '{"source_type":"SYNTHETIC_TEST","evidence_ref":"045-rpm"}'::jsonb,
        NULL, NULL, TRUE, TRUE, v_win_start, v_win_start + INTERVAL '7 days'
    )->>'rule_id')::UUID;

    v_ipm_rule := (llm.register_quota_rule(
        'GROQ', 'MODEL', 'IPM', 'INPUT_TOKENS', 60, 'FIXED_UTC', 10000, 300,
        '{"source_type":"SYNTHETIC_TEST","evidence_ref":"045-ipm"}'::jsonb,
        v_model_id, NULL, TRUE, TRUE, v_win_start, v_win_start + INTERVAL '7 days'
    )->>'rule_id')::UUID;

    v_opm_rule := (llm.register_quota_rule(
        'GROQ', 'MODEL', 'OPM', 'OUTPUT_TOKENS', 60, 'FIXED_UTC', 5000, 300,
        '{"source_type":"SYNTHETIC_TEST","evidence_ref":"045-opm"}'::jsonb,
        v_model_id, NULL, TRUE, TRUE, v_win_start, v_win_start + INTERVAL '7 days'
    )->>'rule_id')::UUID;

    v_tpd_rule := (llm.register_quota_rule(
        'GROQ', 'PROJECT', 'TPD', 'TOTAL_TOKENS', 86400, 'FIXED_UTC', 10000, 300,
        '{"source_type":"SYNTHETIC_TEST","evidence_ref":"045-tpd"}'::jsonb,
        NULL, v_p, TRUE, TRUE, v_day_start, v_day_start + INTERVAL '7 days'
    )->>'rule_id')::UUID;

    v_rpm_win := (llm.record_quota_window_snapshot(v_rpm_rule, v_win_start, v_win_start + INTERVAL '60 seconds', 30, 0, 'AVAILABLE', v_win_start)->>'window_id')::UUID;
    v_ipm_win := (llm.record_quota_window_snapshot(v_ipm_rule, v_win_start, v_win_start + INTERVAL '60 seconds', 10000, 0, 'AVAILABLE', v_win_start)->>'window_id')::UUID;
    v_opm_win := (llm.record_quota_window_snapshot(v_opm_rule, v_win_start, v_win_start + INTERVAL '60 seconds', 5000, 0, 'AVAILABLE', v_win_start)->>'window_id')::UUID;
    v_tpd_win := (llm.record_quota_window_snapshot(v_tpd_rule, v_day_start, v_day_start + INTERVAL '86400 seconds', 10000, 0, 'AVAILABLE', v_win_start)->>'window_id')::UUID;

    -- Helper execution #1
    v_owner_id := 'RECON-OWN1-' || gen_random_uuid()::TEXT;
    v_agent_id := 'RECON-AGT1-' || gen_random_uuid()::TEXT;
    INSERT INTO tasks.tasks(project_id, title, instruction, assigned_role_code)
    VALUES (v_p, 'Recon Test Task 1', 'AGENCY_LLM_GATEWAY_SMOKE_TEST', 'PM')
    RETURNING task_id, correlation_id INTO v_t, v_correlation;
    UPDATE tasks.tasks SET status = 'PENDING' WHERE task_id = v_t;
    UPDATE tasks.tasks SET eligible_since = clock_timestamp() WHERE task_id = v_t RETURNING version INTO v_task_version;
    v_res := execution.reserve_agent_attempt(v_p, v_t, v_task_version, 'WF-00:' || v_owner_id, ARRAY['PROJECT:' || v_p::TEXT]);
    v_e := (v_res->>'execution_id')::UUID;
    v_epoch := (v_res->>'lease_epoch')::BIGINT;
    PERFORM execution.prepare_task_assignment(v_e, v_epoch, v_owner_id);
    INSERT INTO execution.agent_starts(execution_id, lease_epoch, workflow_code, workflow_id, agent_execution_id, database_role)
    VALUES (v_e, v_epoch, 'WF-01', v_workflow_id, v_agent_id, 'agency_agent_wf01');
    UPDATE tasks.tasks SET status = 'IN_PROGRESS' WHERE task_id = v_t;

    -- TEST 02: Pre-send release restores reserved quota and frees ONLINE slot
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p, 'task_id', v_t,
        'execution_id', v_e, 'lease_epoch', v_epoch, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_correlation, 'idempotency_key', 'recon:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agent_id);
    v_res := llm.reserve_online_inference(v_req, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    IF v_res->>'status' <> 'INFERENCE_RESERVED' THEN
        RAISE EXCEPTION 'TEST 02 FAILED: reservation failed: %', v_res;
    END IF;

    v_blocked := FALSE;
    BEGIN
        PERFORM llm.release_online_reservation_pre_send(v_req, v_worker_id, v_input_hash, 'BOGUS_REASON');
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM = 'INVALID_PRE_SEND_RELEASE_REASON' THEN v_blocked := TRUE; ELSE RAISE; END IF;
    END;
    IF NOT v_blocked THEN
        RAISE EXCEPTION 'TEST 02 FAILED: bogus reason was not rejected';
    END IF;

    v_res := llm.release_online_reservation_pre_send(v_req, v_worker_id, v_input_hash, 'PRE_SEND_CANCELLED');
    IF v_res->>'status' <> 'RESERVATIONS_RELEASED'
       OR (v_res->>'released_reservations')::INTEGER <> 4
       OR (v_res->'inference_slot_released') IS DISTINCT FROM 'true'::jsonb
       OR EXISTS (SELECT 1 FROM llm.quota_windows w WHERE w.provider_id = 'GROQ' AND w.reserved_usage <> 0)
       OR EXISTS (SELECT 1 FROM llm.reservations res WHERE res.request_id = v_req AND (res.status <> 'RELEASED' OR res.reconciled_amount <> 0))
       OR EXISTS (SELECT 1 FROM execution.slots s WHERE s.kind = 'ONLINE' AND s.execution_id IS NOT NULL)
       OR (SELECT status FROM llm.requests r WHERE r.request_id = v_req) <> 'CANCELLED'
    THEN
        RAISE EXCEPTION 'TEST 02 FAILED: pre-send release state mismatch: %', v_res;
    END IF;
    RAISE NOTICE 'TEST 02 PASSED: Pre-send release restored quota, slot, and cancelled request';

    -- TEST 03: Begin blocks pre-send release; completion returns unused capacity
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p, 'task_id', v_t,
        'execution_id', v_e, 'lease_epoch', v_epoch, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_correlation, 'idempotency_key', 'recon:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agent_id);
    PERFORM llm.reserve_online_inference(v_req, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);

    v_blocked := FALSE;
    BEGIN
        PERFORM llm.begin_online_inference(v_req, v_worker_id, repeat('f', 64));
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM = 'INFERENCE_START_NOT_AUTHORIZED' THEN v_blocked := TRUE; ELSE RAISE; END IF;
    END;
    IF NOT v_blocked THEN
        RAISE EXCEPTION 'TEST 03 FAILED: wrong hash allowed begin_online_inference';
    END IF;

    v_res := llm.begin_online_inference(v_req, v_worker_id, v_input_hash);
    IF v_res->>'status' <> 'INFERENCE_STARTED' THEN
        RAISE EXCEPTION 'TEST 03 FAILED: begin failed: %', v_res;
    END IF;

    v_blocked := FALSE;
    BEGIN
        PERFORM llm.release_online_reservation_pre_send(v_req, v_worker_id, v_input_hash, 'PRE_SEND_CANCELLED');
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM = 'PRE_SEND_RELEASE_NOT_ALLOWED' THEN v_blocked := TRUE; ELSE RAISE; END IF;
    END;
    IF NOT v_blocked THEN
        RAISE EXCEPTION 'TEST 03 FAILED: pre-send release allowed after inference started';
    END IF;

    v_res := llm.complete_online_inference(
        v_req, v_worker_id, v_input_hash, v_model_version,
        jsonb_build_object(
            'artifact_id', v_req, 'project_id', v_p,
            'relative_path', 'artifacts/' || v_req || '.bin',
            'content_hash', v_content_hash, 'file_size_bytes', 42
        ),
        80, 20, 250
    );
    IF v_res->>'status' <> 'INFERENCE_COMPLETED'
       OR (v_res->'over_estimate') IS DISTINCT FROM 'false'::jsonb
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_rpm_win) <> 1
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_ipm_win) <> 80
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_opm_win) <> 20
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_tpd_win) <> 100
       OR EXISTS (SELECT 1 FROM llm.quota_windows w WHERE w.provider_id = 'GROQ' AND w.reserved_usage <> 0)
       OR (SELECT COUNT(*) FROM llm.reservations res WHERE res.request_id = v_req AND res.status = 'CONSUMED') <> 4
       OR EXISTS (SELECT 1 FROM execution.slots s WHERE s.kind = 'ONLINE' AND s.execution_id IS NOT NULL)
       OR NOT EXISTS (SELECT 1 FROM observability.inference_metrics m WHERE m.request_id = v_req AND m.input_tokens = 80 AND m.output_tokens = 20)
    THEN
        RAISE EXCEPTION 'TEST 03 FAILED: completion reconciliation mismatch: %', v_res;
    END IF;
    RAISE NOTICE 'TEST 03 PASSED: Start guard, actual usage consumption, and unused capacity return verified';

    -- TEST 04: Over-estimate usage charges actuals, flags over_estimate, and exhausts reached window
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p, 'task_id', v_t,
        'execution_id', v_e, 'lease_epoch', v_epoch, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_correlation, 'idempotency_key', 'recon:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agent_id);
    PERFORM llm.reserve_online_inference(v_req, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    PERFORM llm.begin_online_inference(v_req, v_worker_id, v_input_hash);

    v_res := llm.complete_online_inference(
        v_req, v_worker_id, v_input_hash, v_model_version,
        jsonb_build_object(
            'artifact_id', v_req, 'project_id', v_p,
            'relative_path', 'artifacts/' || v_req || '.bin',
            'content_hash', v_content_hash, 'file_size_bytes', 99
        ),
        150, 4980, 310
    );
    IF (v_res->'over_estimate') IS DISTINCT FROM 'true'::jsonb
       OR (SELECT status FROM llm.quota_windows WHERE window_id = v_opm_win) <> 'EXHAUSTED'
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_opm_win) <> 5000
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_ipm_win) <> 230
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_tpd_win) <> 5230
       OR (SELECT resource_metrics->>'usage_over_estimate' FROM observability.inference_metrics m WHERE m.request_id = v_req) <> 'true'
    THEN
        RAISE EXCEPTION 'TEST 04 FAILED: over-estimate/exhaustion mismatch: %', v_res;
    END IF;
    RAISE NOTICE 'TEST 04 PASSED: Over-estimate usage charged, flagged, and reached window marked EXHAUSTED';

    -- Reset OPM/RPM for 429 tests
    UPDATE llm.quota_windows SET status = 'AVAILABLE', observed_usage = 0, refreshed_at = clock_timestamp()
    WHERE window_id IN (v_rpm_win, v_opm_win);

    -- TEST 05: HTTP 429 handling (unreserved window rejected, confirmed-unconsumed release, uncertain retain + admin release)
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p, 'task_id', v_t,
        'execution_id', v_e, 'lease_epoch', v_epoch, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_correlation, 'idempotency_key', 'recon:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agent_id);
    PERFORM llm.reserve_online_inference(v_req, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);

    v_blocked := FALSE;
    BEGIN
        PERFORM llm.record_provider_rate_limit_429(v_req, v_worker_id, gen_random_uuid(), 60, NULL, TRUE);
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM = 'RATE_LIMIT_WINDOW_NOT_RESERVED_BY_REQUEST' THEN v_blocked := TRUE; ELSE RAISE; END IF;
    END;
    IF NOT v_blocked THEN
        RAISE EXCEPTION 'TEST 05 FAILED: unreserved window 429 accepted';
    END IF;

    v_res := llm.record_provider_rate_limit_429(v_req, v_worker_id, v_rpm_win, 120, NULL, TRUE);
    IF v_res->>'status' <> 'RATE_LIMITED_RELEASED'
       OR (v_res->'resources_released') IS DISTINCT FROM 'true'::jsonb
       OR (SELECT status FROM llm.quota_windows WHERE window_id = v_rpm_win) <> 'EXHAUSTED'
       OR EXISTS (SELECT 1 FROM llm.quota_windows w WHERE w.provider_id = 'GROQ' AND w.reserved_usage <> 0)
       OR (SELECT status FROM llm.requests r WHERE r.request_id = v_req) <> 'FAILED'
    THEN
        RAISE EXCEPTION 'TEST 05a FAILED: confirmed-unconsumed 429 mismatch: %', v_res;
    END IF;

    UPDATE llm.quota_windows SET status = 'AVAILABLE', observed_usage = 0, refreshed_at = clock_timestamp()
    WHERE window_id = v_rpm_win;

    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p, 'task_id', v_t,
        'execution_id', v_e, 'lease_epoch', v_epoch, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_correlation, 'idempotency_key', 'recon:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agent_id);
    PERFORM llm.reserve_online_inference(v_req, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    PERFORM llm.begin_online_inference(v_req, v_worker_id, v_input_hash);

    v_res := llm.record_provider_rate_limit_429(v_req, v_worker_id, v_rpm_win, 90, NULL, FALSE);
    IF v_res->>'status' <> 'RATE_LIMITED_RECONCILING'
       OR (v_res->'resources_released') IS DISTINCT FROM 'false'::jsonb
       OR (SELECT reserved_usage FROM llm.quota_windows WHERE window_id = v_rpm_win) <> 1
       OR (SELECT state FROM execution.leases WHERE execution_id = v_e AND lease_epoch = v_epoch) <> 'RECONCILING'
    THEN
        RAISE EXCEPTION 'TEST 05b FAILED: uncertain 429 did not hold quota/lease: %', v_res;
    END IF;

    v_res := llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_NOT_SENT', 'provider-log-429-none');
    IF v_res->>'status' <> 'INFERENCE_RECONCILED'
       OR (v_res->>'reconciled_reservations')::INTEGER <> 4
       OR (v_res->'inference_slot_released') IS DISTINCT FROM 'true'::jsonb
       OR EXISTS (SELECT 1 FROM llm.quota_windows w WHERE w.provider_id = 'GROQ' AND w.reserved_usage <> 0)
       OR NOT EXISTS (
           SELECT 1 FROM observability.errors err
           WHERE err.execution_id = v_e AND err.evidence->>'request_id' = v_req::TEXT AND err.resolved_at IS NOT NULL
       )
    THEN
        RAISE EXCEPTION 'TEST 05c FAILED: admin CONFIRMED_NOT_SENT mismatch: %', v_res;
    END IF;

    -- Verify lease #1 can now release cleanly
    UPDATE tasks.tasks SET status = 'FAILED' WHERE task_id = v_t;
    INSERT INTO execution.release_evidence(execution_id, lease_epoch, stopped_at, effects_reconciled, evidence_ref, verified_by, verified_at)
    VALUES (v_e, v_epoch, clock_timestamp(), TRUE, 'test-05-reconciled', 'agency_user', clock_timestamp());
    PERFORM execution.release_verified_attempt(v_e, v_epoch);
    RAISE NOTICE 'TEST 05 PASSED: HTTP 429 release/retain paths and admin CONFIRMED_NOT_SENT verified';

    -- Helper execution #2: TEST 06 (uncertain timeout -> idempotent -> block premature expiry -> CONFIRMED_CONSUMED)
    UPDATE llm.quota_windows SET status = 'AVAILABLE', observed_usage = 0, refreshed_at = clock_timestamp()
    WHERE window_id = v_rpm_win;

    v_owner_id := 'RECON-OWN2-' || gen_random_uuid()::TEXT;
    v_agent_id := 'RECON-AGT2-' || gen_random_uuid()::TEXT;
    INSERT INTO tasks.tasks(project_id, title, instruction, assigned_role_code)
    VALUES (v_p, 'Recon Test Task 2', 'AGENCY_LLM_GATEWAY_SMOKE_TEST', 'PM')
    RETURNING task_id, correlation_id INTO v_t, v_correlation;
    UPDATE tasks.tasks SET status = 'PENDING' WHERE task_id = v_t;
    UPDATE tasks.tasks SET eligible_since = clock_timestamp() WHERE task_id = v_t RETURNING version INTO v_task_version;
    v_res := execution.reserve_agent_attempt(v_p, v_t, v_task_version, 'WF-00:' || v_owner_id, ARRAY['PROJECT:' || v_p::TEXT]);
    v_e := (v_res->>'execution_id')::UUID;
    v_epoch := (v_res->>'lease_epoch')::BIGINT;
    PERFORM execution.prepare_task_assignment(v_e, v_epoch, v_owner_id);
    INSERT INTO execution.agent_starts(execution_id, lease_epoch, workflow_code, workflow_id, agent_execution_id, database_role)
    VALUES (v_e, v_epoch, 'WF-01', v_workflow_id, v_agent_id, 'agency_agent_wf01');
    UPDATE tasks.tasks SET status = 'IN_PROGRESS' WHERE task_id = v_t;

    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p, 'task_id', v_t,
        'execution_id', v_e, 'lease_epoch', v_epoch, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_correlation, 'idempotency_key', 'recon:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agent_id);
    PERFORM llm.reserve_online_inference(v_req, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    PERFORM llm.begin_online_inference(v_req, v_worker_id, v_input_hash);

    v_res := llm.mark_online_inference_reconciling(v_req, v_worker_id, 'INFERENCE_TIMEOUT');
    IF v_res->>'status' <> 'INFERENCE_RECONCILING'
       OR (v_res->>'held_reservations')::INTEGER <> 4
       OR (v_res->'resources_released') IS DISTINCT FROM 'false'::jsonb
    THEN
        RAISE EXCEPTION 'TEST 06a FAILED: mark reconciling mismatch: %', v_res;
    END IF;

    v_res := llm.mark_online_inference_reconciling(v_req, v_worker_id, 'INFERENCE_TIMEOUT');
    IF v_res->>'status' <> 'ALREADY_RECONCILING' THEN
        RAISE EXCEPTION 'TEST 06b FAILED: mark reconciling not idempotent: %', v_res;
    END IF;

    v_blocked := FALSE;
    BEGIN
        PERFORM llm.reconcile_uncertain_inference_admin(v_req, 'WINDOW_EXPIRED_ASSUME_CONSUMED', 'too-early-check');
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM = 'QUOTA_WINDOW_NOT_YET_EXPIRED' THEN v_blocked := TRUE; ELSE RAISE; END IF;
    END;
    IF NOT v_blocked THEN
        RAISE EXCEPTION 'TEST 06c FAILED: premature window-expiry settlement allowed';
    END IF;

    v_res := llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_CONSUMED', 'provider-usage-006', 110, 40, TRUE);
    IF (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_rpm_win) <> 1
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_ipm_win) <> 340
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_opm_win) <> 40
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_tpd_win) <> 5380
       OR EXISTS (SELECT 1 FROM llm.quota_windows w WHERE w.provider_id = 'GROQ' AND w.reserved_usage <> 0)
       OR (SELECT status FROM llm.requests r WHERE r.request_id = v_req) <> 'FAILED'
    THEN
        RAISE EXCEPTION 'TEST 06d FAILED: admin CONFIRMED_CONSUMED mismatch: %', v_res;
    END IF;

    UPDATE tasks.tasks SET status = 'FAILED' WHERE task_id = v_t;
    INSERT INTO execution.release_evidence(execution_id, lease_epoch, stopped_at, effects_reconciled, evidence_ref, verified_by, verified_at)
    VALUES (v_e, v_epoch, clock_timestamp(), TRUE, 'test-06-reconciled', 'agency_user', clock_timestamp());
    PERFORM execution.release_verified_attempt(v_e, v_epoch);
    RAISE NOTICE 'TEST 06 PASSED: Idempotent uncertain mark, premature expiry block, and CONFIRMED_CONSUMED verified';

    -- Helper execution #3: TEST 07 (WINDOW_EXPIRED_ASSUME_CONSUMED after window end)
    v_owner_id := 'RECON-OWN3-' || gen_random_uuid()::TEXT;
    v_agent_id := 'RECON-AGT3-' || gen_random_uuid()::TEXT;
    INSERT INTO tasks.tasks(project_id, title, instruction, assigned_role_code)
    VALUES (v_p, 'Recon Test Task 3', 'AGENCY_LLM_GATEWAY_SMOKE_TEST', 'PM')
    RETURNING task_id, correlation_id INTO v_t, v_correlation;
    UPDATE tasks.tasks SET status = 'PENDING' WHERE task_id = v_t;
    UPDATE tasks.tasks SET eligible_since = clock_timestamp() WHERE task_id = v_t RETURNING version INTO v_task_version;
    v_res := execution.reserve_agent_attempt(v_p, v_t, v_task_version, 'WF-00:' || v_owner_id, ARRAY['PROJECT:' || v_p::TEXT]);
    v_e := (v_res->>'execution_id')::UUID;
    v_epoch := (v_res->>'lease_epoch')::BIGINT;
    PERFORM execution.prepare_task_assignment(v_e, v_epoch, v_owner_id);
    INSERT INTO execution.agent_starts(execution_id, lease_epoch, workflow_code, workflow_id, agent_execution_id, database_role)
    VALUES (v_e, v_epoch, 'WF-01', v_workflow_id, v_agent_id, 'agency_agent_wf01');
    UPDATE tasks.tasks SET status = 'IN_PROGRESS' WHERE task_id = v_t;

    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p, 'task_id', v_t,
        'execution_id', v_e, 'lease_epoch', v_epoch, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_correlation, 'idempotency_key', 'recon:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agent_id);
    PERFORM llm.reserve_online_inference(v_req, v_worker_id, 'GROQ', v_model_id, 128, v_input_hash);
    PERFORM llm.begin_online_inference(v_req, v_worker_id, v_input_hash);
    PERFORM llm.mark_online_inference_reconciling(v_req, v_worker_id, 'INFERENCE_COMPLETION_UNCERTAIN');

    UPDATE llm.quota_windows
    SET window_start = clock_timestamp() - INTERVAL '61 seconds',
        window_end = clock_timestamp() - INTERVAL '1 second'
    WHERE window_id IN (v_rpm_win, v_ipm_win, v_opm_win);

    UPDATE llm.quota_windows
    SET window_start = clock_timestamp() - INTERVAL '86401 seconds',
        window_end = clock_timestamp() - INTERVAL '1 second'
    WHERE window_id = v_tpd_win;

    v_res := llm.reconcile_uncertain_inference_admin(v_req, 'WINDOW_EXPIRED_ASSUME_CONSUMED', 'window-ended-007');
    IF (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_rpm_win) <> 2
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_ipm_win) <> 468
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_opm_win) <> 104
       OR (SELECT observed_usage FROM llm.quota_windows WHERE window_id = v_tpd_win) <> 5572
       OR EXISTS (SELECT 1 FROM llm.quota_windows w WHERE w.provider_id = 'GROQ' AND w.reserved_usage <> 0)
       OR (SELECT COUNT(*) FROM llm.reservations res WHERE res.request_id = v_req AND res.status = 'CONSUMED') <> 4
    THEN
        RAISE EXCEPTION 'TEST 07 FAILED: WINDOW_EXPIRED_ASSUME_CONSUMED mismatch: %', v_res;
    END IF;

    UPDATE tasks.tasks SET status = 'FAILED' WHERE task_id = v_t;
    INSERT INTO execution.release_evidence(execution_id, lease_epoch, stopped_at, effects_reconciled, evidence_ref, verified_by, verified_at)
    VALUES (v_e, v_epoch, clock_timestamp(), TRUE, 'test-07-reconciled', 'agency_user', clock_timestamp());
    PERFORM execution.release_verified_attempt(v_e, v_epoch);
    RAISE NOTICE 'TEST 07 PASSED: WINDOW_EXPIRED_ASSUME_CONSUMED settled full reserved amounts and released lease';

    -- Helper execution #4: TEST 08 (DEFERRED LLM request blocks execution.release_verified_attempt)
    v_owner_id := 'RECON-OWN4-' || gen_random_uuid()::TEXT;
    v_agent_id := 'RECON-AGT4-' || gen_random_uuid()::TEXT;
    INSERT INTO tasks.tasks(project_id, title, instruction, assigned_role_code)
    VALUES (v_p, 'Recon Test Task 4', 'AGENCY_LLM_GATEWAY_SMOKE_TEST', 'PM')
    RETURNING task_id, correlation_id INTO v_t, v_correlation;
    UPDATE tasks.tasks SET status = 'PENDING' WHERE task_id = v_t;
    UPDATE tasks.tasks SET eligible_since = clock_timestamp() WHERE task_id = v_t RETURNING version INTO v_task_version;
    v_res := execution.reserve_agent_attempt(v_p, v_t, v_task_version, 'WF-00:' || v_owner_id, ARRAY['PROJECT:' || v_p::TEXT]);
    v_e := (v_res->>'execution_id')::UUID;
    v_epoch := (v_res->>'lease_epoch')::BIGINT;
    PERFORM execution.prepare_task_assignment(v_e, v_epoch, v_owner_id);
    INSERT INTO execution.agent_starts(execution_id, lease_epoch, workflow_code, workflow_id, agent_execution_id, database_role)
    VALUES (v_e, v_epoch, 'WF-01', v_workflow_id, v_agent_id, 'agency_agent_wf01');
    UPDATE tasks.tasks SET status = 'IN_PROGRESS' WHERE task_id = v_t;

    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p, 'task_id', v_t,
        'execution_id', v_e, 'lease_epoch', v_epoch, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_correlation, 'idempotency_key', 'recon:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agent_id);
    UPDATE llm.requests
    SET status = 'DEFERRED',
        error_code = 'NO_ELIGIBLE_ONLINE_MODEL',
        next_eligible_at = clock_timestamp() + INTERVAL '30 seconds'
    WHERE request_id = v_req;

    UPDATE execution.leases SET state = 'STOPPING' WHERE execution_id = v_e AND lease_epoch = v_epoch;
    UPDATE tasks.tasks SET status = 'FAILED' WHERE task_id = v_t;
    INSERT INTO execution.release_evidence(execution_id, lease_epoch, stopped_at, effects_reconciled, evidence_ref, verified_by, verified_at)
    VALUES (v_e, v_epoch, clock_timestamp(), TRUE, 'test-08-deferred-check', 'agency_user', clock_timestamp());

    v_blocked := FALSE;
    BEGIN
        PERFORM execution.release_verified_attempt(v_e, v_epoch);
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM = 'UNRESOLVED_LLM_REQUESTS' THEN v_blocked := TRUE; ELSE RAISE; END IF;
    END;
    IF NOT v_blocked THEN
        RAISE EXCEPTION 'TEST 08 FAILED: DEFERRED LLM request did not block lease release';
    END IF;

    PERFORM llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_NOT_SENT', 'cancel-deferred-008');
    PERFORM execution.release_verified_attempt(v_e, v_epoch);
    RAISE NOTICE 'TEST 08 PASSED: DEFERRED request blocked release until admin reconciliation cleared it';

    RAISE NOTICE 'ALL 8 ONLINE QUOTA RECONCILIATION TESTS PASSED';
END;
$$;

ROLLBACK;