BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$
DECLARE
    p UUID;
    t UUID;
    e UUID;
    epoch BIGINT;
    task_version INTEGER;
    correlation UUID;
    request_id UUID;
    first_artifact UUID;
    model_version TEXT;
    workflow_id TEXT;
    provider_policy INTEGER;
    owner_id TEXT := 'CACHE-TEST-' || gen_random_uuid()::TEXT;
    agent_id TEXT := 'CACHE-AGENT-' || gen_random_uuid()::TEXT;
    worker_id TEXT := 'CACHE-TEST-WORKER';
    cache_key TEXT := repeat('c', 64);
    input_hash TEXT := repeat('d', 64);
    content_hash TEXT := repeat('a', 64);
    payload JSONB;
    result JSONB;
BEGIN
    PERFORM 1
    FROM execution.dispatch_control
    WHERE singleton AND NOT enabled
    FOR UPDATE;

    IF NOT FOUND
        OR EXISTS (
            SELECT 1 FROM execution.leases
            WHERE released_at IS NULL
        )
        OR EXISTS (
            SELECT 1 FROM tasks.tasks
            WHERE status = 'PENDING'
        )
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

    UPDATE execution.dispatch_control
    SET enabled = TRUE
    WHERE singleton;

    UPDATE llm.gateway_control
    SET enabled = TRUE
    WHERE singleton;

    UPDATE llm.providers
    SET is_enabled = TRUE,
        privacy_verified = TRUE
    WHERE provider_id = 'OLLAMA';

    UPDATE llm.models
    SET status = 'ACTIVE',
        capabilities = capabilities ||
            '{"task_classes":["CLASSIFICATION"]}'::JSONB
    WHERE provider_id = 'OLLAMA'
    RETURNING llm.models.model_version INTO model_version;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'TEST_MODEL_NOT_FOUND';
    END IF;

    SELECT n8n_workflow_id
    INTO workflow_id
    FROM agents.workflows
    WHERE workflow_code = 'WF-01'
        AND is_enabled;

    INSERT INTO projects.projects(name)
    VALUES ('Rollback LLM Cache Test')
    RETURNING project_id INTO p;

    INSERT INTO tasks.tasks (
        project_id,
        title,
        instruction,
        assigned_role_code
    )
    VALUES (
        p,
        'LLM Cache Test',
        'AGENCY_LLM_GATEWAY_SMOKE_TEST',
        'PM'
    )
    RETURNING task_id, correlation_id
    INTO t, correlation;

    UPDATE tasks.tasks
    SET status = 'PENDING'
    WHERE task_id = t;

    UPDATE tasks.tasks
    SET eligible_since = clock_timestamp()
    WHERE task_id = t
    RETURNING version INTO task_version;

    result := execution.reserve_agent_attempt(
        p,
        t,
        task_version,
        'WF-00:' || owner_id,
        ARRAY['PROJECT:' || p::TEXT]
    );

    e := (result->>'execution_id')::UUID;
    epoch := (result->>'lease_epoch')::BIGINT;

    PERFORM execution.prepare_task_assignment(
        e, epoch, owner_id
    );

    INSERT INTO execution.agent_starts (
        execution_id,
        lease_epoch,
        workflow_code,
        workflow_id,
        agent_execution_id,
        database_role
    )
    VALUES (
        e, epoch, 'WF-01',
        workflow_id, agent_id,
        'agency_agent_wf01'
    );

    UPDATE tasks.tasks
    SET status = 'IN_PROGRESS'
    WHERE task_id = t;

    FOR test_no IN 1..4 LOOP
        request_id := gen_random_uuid();

        payload := jsonb_build_object(
            'schema_version', '1.0',
            'request_id', request_id,
            'project_id', p,
            'task_id', t,
            'execution_id', e,
            'lease_epoch', epoch,
            'role_id', 'PM',
            'attempt', 1,
            'correlation_id', correlation,
            'idempotency_key', 'cache-test:' || request_id,
            'prompt_version', 'gateway-smoke-v1',
            'context_refs', '[]'::JSONB,
            'output_schema_id', 'gateway-smoke-result-v1',
            'task_class', 'CLASSIFICATION',
            'input_budget', 512,
            'output_budget', 64
        );

        result := llm.create_inference_request(
            payload, 'PM', agent_id
        );

        IF result->>'status'
            IS DISTINCT FROM 'REQUEST_CREATED'
        THEN
            RAISE EXCEPTION 'REQUEST_CREATION_FAILED';
        END IF;

        result := llm.reserve_local_inference(
            request_id,
            worker_id,
            128,
            input_hash
        );

        IF result->>'status'
            IS DISTINCT FROM 'INFERENCE_RESERVED'
        THEN
            RAISE EXCEPTION 'RESERVATION_FAILED: %', result;
        END IF;

        result := llm.prepare_local_cache(
            request_id, worker_id, NULL, NULL
        );

        IF result->>'status'
            IS DISTINCT FROM 'CACHE_POLICY_READY'
        THEN
            RAISE EXCEPTION 'CACHE_POLICY_FAILED: %', result;
        END IF;

        provider_policy :=
            (result->>'provider_policy_version')::INTEGER;

        IF test_no = 4 THEN
            UPDATE llm.result_cache c
            SET created_at = clock_timestamp() - INTERVAL '2 hours',
                expires_at = clock_timestamp() - INTERVAL '1 hour'
            WHERE c.project_id = p
                AND c.cache_key = repeat('c', 64);
        END IF;

        result := llm.prepare_local_cache(
            request_id,
            worker_id,
            cache_key,
            provider_policy
        );

        IF test_no IN (2, 3) THEN
            IF result->>'status'
                IS DISTINCT FROM 'CACHE_HIT_CANDIDATE'
                OR (result->'artifact'->>'artifact_id')::UUID
                    IS DISTINCT FROM first_artifact
            THEN
                RAISE EXCEPTION 'CACHE_LOOKUP_FAILED';
            END IF;
        END IF;

        IF test_no = 2 THEN
            BEGIN
                PERFORM llm.complete_cached_local_inference(
                    request_id,
                    worker_id,
                    input_hash,
                    first_artifact,
                    repeat('b', 64),
                    10
                );

                RAISE EXCEPTION 'INVALID_HASH_ACCEPTED';

            EXCEPTION WHEN raise_exception THEN
                IF SQLERRM <> 'CACHE_VERIFICATION_FAILED' THEN
                    RAISE;
                END IF;
            END;

            RAISE NOTICE
                'TEST 02 PASSED: Incorrect checksum rejected';

            result := llm.complete_cached_local_inference(
                request_id,
                worker_id,
                input_hash,
                first_artifact,
                content_hash,
                10
            );

            IF result->'cache_hit' IS DISTINCT FROM 'true'::JSONB
                OR (result->>'input_tokens')::INTEGER <> 0
                OR (result->>'output_tokens')::INTEGER <> 0
            THEN
                RAISE EXCEPTION 'CACHE_REUSE_FAILED';
            END IF;

            RAISE NOTICE
                'TEST 03 PASSED: Cache reused with zero LLM tokens';

        ELSE
            IF test_no = 3 THEN
                PERFORM llm.invalidate_local_cache(
                    request_id, worker_id, first_artifact
                );

                result := llm.prepare_local_cache(
                    request_id,
                    worker_id,
                    cache_key,
                    provider_policy
                );

                RAISE NOTICE
                    'TEST 04: Invalidated cache must not be reused';
            END IF;

            IF result->>'status'
                IS DISTINCT FROM 'CACHE_MISS'
            THEN
                RAISE EXCEPTION 'EXPECTED_CACHE_MISS: %', result;
            END IF;

            PERFORM llm.begin_local_inference(
                request_id, worker_id, input_hash
            );

            result := llm.complete_local_inference(
                request_id,
                worker_id,
                input_hash,
                model_version,
                jsonb_build_object(
                    'artifact_id', request_id,
                    'project_id', p,
                    'relative_path',
                        'artifacts/' || request_id || '.bin',
                    'content_hash', content_hash,
                    'file_size_bytes', 13
                ),
                32,
                8,
                100
            );

            IF result->'cache_stored'
                IS DISTINCT FROM 'true'::JSONB
            THEN
                RAISE EXCEPTION 'CACHE_STORAGE_FAILED';
            END IF;

            IF test_no = 1 THEN
                first_artifact := request_id;

                RAISE NOTICE
                    'TEST 01 PASSED: Cache miss and storage';

            ELSIF test_no = 3 THEN
                RAISE NOTICE
                    'TEST 04 PASSED: Invalidated cache replaced';

            ELSE
                RAISE NOTICE
                    'TEST 05 PASSED: Expired cache replaced';
            END IF;
        END IF;

        IF EXISTS (
            SELECT 1 FROM execution.slots
            WHERE execution_id = e
                AND kind = 'LOCAL'
        ) OR EXISTS (
            SELECT 1 FROM llm.cache_claims
            WHERE execution_id = e
                AND released_at IS NULL
        ) THEN
            RAISE EXCEPTION 'CACHE_RESOURCE_RELEASE_FAILED';
        END IF;

    END LOOP;

    IF (
        SELECT COUNT(*)
        FROM llm.requests q
        WHERE q.execution_id = e
            AND q.status = 'COMPLETED'
    ) <> 4 THEN
        RAISE EXCEPTION 'REQUEST_COMPLETION_COUNT_FAILED';
    END IF;

    RAISE NOTICE
        'TEST 06 PASSED: Cache claims and inference slots released';

    RAISE NOTICE 'ALL 6 DATABASE CACHE TESTS PASSED';
END;
$$;

ROLLBACK;
