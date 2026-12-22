-- Rollback-only verification for Migration 046:
-- Policy-aware model routing, fallback selection, and circuit breakers

BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
SET LOCAL client_min_messages = NOTICE;

DO $$
DECLARE
    v_workflow_id TEXT;
    v_groq_model UUID := gen_random_uuid();
    v_gemini_model UUID := gen_random_uuid();
    v_now TIMESTAMPTZ := clock_timestamp();
    v_win_start TIMESTAMPTZ := v_now - INTERVAL '5 seconds';
    v_groq_rpm_rule UUID;
    v_gemini_rpm_rule UUID;
    v_groq_rpm_win UUID;
    v_gemini_rpm_win UUID;
    v_worker_id TEXT := 'ROUTE-TEST-WORKER';
    v_input_hash TEXT := repeat('f', 64);

    -- Execution 0 (default & expired policy tests)
    v_p0 UUID; v_t0 UUID; v_e0 UUID; v_ep0 BIGINT; v_ver0 INTEGER; v_cor0 UUID; v_own0 TEXT; v_agt0 TEXT;
    -- Execution 1 (ONLINE_FIRST, fallback, role filter, deferral, circuit probe owner)
    v_p1 UUID; v_t1 UUID; v_e1 UUID; v_ep1 BIGINT; v_ver1 INTEGER; v_cor1 UUID; v_own1 TEXT; v_agt1 TEXT;
    -- Execution 2 (concurrent HALF_OPEN probe + uncertain barrier)
    v_p2 UUID; v_t2 UUID; v_e2 UUID; v_ep2 BIGINT; v_ver2 INTEGER; v_cor2 UUID; v_own2 TEXT; v_agt2 TEXT;

    v_req UUID;
    v_req_probe UUID;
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
        'llm.register_routing_policy(uuid,varchar,boolean,varchar,varchar[],text,timestamptz,timestamptz,uuid,boolean)',
        'EXECUTE'
    ) THEN
        RAISE EXCEPTION 'TEST 01 FAILED: gateway must not execute register_routing_policy';
    END IF;

    IF NOT has_function_privilege('agency_llm_gateway', 'llm.record_circuit_outcome(uuid,text,boolean,text,boolean)', 'EXECUTE')
        OR NOT has_function_privilege('agency_llm_gateway', 'llm.select_and_reserve_route(uuid,text,integer,text)', 'EXECUTE')
    THEN
        RAISE EXCEPTION 'TEST 01 FAILED: missing gateway EXECUTE grants from Migration 046';
    END IF;
    RAISE NOTICE 'TEST 01 PASSED: Least-privilege routing and circuit breaker grants verified';

    -- Enable synthetic controls and slots inside rollback transaction only
    UPDATE execution.dispatch_control SET enabled = TRUE WHERE singleton;
    UPDATE llm.gateway_control SET enabled = TRUE, online_enabled = TRUE WHERE singleton;
    UPDATE execution.slots SET enabled = TRUE WHERE kind = 'AGENT' AND slot_number IN (1, 2, 3);
    UPDATE execution.slots SET enabled = TRUE WHERE kind = 'ONLINE' AND slot_number IN (1, 2);

    UPDATE llm.providers
    SET is_enabled = TRUE, privacy_verified = TRUE
    WHERE provider_id = 'OLLAMA';

    UPDATE llm.models
    SET status = 'ACTIVE',
        capabilities = capabilities || '{"task_classes":["CLASSIFICATION"]}'::jsonb
    WHERE provider_id = 'OLLAMA';

    UPDATE llm.providers
    SET base_url = 'https://synthetic.groq.example/openai/v1',
        privacy_verified = TRUE, free_eligibility_verified = TRUE, is_enabled = TRUE,
        privacy_policy = '{"external_processing_allowed": true}'::jsonb,
        free_policy = '{"no_automatic_paid_usage": true}'::jsonb
    WHERE provider_id = 'GROQ';

    UPDATE llm.providers
    SET base_url = 'https://synthetic.gemini.example/v1',
        privacy_verified = TRUE, free_eligibility_verified = TRUE, is_enabled = TRUE,
        privacy_policy = '{"external_processing_allowed": true}'::jsonb,
        free_policy = '{"no_automatic_paid_usage": true}'::jsonb
    WHERE provider_id = 'GEMINI';

    INSERT INTO llm.models (
        model_id, provider_id, model_name, model_version,
        capabilities, configuration, benchmark_results,
        stable_version, context_limit, output_limit, status
    ) VALUES
    (
        v_groq_model, 'GROQ', 'synthetic-groq-router', 'v1-synthetic',
        '{"completion": true, "task_classes": ["CLASSIFICATION"], "roles": ["PM"]}'::jsonb,
        '{"local_only": false, "test_only": true}'::jsonb,
        '{"score": 90}'::jsonb,
        TRUE, 4096, 1024, 'ACTIVE'
    ),
    (
        v_gemini_model, 'GEMINI', 'synthetic-gemini-router', 'v1-synthetic',
        '{"completion": true, "task_classes": ["CLASSIFICATION"], "roles": ["PM"]}'::jsonb,
        '{"local_only": false, "test_only": true}'::jsonb,
        '{"score": 85}'::jsonb,
        TRUE, 4096, 1024, 'ACTIVE'
    );

    -- Register account-level RPM quota rules & fresh active windows for GROQ and GEMINI
    v_groq_rpm_rule := (llm.register_quota_rule(
        'GROQ', 'PROVIDER_ACCOUNT', 'RPM', 'REQUESTS', 60, 'FIXED_UTC', 30, 300,
        '{"source_type":"SYNTHETIC_TEST","evidence_ref":"046-groq-rpm"}'::jsonb,
        NULL, NULL, TRUE, TRUE, v_win_start, v_win_start + INTERVAL '7 days'
    )->>'rule_id')::UUID;

    v_gemini_rpm_rule := (llm.register_quota_rule(
        'GEMINI', 'PROVIDER_ACCOUNT', 'RPM', 'REQUESTS', 60, 'FIXED_UTC', 30, 300,
        '{"source_type":"SYNTHETIC_TEST","evidence_ref":"046-gemini-rpm"}'::jsonb,
        NULL, NULL, TRUE, TRUE, v_win_start, v_win_start + INTERVAL '7 days'
    )->>'rule_id')::UUID;

    v_groq_rpm_win := (llm.record_quota_window_snapshot(v_groq_rpm_rule, v_win_start, v_win_start + INTERVAL '60 seconds', 30, 0, 'AVAILABLE', v_win_start)->>'window_id')::UUID;
    v_gemini_rpm_win := (llm.record_quota_window_snapshot(v_gemini_rpm_rule, v_win_start, v_win_start + INTERVAL '60 seconds', 30, 0, 'AVAILABLE', v_win_start)->>'window_id')::UUID;

    SELECT n8n_workflow_id INTO v_workflow_id FROM agents.workflows WHERE workflow_code = 'WF-01' AND is_enabled;

    -- Prepare Execution 0 (no routing policy initially)
    v_own0 := 'RTE-OWN0-' || gen_random_uuid()::TEXT;
    v_agt0 := 'RTE-AGT0-' || gen_random_uuid()::TEXT;
    INSERT INTO projects.projects(name) VALUES ('Rollback Route Test 0') RETURNING project_id INTO v_p0;
    INSERT INTO tasks.tasks(project_id, title, instruction, assigned_role_code)
    VALUES (v_p0, 'Route Test Task 0', 'AGENCY_LLM_GATEWAY_SMOKE_TEST', 'PM')
    RETURNING task_id, correlation_id INTO v_t0, v_cor0;
    UPDATE tasks.tasks SET status = 'PENDING' WHERE task_id = v_t0;
    UPDATE tasks.tasks SET eligible_since = clock_timestamp() WHERE task_id = v_t0 RETURNING version INTO v_ver0;
    v_res := execution.reserve_agent_attempt(v_p0, v_t0, v_ver0, 'WF-00:' || v_own0, ARRAY['PROJECT:' || v_p0::TEXT]);
    v_e0 := (v_res->>'execution_id')::UUID; v_ep0 := (v_res->>'lease_epoch')::BIGINT;
    PERFORM execution.prepare_task_assignment(v_e0, v_ep0, v_own0);
    INSERT INTO execution.agent_starts(execution_id, lease_epoch, workflow_code, workflow_id, agent_execution_id, database_role)
    VALUES (v_e0, v_ep0, 'WF-01', v_workflow_id, v_agt0, 'agency_agent_wf01');
    UPDATE tasks.tasks SET status = 'IN_PROGRESS' WHERE task_id = v_t0;

    -- Prepare Execution 1
    v_own1 := 'RTE-OWN1-' || gen_random_uuid()::TEXT;
    v_agt1 := 'RTE-AGT1-' || gen_random_uuid()::TEXT;
    INSERT INTO projects.projects(name) VALUES ('Rollback Route Test 1') RETURNING project_id INTO v_p1;
    INSERT INTO tasks.tasks(project_id, title, instruction, assigned_role_code)
    VALUES (v_p1, 'Route Test Task 1', 'AGENCY_LLM_GATEWAY_SMOKE_TEST', 'PM')
    RETURNING task_id, correlation_id INTO v_t1, v_cor1;
    UPDATE tasks.tasks SET status = 'PENDING' WHERE task_id = v_t1;
    UPDATE tasks.tasks SET eligible_since = clock_timestamp() WHERE task_id = v_t1 RETURNING version INTO v_ver1;
    v_res := execution.reserve_agent_attempt(v_p1, v_t1, v_ver1, 'WF-00:' || v_own1, ARRAY['PROJECT:' || v_p1::TEXT]);
    v_e1 := (v_res->>'execution_id')::UUID; v_ep1 := (v_res->>'lease_epoch')::BIGINT;
    PERFORM execution.prepare_task_assignment(v_e1, v_ep1, v_own1);
    INSERT INTO execution.agent_starts(execution_id, lease_epoch, workflow_code, workflow_id, agent_execution_id, database_role)
    VALUES (v_e1, v_ep1, 'WF-01', v_workflow_id, v_agt1, 'agency_agent_wf01');
    UPDATE tasks.tasks SET status = 'IN_PROGRESS' WHERE task_id = v_t1;

    -- Prepare Execution 2
    v_own2 := 'RTE-OWN2-' || gen_random_uuid()::TEXT;
    v_agt2 := 'RTE-AGT2-' || gen_random_uuid()::TEXT;
    INSERT INTO projects.projects(name) VALUES ('Rollback Route Test 2') RETURNING project_id INTO v_p2;
    INSERT INTO tasks.tasks(project_id, title, instruction, assigned_role_code)
    VALUES (v_p2, 'Route Test Task 2', 'AGENCY_LLM_GATEWAY_SMOKE_TEST', 'PM')
    RETURNING task_id, correlation_id INTO v_t2, v_cor2;
    UPDATE tasks.tasks SET status = 'PENDING' WHERE task_id = v_t2;
    UPDATE tasks.tasks SET eligible_since = clock_timestamp() WHERE task_id = v_t2 RETURNING version INTO v_ver2;
    v_res := execution.reserve_agent_attempt(v_p2, v_t2, v_ver2, 'WF-00:' || v_own2, ARRAY['PROJECT:' || v_p2::TEXT]);
    v_e2 := (v_res->>'execution_id')::UUID; v_ep2 := (v_res->>'lease_epoch')::BIGINT;
    PERFORM execution.prepare_task_assignment(v_e2, v_ep2, v_own2);
    INSERT INTO execution.agent_starts(execution_id, lease_epoch, workflow_code, workflow_id, agent_execution_id, database_role)
    VALUES (v_e2, v_ep2, 'WF-01', v_workflow_id, v_agt2, 'agency_agent_wf01');
    UPDATE tasks.tasks SET status = 'IN_PROGRESS' WHERE task_id = v_t2;

    -- TEST 02: Routing policy constraints reject CONFIDENTIAL, UNCLASSIFIED, and invalid providers
    v_blocked := FALSE;
    BEGIN
        PERFORM llm.register_routing_policy(
            v_p0, 'CONFIDENTIAL', TRUE, 'ONLINE_FIRST',
            ARRAY['GROQ']::VARCHAR(50)[], 'AG06-TEST', v_now, v_now + INTERVAL '1 day'
        );
    EXCEPTION WHEN check_violation THEN v_blocked := TRUE; END;
    IF NOT v_blocked THEN
        RAISE EXCEPTION 'TEST 02a FAILED: CONFIDENTIAL external policy was accepted';
    END IF;

    v_blocked := FALSE;
    BEGIN
        PERFORM llm.register_routing_policy(
            v_p0, 'UNCLASSIFIED', TRUE, 'LOCAL_FIRST',
            ARRAY['GROQ']::VARCHAR(50)[], 'AG06-TEST', v_now, v_now + INTERVAL '1 day'
        );
    EXCEPTION WHEN check_violation THEN v_blocked := TRUE; END;
    IF NOT v_blocked THEN
        RAISE EXCEPTION 'TEST 02b FAILED: UNCLASSIFIED external policy was accepted';
    END IF;

    v_blocked := FALSE;
    BEGIN
        PERFORM llm.register_routing_policy(
            v_p0, 'NON_SENSITIVE', TRUE, 'ONLINE_FIRST',
            ARRAY['UNKNOWN']::VARCHAR(50)[], 'AG06-TEST', v_now, v_now + INTERVAL '1 day'
        );
    EXCEPTION WHEN check_violation THEN v_blocked := TRUE; END;
    IF NOT v_blocked THEN
        RAISE EXCEPTION 'TEST 02c FAILED: unknown provider was accepted in allowlist';
    END IF;
    RAISE NOTICE 'TEST 02 PASSED: Routing policy constraints blocked sensitive/unclassified/invalid egress';

    -- TEST 03: Missing policy defaults to UNCLASSIFIED/OLLAMA; expired external policy stays local
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p0, 'task_id', v_t0,
        'execution_id', v_e0, 'lease_epoch', v_ep0, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor0, 'idempotency_key', 'route:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt0);
    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'status' <> 'INFERENCE_RESERVED'
       OR v_res->>'provider_id' <> 'OLLAMA'
       OR v_res->>'data_classification' <> 'UNCLASSIFIED'
       OR (v_res->'external_processing_allowed') IS DISTINCT FROM 'false'::jsonb
       OR (v_res->'fallback_used') IS DISTINCT FROM 'false'::jsonb
    THEN
        RAISE EXCEPTION 'TEST 03a FAILED: missing policy did not default to local OLLAMA: %', v_res;
    END IF;
    PERFORM llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_NOT_SENT', 'test-03a-clear');

    PERFORM llm.register_routing_policy(
        v_p0, 'NON_SENSITIVE', TRUE, 'ONLINE_FIRST',
        ARRAY['GROQ', 'GEMINI']::VARCHAR(50)[], 'AG06-EXPIRED',
        v_now - INTERVAL '2 days', v_now - INTERVAL '1 day', v_t0, TRUE
    );

    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p0, 'task_id', v_t0,
        'execution_id', v_e0, 'lease_epoch', v_ep0, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor0, 'idempotency_key', 'route:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt0);
    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'provider_id' <> 'OLLAMA'
       OR (v_res->'external_processing_allowed') IS DISTINCT FROM 'false'::jsonb
    THEN
        RAISE EXCEPTION 'TEST 03b FAILED: expired external policy routed externally: %', v_res;
    END IF;
    PERFORM llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_NOT_SENT', 'test-03b-clear');
    RAISE NOTICE 'TEST 03 PASSED: Missing and expired policies failed closed to local OLLAMA';

    -- Register active ONLINE_FIRST policies on Project 1 and Project 2
    PERFORM llm.register_routing_policy(
        v_p1, 'NON_SENSITIVE', TRUE, 'ONLINE_FIRST',
        ARRAY['GROQ', 'GEMINI']::VARCHAR(50)[], 'AG06-ROUTE-P1',
        v_now - INTERVAL '1 hour', v_now + INTERVAL '1 day'
    );
    PERFORM llm.register_routing_policy(
        v_p2, 'NON_SENSITIVE', TRUE, 'ONLINE_FIRST',
        ARRAY['GROQ', 'GEMINI']::VARCHAR(50)[], 'AG06-ROUTE-P2',
        v_now - INTERVAL '1 hour', v_now + INTERVAL '1 day'
    );

    -- TEST 04: ONLINE_FIRST selects preferred provider GROQ first
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p1, 'task_id', v_t1,
        'execution_id', v_e1, 'lease_epoch', v_ep1, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor1, 'idempotency_key', 'route:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt1);
    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'status' <> 'INFERENCE_RESERVED'
       OR v_res->>'provider_id' <> 'GROQ'
       OR (v_res->'fallback_used') IS DISTINCT FROM 'false'::jsonb
       OR (v_res->'external_processing_allowed') IS DISTINCT FROM 'true'::jsonb
    THEN
        RAISE EXCEPTION 'TEST 04 FAILED: expected primary GROQ route, got %', v_res;
    END IF;
    PERFORM llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_NOT_SENT', 'test-04-clear');
    RAISE NOTICE 'TEST 04 PASSED: ONLINE_FIRST selected preferred provider GROQ with no fallback';

    -- TEST 05: Quota exhaustion fallback chain (GROQ -> GEMINI -> OLLAMA)
    UPDATE llm.quota_windows SET status = 'EXHAUSTED' WHERE window_id = v_groq_rpm_win;
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p1, 'task_id', v_t1,
        'execution_id', v_e1, 'lease_epoch', v_ep1, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor1, 'idempotency_key', 'route:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt1);
    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'provider_id' <> 'GEMINI'
       OR (v_res->'fallback_used') IS DISTINCT FROM 'true'::jsonb
       OR (v_res->'skipped_candidates'->0->>'provider_id') <> 'GROQ'
       OR (SELECT fallback_used FROM llm.requests r WHERE r.request_id = v_req) IS DISTINCT FROM TRUE
    THEN
        RAISE EXCEPTION 'TEST 05a FAILED: expected fallback to GEMINI, got %', v_res;
    END IF;
    PERFORM llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_NOT_SENT', 'test-05a-clear');

    UPDATE llm.quota_windows SET status = 'EXHAUSTED' WHERE window_id = v_gemini_rpm_win;
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p1, 'task_id', v_t1,
        'execution_id', v_e1, 'lease_epoch', v_ep1, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor1, 'idempotency_key', 'route:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt1);
    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'provider_id' <> 'OLLAMA'
       OR (v_res->'fallback_used') IS DISTINCT FROM 'true'::jsonb
       OR jsonb_array_length(v_res->'skipped_candidates') <> 2
    THEN
        RAISE EXCEPTION 'TEST 05b FAILED: expected fallback to OLLAMA, got %', v_res;
    END IF;
    PERFORM llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_NOT_SENT', 'test-05b-clear');

    UPDATE llm.quota_windows SET status = 'AVAILABLE', observed_usage = 0, refreshed_at = clock_timestamp()
    WHERE window_id IN (v_groq_rpm_win, v_gemini_rpm_win);
    RAISE NOTICE 'TEST 05 PASSED: Exhaustion fallback chain GROQ -> GEMINI -> OLLAMA verified';

    -- TEST 06: Role filtering & durable ROUTE_DEFERRED / REQUEST_DEFERRED when no capacity
    UPDATE llm.models SET capabilities = capabilities || '{"roles":["SA"]}'::jsonb WHERE model_id = v_groq_model;
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p1, 'task_id', v_t1,
        'execution_id', v_e1, 'lease_epoch', v_ep1, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor1, 'idempotency_key', 'route:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt1);
    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'provider_id' <> 'GEMINI' THEN
        RAISE EXCEPTION 'TEST 06a FAILED: role-restricted GROQ model was not filtered out: %', v_res;
    END IF;
    PERFORM llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_NOT_SENT', 'test-06a-clear');
    UPDATE llm.models SET capabilities = capabilities || '{"roles":["PM"]}'::jsonb WHERE model_id = v_groq_model;

    -- Restrict task 1 to local-only and disable LOCAL slot -> ROUTE_DEFERRED then REQUEST_DEFERRED
    PERFORM llm.register_routing_policy(v_p1, 'CONFIDENTIAL', FALSE, 'LOCAL_FIRST', ARRAY[]::VARCHAR(50)[], NULL, NULL, NULL, v_t1, TRUE);
    UPDATE execution.slots SET enabled = FALSE WHERE kind = 'LOCAL';

    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p1, 'task_id', v_t1,
        'execution_id', v_e1, 'lease_epoch', v_ep1, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor1, 'idempotency_key', 'route:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt1);
    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'status' <> 'ROUTE_DEFERRED'
       OR v_res->>'reason' <> 'NO_AVAILABLE_ROUTE_CAPACITY'
       OR (SELECT status FROM llm.requests r WHERE r.request_id = v_req) <> 'DEFERRED'
    THEN
        RAISE EXCEPTION 'TEST 06b FAILED: expected ROUTE_DEFERRED, got %', v_res;
    END IF;

    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'status' <> 'REQUEST_DEFERRED' THEN
        RAISE EXCEPTION 'TEST 06c FAILED: immediate retry did not honor next_eligible_at: %', v_res;
    END IF;

    PERFORM llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_NOT_SENT', 'test-06c-clear');
    UPDATE execution.slots SET enabled = TRUE WHERE kind = 'LOCAL';
    UPDATE llm.routing_policies SET is_active = FALSE WHERE project_id = v_p1 AND task_id = v_t1;
    RAISE NOTICE 'TEST 06 PASSED: Role filtering, ROUTE_DEFERRED, and backoff deferral verified';

    -- TEST 07: Circuit breaker state machine (429 rejected, 3 fails OPEN, single HALF_OPEN probe, 2 successes CLOSED, security immediate OPEN)
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p1, 'task_id', v_t1,
        'execution_id', v_e1, 'lease_epoch', v_ep1, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor1, 'idempotency_key', 'route:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt1);
    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'provider_id' <> 'GROQ' THEN
        RAISE EXCEPTION 'TEST 07a FAILED: expected GROQ before circuit open, got %', v_res;
    END IF;

    v_blocked := FALSE;
    BEGIN
        PERFORM llm.record_circuit_outcome(v_req, v_worker_id, FALSE, 'PROVIDER_RATE_LIMITED_429', FALSE);
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM = 'RATE_LIMIT_USES_QUOTA_WINDOW_NOT_CIRCUIT_BREAKER' THEN v_blocked := TRUE; ELSE RAISE; END IF;
    END;
    IF NOT v_blocked THEN
        RAISE EXCEPTION 'TEST 07b FAILED: HTTP 429 was accepted into circuit breaker';
    END IF;

    PERFORM llm.record_circuit_outcome(v_req, v_worker_id, FALSE, 'INFERENCE_TIMEOUT', FALSE);
    PERFORM llm.record_circuit_outcome(v_req, v_worker_id, FALSE, 'INFERENCE_TIMEOUT', FALSE);
    v_res := llm.record_circuit_outcome(v_req, v_worker_id, FALSE, 'INFERENCE_TIMEOUT', FALSE);
    IF (v_res->'circuits'->0->>'state') <> 'OPEN'
       OR (v_res->'circuits'->1->>'state') <> 'OPEN'
    THEN
        RAISE EXCEPTION 'TEST 07c FAILED: 3 failures did not open provider and model circuits: %', v_res;
    END IF;
    PERFORM llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_NOT_SENT', 'test-07c-clear');

    -- While OPEN, routing skips GROQ and selects GEMINI
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p1, 'task_id', v_t1,
        'execution_id', v_e1, 'lease_epoch', v_ep1, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor1, 'idempotency_key', 'route:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt1);
    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'provider_id' <> 'GEMINI'
       OR (v_res->'skipped_candidates'->0->>'reason') <> 'PROVIDER_CIRCUIT_OPEN'
    THEN
        RAISE EXCEPTION 'TEST 07d FAILED: OPEN GROQ circuit did not route to GEMINI: %', v_res;
    END IF;
    PERFORM llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_NOT_SENT', 'test-07d-clear');

    -- Expire cooldown on GROQ -> Execution 1 claims single HALF_OPEN probe
    UPDATE llm.circuit_breakers
    SET cooldown_until = clock_timestamp() - INTERVAL '1 second'
    WHERE provider_id = 'GROQ';

    v_req_probe := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req_probe, 'project_id', v_p1, 'task_id', v_t1,
        'execution_id', v_e1, 'lease_epoch', v_ep1, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor1, 'idempotency_key', 'route:' || v_req_probe,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt1);
    v_res := llm.select_and_reserve_route(v_req_probe, v_worker_id, 128, v_input_hash);
    IF v_res->>'provider_id' <> 'GROQ'
       OR (v_res->'circuit_probe') IS DISTINCT FROM 'true'::jsonb
    THEN
        RAISE EXCEPTION 'TEST 07e FAILED: expected GROQ HALF_OPEN probe, got %', v_res;
    END IF;

    -- Concurrent Execution 2 must skip GROQ while probe is in flight
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p2, 'task_id', v_t2,
        'execution_id', v_e2, 'lease_epoch', v_ep2, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor2, 'idempotency_key', 'route:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt2);
    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'provider_id' <> 'GEMINI'
       OR (v_res->'skipped_candidates'->0->>'reason') <> 'PROVIDER_CIRCUIT_PROBE_IN_FLIGHT'
    THEN
        RAISE EXCEPTION 'TEST 07f FAILED: concurrent request did not skip in-flight probe: %', v_res;
    END IF;
    PERFORM llm.reconcile_uncertain_inference_admin(v_req, 'CONFIRMED_NOT_SENT', 'test-07f-clear');

    -- First probe success keeps HALF_OPEN with count 1
    v_res := llm.record_circuit_outcome(v_req_probe, v_worker_id, TRUE);
    IF (v_res->'circuits'->0->>'state') <> 'HALF_OPEN'
       OR (v_res->'circuits'->0->>'consecutive_half_open_successes')::INTEGER <> 1
    THEN
        RAISE EXCEPTION 'TEST 07g FAILED: 1st probe success did not stay HALF_OPEN: %', v_res;
    END IF;
    PERFORM llm.reconcile_uncertain_inference_admin(v_req_probe, 'CONFIRMED_NOT_SENT', 'test-07g-clear');

    -- Second probe closes both circuits
    v_req_probe := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req_probe, 'project_id', v_p1, 'task_id', v_t1,
        'execution_id', v_e1, 'lease_epoch', v_ep1, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor1, 'idempotency_key', 'route:' || v_req_probe,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt1);
    PERFORM llm.select_and_reserve_route(v_req_probe, v_worker_id, 128, v_input_hash);
    v_res := llm.record_circuit_outcome(v_req_probe, v_worker_id, TRUE);
    IF (v_res->'circuits'->0->>'state') <> 'CLOSED'
       OR (v_res->'circuits'->1->>'state') <> 'CLOSED'
    THEN
        RAISE EXCEPTION 'TEST 07h FAILED: 2nd probe success did not close circuits: %', v_res;
    END IF;

    -- Security failure opens immediately with 600s cooldown
    v_res := llm.record_circuit_outcome(v_req_probe, v_worker_id, FALSE, 'SECURITY_VIOLATION', TRUE);
    IF (v_res->'circuits'->0->>'state') <> 'OPEN'
       OR (SELECT cooldown_seconds FROM llm.circuit_breakers WHERE provider_id = 'GROQ' AND model_id IS NULL) <> 600
    THEN
        RAISE EXCEPTION 'TEST 07i FAILED: security failure did not immediately open with 600s cooldown: %', v_res;
    END IF;
    RAISE NOTICE 'TEST 07 PASSED: Circuit breaker 429 guard, OPEN, single HALF_OPEN probe, CLOSED, and security OPEN verified';

    -- TEST 08: Uncertain prior reservation on execution blocks fallback routing
    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p2, 'task_id', v_t2,
        'execution_id', v_e2, 'lease_epoch', v_ep2, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor2, 'idempotency_key', 'route:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt2);
    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'provider_id' <> 'GEMINI' THEN
        RAISE EXCEPTION 'TEST 08a FAILED: expected GEMINI while GROQ open, got %', v_res;
    END IF;

    UPDATE llm.reservations SET status = 'RECONCILING' WHERE request_id = v_req;
    UPDATE llm.requests SET status = 'FAILED', error_code = 'INFERENCE_TIMEOUT', completed_at = clock_timestamp() WHERE request_id = v_req;

    v_req := gen_random_uuid();
    v_payload := jsonb_build_object(
        'schema_version', '1.0', 'request_id', v_req, 'project_id', v_p2, 'task_id', v_t2,
        'execution_id', v_e2, 'lease_epoch', v_ep2, 'role_id', 'PM', 'attempt', 1,
        'correlation_id', v_cor2, 'idempotency_key', 'route:' || v_req,
        'prompt_version', 'gateway-smoke-v1', 'context_refs', '[]'::jsonb,
        'output_schema_id', 'gateway-smoke-result-v1', 'task_class', 'CLASSIFICATION',
        'input_budget', 512, 'output_budget', 64
    );
    PERFORM llm.create_inference_request(v_payload, 'PM', v_agt2);
    v_res := llm.select_and_reserve_route(v_req, v_worker_id, 128, v_input_hash);
    IF v_res->>'status' <> 'ROUTE_BLOCKED'
       OR v_res->>'reason' <> 'UNCERTAIN_PRIOR_ATTEMPT_REQUIRES_RECONCILIATION'
    THEN
        RAISE EXCEPTION 'TEST 08b FAILED: uncertain prior reservation did not block fallback: %', v_res;
    END IF;
    RAISE NOTICE 'TEST 08 PASSED: Uncertain prior reservation blocked fallback routing';

    RAISE NOTICE 'ALL 8 MODEL ROUTING AND FALLBACK TESTS PASSED';
END;
$$;

ROLLBACK;