BEGIN;

DO $$
DECLARE
    p1 UUID;
    p2 UUID;
    t1 UUID;
    t2 UUID;
    t3 UUID;
BEGIN
    INSERT INTO projects.projects(name)
    VALUES ('Integrity Test Project A')
    RETURNING project_id INTO p1;

    INSERT INTO projects.projects(name)
    VALUES ('Integrity Test Project B')
    RETURNING project_id INTO p2;

    RAISE NOTICE 'TEST 01 PASSED: Project creation';

    INSERT INTO tasks.tasks(project_id, title, instruction)
    VALUES (p1, 'Task A', 'Integrity test')
    RETURNING task_id INTO t1;

    INSERT INTO tasks.tasks(project_id, title, instruction)
    VALUES (p1, 'Task B', 'Integrity test')
    RETURNING task_id INTO t2;

    INSERT INTO tasks.tasks(project_id, title, instruction)
    VALUES (p2, 'Task C', 'Integrity test')
    RETURNING task_id INTO t3;

    RAISE NOTICE 'TEST 02 PASSED: Task creation';

    INSERT INTO tasks.dependencies
        (project_id, task_id, prerequisite_task_id)
    VALUES (p1, t2, t1);

    RAISE NOTICE 'TEST 03 PASSED: Valid dependency';

    BEGIN
        INSERT INTO tasks.dependencies
            (project_id, task_id, prerequisite_task_id)
        VALUES (p1, t1, t3);

        RAISE EXCEPTION 'TEST 04 FAILED';
    EXCEPTION WHEN foreign_key_violation THEN
        RAISE NOTICE 'TEST 04 PASSED: Cross-project dependency rejected';
    END;

    BEGIN
        INSERT INTO tasks.dependencies
            (project_id, task_id, prerequisite_task_id)
        VALUES (p1, t1, t1);

        RAISE EXCEPTION 'TEST 05 FAILED';
    EXCEPTION WHEN check_violation THEN
        RAISE NOTICE 'TEST 05 PASSED: Self-dependency rejected';
    END;

    BEGIN
        UPDATE tasks.tasks SET priority = 10
        WHERE task_id = t1;

        RAISE EXCEPTION 'TEST 06 FAILED';
    EXCEPTION WHEN check_violation THEN
        RAISE NOTICE 'TEST 06 PASSED: Invalid priority rejected';
    END;

    INSERT INTO projects.requests
        (project_id, request_type, request_content,
         source_channel, idempotency_key)
    VALUES (p1, 'TEST', 'Test request', 'API', 'test-key');

    BEGIN
        INSERT INTO projects.requests
            (project_id, request_type, request_content,
             source_channel, idempotency_key)
        VALUES (p1, 'TEST', 'Test request', 'API', 'test-key');

        RAISE EXCEPTION 'TEST 07 FAILED';
    EXCEPTION WHEN unique_violation THEN
        RAISE NOTICE 'TEST 07 PASSED: Duplicate request rejected';
    END;

    BEGIN
        INSERT INTO agents.roles
            (role_code, workflow_code, parent_role_code,
             name, role_type)
        VALUES
            ('TEST-NESTED', 'WF-01', 'PM-01',
             'Invalid Specialist', 'SPECIALIST');

        RAISE EXCEPTION 'TEST 08 FAILED';
    EXCEPTION WHEN foreign_key_violation THEN
        RAISE NOTICE 'TEST 08 PASSED: Invalid hierarchy rejected';
    END;

    BEGIN
        UPDATE tasks.tasks
        SET assigned_role_code = 'NONEXISTENT-AGENT'
        WHERE task_id = t1;

        RAISE EXCEPTION 'TEST 09 FAILED';
    EXCEPTION WHEN foreign_key_violation THEN
        RAISE NOTICE 'TEST 09 PASSED: Invalid agent rejected';
    END;

    INSERT INTO memory.records
        (project_id, task_id, source_ref, memory_type,
         title, content, created_by)
    VALUES
        (p1, t1, 'TEST', 'SEMANTIC',
         'Database Test', 'PostgreSQL integrity verification',
         'TEST');

    IF EXISTS (
        SELECT 1 FROM memory.records
        WHERE project_id = p1
        AND search_vector @@ plainto_tsquery(
            'simple', 'integrity'
        )
    ) THEN
        RAISE NOTICE 'TEST 10 PASSED: Full-text search';
    ELSE
        RAISE EXCEPTION 'TEST 10 FAILED';
    END IF;

    RAISE NOTICE 'ALL 10 DATABASE INTEGRITY TESTS PASSED';
END;
$$;

ROLLBACK;
