BEGIN;

DO $$
DECLARE
    p UUID;
    t UUID;
    v INTEGER;
    result JSONB;
    e UUID;
    epoch BIGINT;
    test_time TIMESTAMPTZ;
BEGIN
    IF EXISTS (
        SELECT 1
        FROM execution.leases
        WHERE released_at IS NULL
    ) OR EXISTS (
        SELECT 1
        FROM execution.slots
        WHERE execution_id IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'TEST_REQUIRES_IDLE_SYSTEM';
    END IF;

    BEGIN
        PERFORM execution.reserve_agent_attempt(
            gen_random_uuid(),
            gen_random_uuid(),
            1,
            'TEST',
            ARRAY[]::TEXT[]
        );

        RAISE EXCEPTION 'TEST 01 FAILED';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'DISPATCH_DISABLED' THEN
            RAISE;
        END IF;

        RAISE NOTICE 'TEST 01 PASSED: Dispatch disabled by default';
    END;

    INSERT INTO projects.projects(name)
    VALUES ('Execution Lifecycle Test')
    RETURNING project_id INTO p;

    UPDATE execution.dispatch_control
    SET enabled = TRUE;

    UPDATE agents.workflows
    SET is_enabled = TRUE,
        n8n_workflow_id = 'TEST-' || p::TEXT
    WHERE workflow_code = 'WF-01';

    UPDATE agents.roles
    SET is_enabled = TRUE
    WHERE role_code = 'PM';

    INSERT INTO tasks.tasks(
        project_id, title, instruction, assigned_role_code
    )
    VALUES (p, 'Execution Test', 'Test', 'PM')
    RETURNING task_id INTO t;

    UPDATE tasks.tasks
    SET status = 'PENDING'
    WHERE task_id = t;

    UPDATE tasks.tasks
    SET eligible_since = clock_timestamp()
    WHERE task_id = t
    RETURNING version INTO v;

    result := execution.reserve_agent_attempt(
        p, t, v, 'TEST',
        ARRAY['TEST:' || p::TEXT]
    );

    e := (result->>'execution_id')::UUID;
    epoch := (result->>'lease_epoch')::BIGINT;

    IF NOT EXISTS (
        SELECT 1
        FROM execution.slots
        WHERE execution_id = e
            AND lease_epoch = epoch
            AND kind = 'AGENT'
    ) THEN
        RAISE EXCEPTION 'TEST 02 FAILED';
    END IF;

    RAISE NOTICE 'TEST 02 PASSED: Atomic reservation';

    PERFORM execution.renew_agent_lease(
        p, t, e, epoch, 'TEST'
    );

    RAISE NOTICE 'TEST 03 PASSED: Lease heartbeat';

    BEGIN
        PERFORM execution.renew_agent_lease(
            p, t, e, epoch + 1, 'TEST'
        );

        RAISE EXCEPTION 'TEST 04 FAILED';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'EXECUTION_LEASE_NOT_FOUND' THEN
            RAISE;
        END IF;

        RAISE NOTICE 'TEST 04 PASSED: Invalid lease epoch rejected';
    END;

    UPDATE execution.leases
    SET heartbeat_at = clock_timestamp() - INTERVAL '60 seconds',
        expires_at = clock_timestamp() - INTERVAL '15 seconds'
    WHERE execution_id = e;

    IF execution.mark_expired_leases() <> 1 THEN
        RAISE EXCEPTION 'TEST 05 FAILED';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM execution.slots
        WHERE execution_id = e
    ) THEN
        RAISE EXCEPTION 'TEST 05 FAILED: Slot released prematurely';
    END IF;

    RAISE NOTICE 'TEST 05 PASSED: Expired lease retained for reconciliation';

    BEGIN
        PERFORM execution.release_verified_attempt(e, epoch);

        RAISE EXCEPTION 'TEST 06 FAILED';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'RELEASE_EVIDENCE_REQUIRED' THEN
            RAISE;
        END IF;

        RAISE NOTICE 'TEST 06 PASSED: Release without evidence rejected';
    END;

    UPDATE tasks.tasks
    SET status = 'TIMED_OUT'
    WHERE task_id = t;

    test_time := clock_timestamp();

    INSERT INTO execution.release_evidence (
        execution_id, lease_epoch, stopped_at,
        effects_reconciled, evidence_ref,
        verified_by, verified_at
    )
    VALUES (
        e, epoch, test_time, TRUE,
        'SYNTHETIC_TEST_EVIDENCE', 'TEST', test_time
    );

    PERFORM execution.release_verified_attempt(e, epoch);

    IF NOT EXISTS (
        SELECT 1
        FROM execution.leases
        WHERE execution_id = e
            AND state = 'RELEASED'
            AND released_at IS NOT NULL
    ) OR EXISTS (
        SELECT 1
        FROM execution.slots
        WHERE execution_id = e
    ) OR EXISTS (
        SELECT 1
        FROM execution.resource_claims
        WHERE execution_id = e
            AND released_at IS NULL
    ) THEN
        RAISE EXCEPTION 'TEST 07 FAILED';
    END IF;

    RAISE NOTICE 'TEST 07 PASSED: Verified release';

    RAISE NOTICE 'ALL 7 EXECUTION LIFECYCLE TESTS PASSED';
END;
$$;

ROLLBACK;
