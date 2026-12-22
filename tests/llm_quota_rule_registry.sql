-- Rollback-only verification for Migration 043: API quota rule registry

BEGIN;

SET LOCAL client_min_messages = NOTICE;

DO $$
DECLARE
    v_ollama_model_id UUID;
    v_test_model_id UUID := gen_random_uuid();
    v_test_project_id UUID := gen_random_uuid();
    v_now TIMESTAMPTZ := date_trunc('minute', now());
    v_res JSONB;
    v_rpm_rule_id UUID;
    v_tpm_rule_id UUID;
    v_tpd_rule_id UUID;
    v_cu_rule_id UUID;
    v_constraint_blocked BOOLEAN := FALSE;
BEGIN
    -- TEST 01: Least-privilege function grants
    IF has_function_privilege(
        'agency_llm_gateway',
        'llm.register_quota_rule(varchar,varchar,varchar,varchar,integer,varchar,bigint,integer,jsonb,uuid,uuid,boolean,boolean,timestamptz,timestamptz,boolean,boolean)',
        'EXECUTE'
    ) THEN
        RAISE EXCEPTION 'TEST 01 FAILED: agency_llm_gateway must not execute register_quota_rule';
    END IF;

    IF has_function_privilege(
        'agency_llm_gateway',
        'llm.record_quota_window_snapshot(uuid,timestamptz,timestamptz,bigint,bigint,varchar,timestamptz)',
        'EXECUTE'
    ) THEN
        RAISE EXCEPTION 'TEST 01 FAILED: agency_llm_gateway must not execute record_quota_window_snapshot';
    END IF;

    IF NOT has_function_privilege(
        'agency_llm_gateway',
        'llm.verify_model_quota_readiness(varchar,uuid,uuid,timestamptz)',
        'EXECUTE'
    ) THEN
        RAISE EXCEPTION 'TEST 01 FAILED: agency_llm_gateway must execute verify_model_quota_readiness';
    END IF;
    RAISE NOTICE 'TEST 01 PASSED: Least-privilege quota function permissions verified';

    -- TEST 02: Local provider bypasses online quota; disabled online provider fails closed
    SELECT model_id INTO v_ollama_model_id
    FROM llm.models
    WHERE provider_id = 'OLLAMA'
    LIMIT 1;

    v_res := llm.verify_model_quota_readiness('OLLAMA', v_ollama_model_id, v_test_project_id, v_now);
    IF v_res->>'status' <> 'QUOTA_NOT_REQUIRED' THEN
        RAISE EXCEPTION 'TEST 02 FAILED: expected QUOTA_NOT_REQUIRED for OLLAMA, got %', v_res;
    END IF;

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
        v_test_model_id,
        'GROQ',
        'synthetic-test-model',
        'v1-synthetic',
        '{"completion": true, "task_classes": ["CLASSIFICATION"]}'::jsonb,
        '{"test_only": true}'::jsonb,
        '{}'::jsonb,
        TRUE,
        4096,
        1024,
        'ACTIVE'
    );

    v_res := llm.verify_model_quota_readiness('GROQ', v_test_model_id, v_test_project_id, v_now);
    IF v_res->>'status' <> 'QUOTA_BLOCKED' OR v_res->>'reason' <> 'PROVIDER_DISABLED' THEN
        RAISE EXCEPTION 'TEST 02 FAILED: expected PROVIDER_DISABLED, got %', v_res;
    END IF;

    v_constraint_blocked := FALSE;
    BEGIN
        UPDATE llm.providers SET is_enabled = TRUE WHERE provider_id = 'GROQ';
    EXCEPTION WHEN check_violation THEN
        v_constraint_blocked := TRUE;
    END;
    IF NOT v_constraint_blocked THEN
        RAISE EXCEPTION 'TEST 02 FAILED: enabling unverified online provider should fail constraint';
    END IF;
    RAISE NOTICE 'TEST 02 PASSED: Local bypass, disabled provider block, and unverified enable guard verified';

    -- Temporarily mark synthetic test provider verified/enabled inside rollback transaction only
    UPDATE llm.providers
    SET privacy_verified = TRUE,
        free_eligibility_verified = TRUE,
        is_enabled = TRUE
    WHERE provider_id = 'GROQ';

    -- TEST 03: Missing rules, unverified rule, and UNKNOWN unit guard
    v_res := llm.verify_model_quota_readiness('GROQ', v_test_model_id, v_test_project_id, v_now);
    IF v_res->>'reason' <> 'NO_VERIFIED_QUOTA_RULES' THEN
        RAISE EXCEPTION 'TEST 03 FAILED: expected NO_VERIFIED_QUOTA_RULES, got %', v_res;
    END IF;

    v_res := llm.register_quota_rule(
        p_provider_id => 'GROQ',
        p_scope_type => 'PROVIDER_ACCOUNT',
        p_dimension => 'RPM',
        p_unit => 'REQUESTS',
        p_window_seconds => 60,
        p_reset_strategy => 'FIXED_UTC',
        p_quota_limit => 30,
        p_max_stale_seconds => 300,
        p_source_evidence => '{"source_type":"SYNTHETIC_TEST","evidence_ref":"test-03"}'::jsonb,
        p_is_verified => FALSE
    );
    v_rpm_rule_id := (v_res->>'rule_id')::UUID;

    v_res := llm.verify_model_quota_readiness('GROQ', v_test_model_id, v_test_project_id, v_now);
    IF v_res->>'reason' <> 'UNVERIFIED_QUOTA_RULE' THEN
        RAISE EXCEPTION 'TEST 03 FAILED: expected UNVERIFIED_QUOTA_RULE, got %', v_res;
    END IF;

    v_constraint_blocked := FALSE;
    BEGIN
        PERFORM llm.register_quota_rule(
            p_provider_id => 'GROQ',
            p_scope_type => 'PROVIDER_ACCOUNT',
            p_dimension => 'MYSTERY',
            p_unit => 'UNKNOWN',
            p_window_seconds => 60,
            p_reset_strategy => 'FIXED_UTC',
            p_quota_limit => 100,
            p_max_stale_seconds => 300,
            p_source_evidence => '{"source_type":"SYNTHETIC_TEST","evidence_ref":"test-03"}'::jsonb,
            p_is_verified => TRUE,
            p_verified_at => v_now,
            p_verification_expires_at => v_now + INTERVAL '7 days'
        );
    EXCEPTION WHEN check_violation THEN
        v_constraint_blocked := TRUE;
    END;
    IF NOT v_constraint_blocked THEN
        RAISE EXCEPTION 'TEST 03 FAILED: UNKNOWN unit must not be marked verified';
    END IF;
    RAISE NOTICE 'TEST 03 PASSED: Missing rules, unverified rule, and UNKNOWN unit guard verified';

    -- TEST 04: Unsupported compute-unit metering fails closed
    v_res := llm.register_quota_rule(
        p_provider_id => 'GROQ',
        p_scope_type => 'PROVIDER_ACCOUNT',
        p_dimension => 'RPM',
        p_unit => 'REQUESTS',
        p_window_seconds => 60,
        p_reset_strategy => 'FIXED_UTC',
        p_quota_limit => 30,
        p_max_stale_seconds => 300,
        p_source_evidence => '{"source_type":"SYNTHETIC_TEST","evidence_ref":"test-04-rpm"}'::jsonb,
        p_is_verified => TRUE,
        p_verified_at => v_now,
        p_verification_expires_at => v_now + INTERVAL '7 days'
    );
    v_rpm_rule_id := (v_res->>'rule_id')::UUID;

    v_res := llm.register_quota_rule(
        p_provider_id => 'GROQ',
        p_scope_type => 'PROVIDER_ACCOUNT',
        p_dimension => 'NEURONS_DAILY',
        p_unit => 'COMPUTE_UNITS',
        p_window_seconds => 86400,
        p_reset_strategy => 'FIXED_UTC',
        p_quota_limit => 10000,
        p_max_stale_seconds => 300,
        p_source_evidence => '{"source_type":"SYNTHETIC_TEST","evidence_ref":"test-04-cu"}'::jsonb,
        p_is_verified => TRUE,
        p_verified_at => v_now,
        p_verification_expires_at => v_now + INTERVAL '7 days',
        p_metering_supported => FALSE
    );
    v_cu_rule_id := (v_res->>'rule_id')::UUID;

    v_res := llm.verify_model_quota_readiness('GROQ', v_test_model_id, v_test_project_id, v_now);
    IF v_res->>'reason' <> 'UNSUPPORTED_QUOTA_UNIT' THEN
        RAISE EXCEPTION 'TEST 04 FAILED: expected UNSUPPORTED_QUOTA_UNIT, got %', v_res;
    END IF;

    UPDATE llm.quota_rules SET is_active = FALSE WHERE rule_id = v_cu_rule_id;
    RAISE NOTICE 'TEST 04 PASSED: Unsupported compute-unit rule fails closed';

    -- TEST 05: Missing active window and overlapping window rejection
    v_res := llm.verify_model_quota_readiness('GROQ', v_test_model_id, v_test_project_id, v_now);
    IF v_res->>'reason' <> 'MISSING_ACTIVE_QUOTA_WINDOW' THEN
        RAISE EXCEPTION 'TEST 05 FAILED: expected MISSING_ACTIVE_QUOTA_WINDOW, got %', v_res;
    END IF;

    PERFORM llm.record_quota_window_snapshot(
        p_rule_id => v_rpm_rule_id,
        p_window_start => v_now,
        p_window_end => v_now + INTERVAL '60 seconds',
        p_quota_limit => 30,
        p_observed_usage => 6,
        p_status => 'AVAILABLE',
        p_refreshed_at => v_now
    );

    v_constraint_blocked := FALSE;
    BEGIN
        PERFORM llm.record_quota_window_snapshot(
            p_rule_id => v_rpm_rule_id,
            p_window_start => v_now + INTERVAL '30 seconds',
            p_window_end => v_now + INTERVAL '90 seconds',
            p_quota_limit => 30,
            p_observed_usage => 0,
            p_status => 'AVAILABLE',
            p_refreshed_at => v_now
        );
    EXCEPTION WHEN OTHERS THEN
        IF SQLERRM LIKE '%OVERLAPPING_QUOTA_WINDOW%' THEN
            v_constraint_blocked := TRUE;
        ELSE
            RAISE;
        END IF;
    END;
    IF NOT v_constraint_blocked THEN
        RAISE EXCEPTION 'TEST 05 FAILED: overlapping quota window should be rejected';
    END IF;
    RAISE NOTICE 'TEST 05 PASSED: Missing window block and overlapping window guard verified';

    -- TEST 06: Stale window, expired verification, and policy version drift
    PERFORM llm.record_quota_window_snapshot(
        p_rule_id => v_rpm_rule_id,
        p_window_start => v_now,
        p_window_end => v_now + INTERVAL '60 seconds',
        p_quota_limit => 30,
        p_observed_usage => 6,
        p_status => 'AVAILABLE',
        p_refreshed_at => v_now - INTERVAL '301 seconds'
    );

    v_res := llm.verify_model_quota_readiness('GROQ', v_test_model_id, v_test_project_id, v_now);
    IF v_res->>'reason' <> 'STALE_QUOTA_WINDOW' THEN
        RAISE EXCEPTION 'TEST 06 FAILED: expected STALE_QUOTA_WINDOW, got %', v_res;
    END IF;

    PERFORM llm.record_quota_window_snapshot(
        p_rule_id => v_rpm_rule_id,
        p_window_start => v_now,
        p_window_end => v_now + INTERVAL '60 seconds',
        p_quota_limit => 30,
        p_observed_usage => 6,
        p_status => 'AVAILABLE',
        p_refreshed_at => v_now
    );

    v_res := llm.verify_model_quota_readiness('GROQ', v_test_model_id, v_test_project_id, v_now + INTERVAL '8 days');
    IF v_res->>'reason' <> 'EXPIRED_QUOTA_RULE_VERIFICATION' THEN
        RAISE EXCEPTION 'TEST 06 FAILED: expected EXPIRED_QUOTA_RULE_VERIFICATION, got %', v_res;
    END IF;

    UPDATE llm.providers SET policy_version = policy_version + 1 WHERE provider_id = 'GROQ';
    v_res := llm.verify_model_quota_readiness('GROQ', v_test_model_id, v_test_project_id, v_now);
    IF v_res->>'reason' <> 'STALE_QUOTA_RULE_POLICY' THEN
        RAISE EXCEPTION 'TEST 06 FAILED: expected STALE_QUOTA_RULE_POLICY, got %', v_res;
    END IF;

    UPDATE llm.providers SET policy_version = policy_version - 1 WHERE provider_id = 'GROQ';
    RAISE NOTICE 'TEST 06 PASSED: Stale window, expired verification, and policy drift checks verified';

    -- TEST 07: Multi-scope readiness (account + model + project), policy band, and exhaustion
    v_res := llm.register_quota_rule(
        p_provider_id => 'GROQ',
        p_scope_type => 'MODEL',
        p_model_id => v_test_model_id,
        p_dimension => 'TPM',
        p_unit => 'TOTAL_TOKENS',
        p_window_seconds => 60,
        p_reset_strategy => 'FIXED_UTC',
        p_quota_limit => 10000,
        p_max_stale_seconds => 300,
        p_source_evidence => '{"source_type":"SYNTHETIC_TEST","evidence_ref":"test-07-tpm"}'::jsonb,
        p_is_verified => TRUE,
        p_verified_at => v_now,
        p_verification_expires_at => v_now + INTERVAL '7 days'
    );
    v_tpm_rule_id := (v_res->>'rule_id')::UUID;

    v_res := llm.register_quota_rule(
        p_provider_id => 'GROQ',
        p_scope_type => 'PROJECT',
        p_project_id => v_test_project_id,
        p_dimension => 'TPD',
        p_unit => 'TOTAL_TOKENS',
        p_window_seconds => 86400,
        p_reset_strategy => 'FIXED_UTC',
        p_quota_limit => 100000,
        p_max_stale_seconds => 300,
        p_source_evidence => '{"source_type":"SYNTHETIC_TEST","evidence_ref":"test-07-tpd"}'::jsonb,
        p_is_verified => TRUE,
        p_verified_at => v_now,
        p_verification_expires_at => v_now + INTERVAL '7 days'
    );
    v_tpd_rule_id := (v_res->>'rule_id')::UUID;

    PERFORM llm.record_quota_window_snapshot(
        p_rule_id => v_tpm_rule_id,
        p_window_start => v_now,
        p_window_end => v_now + INTERVAL '60 seconds',
        p_quota_limit => 10000,
        p_observed_usage => 7500,
        p_status => 'AVAILABLE',
        p_refreshed_at => v_now
    );

    PERFORM llm.record_quota_window_snapshot(
        p_rule_id => v_tpd_rule_id,
        p_window_start => date_trunc('day', v_now),
        p_window_end => date_trunc('day', v_now) + INTERVAL '86400 seconds',
        p_quota_limit => 100000,
        p_observed_usage => 10000,
        p_status => 'AVAILABLE',
        p_refreshed_at => v_now
    );

    v_res := llm.verify_model_quota_readiness('GROQ', v_test_model_id, v_test_project_id, v_now);
    IF v_res->>'status' <> 'QUOTA_READY'
       OR (v_res->>'rule_count')::INTEGER <> 3
       OR v_res->>'policy_band' <> 'COMPLEX_ONLY'
       OR (v_res->>'max_utilization_pct')::NUMERIC <> 75.00 THEN
        RAISE EXCEPTION 'TEST 07 FAILED: unexpected multi-scope readiness result %', v_res;
    END IF;

    PERFORM llm.record_quota_window_snapshot(
        p_rule_id => v_tpm_rule_id,
        p_window_start => v_now,
        p_window_end => v_now + INTERVAL '60 seconds',
        p_quota_limit => 10000,
        p_observed_usage => 10000,
        p_status => 'AVAILABLE',
        p_refreshed_at => v_now
    );

    v_res := llm.verify_model_quota_readiness('GROQ', v_test_model_id, v_test_project_id, v_now);
    IF v_res->>'status' <> 'QUOTA_BLOCKED' OR v_res->>'reason' <> 'QUOTA_WINDOW_EXHAUSTED' THEN
        RAISE EXCEPTION 'TEST 07 FAILED: expected QUOTA_WINDOW_EXHAUSTED, got %', v_res;
    END IF;
    RAISE NOTICE 'TEST 07 PASSED: Multi-scope readiness, worst policy band, and exhaustion block verified';

    RAISE NOTICE 'ALL 7 QUOTA RULE REGISTRY TESTS PASSED';
END;
$$;

ROLLBACK;