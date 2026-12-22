BEGIN;

DO $$
DECLARE
    p UUID;
    t UUID;
    e UUID;
    epoch BIGINT;
    v INTEGER;
    v_workflow_id TEXT;
    v_source_id TEXT := 'TEST-' || gen_random_uuid()::TEXT;
    v_result JSONB;
    v_error_id UUID;
BEGIN
    PERFORM 1
    FROM execution.dispatch_control
    WHERE singleton = TRUE AND NOT enabled
    FOR UPDATE;

    IF NOT FOUND OR EXISTS (
        SELECT 1 FROM execution.leases
        WHERE released_at IS NULL
    ) OR EXISTS (
        SELECT 1 FROM tasks.tasks
        WHERE status = 'PENDING'
    ) THEN
        RAISE EXCEPTION 'TEST_REQUIRES_IDLE_SYSTEM';
    END IF;

    SELECT n8n_workflow_id INTO v_workflow_id
    FROM agents.workflows
    WHERE workflow_code = 'WF-00';

    INSERT INTO projects.projects(name)
    VALUES ('Error Recovery Database Test')
    RETURNING project_id INTO p;

    UPDATE execution.dispatch_control
    SET enabled = TRUE
    WHERE singleton = TRUE;

    INSERT INTO tasks.tasks (
        project_id, title, instruction, assigned_role_code
    )
    VALUES (p, 'Error Recovery Test', 'Test only', 'PM')
    RETURNING task_id INTO t;

    UPDATE tasks.tasks
    SET status = 'PENDING'
    WHERE task_id = t;

    UPDATE tasks.tasks
    SET eligible_since = clock_timestamp()
    WHERE task_id = t
    RETURNING version INTO v;

    v_result := execution.reserve_agent_attempt(
        p, t, v,
        'WF-00:' || v_source_id,
        ARRAY['PROJECT:' || p::TEXT]
    );

    e := (v_result->>'execution_id')::UUID;
    epoch := (v_result->>'lease_epoch')::BIGINT;

    v_result := observability.record_workflow_error(
        v_workflow_id,
        v_source_id,
        'TEST-EVENT-' || gen_random_uuid()::TEXT,
        'EXECUTION_ERROR',
        'Test Error'
    );

    IF v_result->>'status' <> 'ERROR_RECORDED'
        OR NOT EXISTS (
            SELECT 1 FROM execution.leases
            WHERE execution_id = e
                AND state = 'RECONCILING'
        )
    THEN
        RAISE EXCEPTION 'TEST 01 FAILED';
    END IF;

    v_error_id := (v_result->>'error_id')::UUID;

    RAISE NOTICE 'TEST 01 PASSED: Failure linked to execution';

    v_result := observability.record_workflow_error(
        v_workflow_id,
        v_source_id,
        'TEST-EVENT-' || gen_random_uuid()::TEXT,
        'EXECUTION_ERROR',
        'Test Error'
    );

    IF v_result->>'status' <> 'ERROR_ALREADY_RECORDED'
        OR (v_result->>'error_id')::UUID
            IS DISTINCT FROM v_error_id
    THEN
        RAISE EXCEPTION 'TEST 02 FAILED';
    END IF;

    RAISE NOTICE 'TEST 02 PASSED: Duplicate error prevented';

    IF NOT EXISTS (
        SELECT 1 FROM execution.slots
        WHERE execution_id = e
    ) OR NOT EXISTS (
        SELECT 1 FROM execution.resource_claims
        WHERE execution_id = e
            AND released_at IS NULL
    ) THEN
        RAISE EXCEPTION 'TEST 03 FAILED';
    END IF;

    RAISE NOTICE 'TEST 03 PASSED: Failed execution resources retained';

    UPDATE tasks.tasks
    SET status = 'FAILED'
    WHERE task_id = t;

    INSERT INTO execution.release_evidence (
        execution_id, lease_epoch, stopped_at,
        effects_reconciled, evidence_ref,
        verified_by, verified_at
    )
    VALUES (
        e, epoch, clock_timestamp(), TRUE,
        'SYNTHETIC_ROLLBACK_TEST_ONLY',
        'TEST', clock_timestamp()
    );

    PERFORM execution.release_verified_attempt(e, epoch);

    UPDATE tasks.tasks
    SET status = 'PENDING'
    WHERE task_id = t;

    UPDATE tasks.tasks
    SET eligible_since = clock_timestamp()
    WHERE task_id = t
    RETURNING version INTO v;

    v_result := execution.reserve_agent_attempt(
        p, t, v,
        'WF-00:TEST-WATCHDOG',
        ARRAY['PROJECT:' || p::TEXT]
    );

    e := (v_result->>'execution_id')::UUID;

    UPDATE execution.leases
    SET heartbeat_at = clock_timestamp() - INTERVAL '60 seconds',
        expires_at = clock_timestamp() - INTERVAL '15 seconds'
    WHERE execution_id = e;

    v_result := execution.sweep_expired_leases();

    IF (v_result->>'expired_leases_detected')::INTEGER <> 1
        OR NOT EXISTS (
            SELECT 1 FROM observability.errors
            WHERE execution_id = e
                AND error_code = 'LEASE_EXPIRED'
        )
        OR NOT EXISTS (
            SELECT 1 FROM execution.leases
            WHERE execution_id = e
                AND state = 'RECONCILING'
                AND released_at IS NULL
        )
    THEN
        RAISE EXCEPTION 'TEST 04 FAILED';
    END IF;

    RAISE NOTICE 'TEST 04 PASSED: Expired lease detected';

    v_result := execution.sweep_expired_leases();

    IF (v_result->>'expired_leases_detected')::INTEGER <> 0
        OR NOT EXISTS (
            SELECT 1 FROM execution.slots
            WHERE execution_id = e
        )
    THEN
        RAISE EXCEPTION 'TEST 05 FAILED';
    END IF;

    RAISE NOTICE 'TEST 05 PASSED: No duplicate detection or unsafe release';

    RAISE NOTICE 'ALL 5 ERROR RECOVERY TESTS PASSED';
END;
$$;

ROLLBACK;
