BEGIN;

DO $$
DECLARE
    p UUID;
    t UUID;
    e UUID;
    epoch BIGINT;
    v INTEGER;
    f UUID;
    result JSONB;
    before_retry TIMESTAMPTZ;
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
    ) OR EXISTS (
        SELECT 1 FROM execution.failed_tasks
        WHERE status = 'AUTHORIZED'
    ) THEN
        RAISE EXCEPTION 'TEST_REQUIRES_IDLE_SYSTEM';
    END IF;

    INSERT INTO projects.projects(name)
    VALUES ('Retry Integrity Test')
    RETURNING project_id INTO p;

    INSERT INTO tasks.tasks (
        project_id, title, instruction, assigned_role_code
    )
    VALUES (p, 'Retry Test', 'Test only', 'PM')
    RETURNING task_id INTO t;

    UPDATE tasks.tasks
    SET status = 'PENDING'
    WHERE task_id = t;

    UPDATE execution.dispatch_control
    SET enabled = TRUE
    WHERE singleton = TRUE;

    FOR attempt_no IN 1..3 LOOP

        UPDATE tasks.tasks
        SET eligible_since = clock_timestamp(),
            next_eligible_at = NULL
        WHERE task_id = t
        RETURNING version INTO v;

        result := execution.reserve_agent_attempt(
            p, t, v,
            'TEST-RETRY-' || attempt_no::TEXT,
            ARRAY['PROJECT:' || p::TEXT]
        );

        e := (result->>'execution_id')::UUID;
        epoch := (result->>'lease_epoch')::BIGINT;

        IF (result->>'attempt')::INTEGER <> attempt_no THEN
            RAISE EXCEPTION 'ATTEMPT_NUMBER_TEST_FAILED';
        END IF;

        UPDATE execution.leases
        SET heartbeat_at =
                clock_timestamp() - INTERVAL '60 seconds',
            expires_at =
                clock_timestamp() - INTERVAL '15 seconds'
        WHERE execution_id = e;

        PERFORM execution.sweep_expired_leases();

        IF attempt_no = 1 THEN
            BEGIN
                PERFORM execution.finalize_reconciled_failure(
                    e, epoch
                );

                RAISE EXCEPTION 'TEST 01 FAILED';

            EXCEPTION WHEN raise_exception THEN
                IF SQLERRM <> 'RELEASE_EVIDENCE_REQUIRED' THEN
                    RAISE;
                END IF;
            END;

            RAISE NOTICE 'TEST 01 PASSED: Recovery without evidence rejected';
        END IF;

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

        result := execution.finalize_reconciled_failure(
            e, epoch
        );

        f := (result->>'failure_id')::UUID;

        IF result->>'status' IS DISTINCT FROM
            'FAILURE_FINALIZED'
            OR NOT EXISTS (
                SELECT 1 FROM tasks.tasks
                WHERE task_id = t AND status = 'TIMED_OUT'
            )
            OR NOT EXISTS (
                SELECT 1 FROM execution.leases
                WHERE execution_id = e AND state = 'RELEASED'
            )
        THEN
            RAISE EXCEPTION 'TEST 02 FAILED';
        END IF;

        IF attempt_no = 1 THEN
            RAISE NOTICE 'TEST 02 PASSED: Verified failure recovered';
        END IF;

        result := execution.finalize_reconciled_failure(
            e, epoch
        );

        IF result->>'status' IS DISTINCT FROM
            'FAILURE_ALREADY_FINALIZED'
        THEN
            RAISE EXCEPTION 'TEST 03 FAILED';
        END IF;

        IF attempt_no = 1 THEN
            RAISE NOTICE 'TEST 03 PASSED: Duplicate recovery prevented';
        END IF;

        result := execution.enqueue_authorized_retries();

        IF (result->>'tasks_requeued')::INTEGER <> 0 THEN
            RAISE EXCEPTION 'TEST 04 FAILED';
        END IF;

        IF attempt_no = 1 THEN
            RAISE NOTICE 'TEST 04 PASSED: Unauthorized retry prevented';
        END IF;

        IF attempt_no < 3 THEN
            PERFORM execution.authorize_failure_retry(
                f, 'Controlled retry integrity test'
            );

            before_retry := clock_timestamp();

            result := execution.enqueue_authorized_retries();

            IF (result->>'tasks_requeued')::INTEGER <> 1
                OR NOT EXISTS (
                    SELECT 1 FROM tasks.tasks
                    WHERE task_id = t
                        AND status = 'PENDING'
                        AND next_eligible_at >= before_retry +
                            CASE WHEN attempt_no = 1
                                THEN INTERVAL '30 seconds'
                                ELSE INTERVAL '60 seconds'
                            END
                )
            THEN
                RAISE EXCEPTION 'TEST 05 FAILED';
            END IF;

            IF EXISTS (
                SELECT 1 FROM tasks.select_next_task()
                WHERE task_id = t
            ) THEN
                RAISE EXCEPTION 'TEST 05 FAILED: Backoff bypassed';
            END IF;

        ELSE
            RAISE NOTICE 'TEST 05 PASSED: Both retries and delays verified';

            BEGIN
                PERFORM execution.authorize_failure_retry(
                    f, 'Retry limit test'
                );

                RAISE EXCEPTION 'TEST 06 FAILED';

            EXCEPTION WHEN raise_exception THEN
                IF SQLERRM <> 'RETRY_LIMIT_REACHED' THEN
                    RAISE;
                END IF;
            END;

            RAISE NOTICE 'TEST 06 PASSED: Fourth attempt prevented';
        END IF;
    END LOOP;

    RAISE NOTICE 'ALL 6 RETRY AND RECOVERY TESTS PASSED';
END;
$$;

ROLLBACK;
