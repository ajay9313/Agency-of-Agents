BEGIN;

DO $$
DECLARE
    p UUID;
    a UUID;
    b UUID;
    c UUID;
    extra_task UUID;
    i INTEGER;
BEGIN
    INSERT INTO projects.projects(name)
    VALUES ('Queue Validation Test')
    RETURNING project_id INTO p;

    INSERT INTO tasks.tasks(project_id, title, instruction)
    VALUES (p, 'Task A', 'Test')
    RETURNING task_id INTO a;

    INSERT INTO tasks.tasks(project_id, title, instruction)
    VALUES (p, 'Task B', 'Test')
    RETURNING task_id INTO b;

    INSERT INTO tasks.tasks(
        project_id, parent_task_id, title, instruction
    )
    VALUES (p, b, 'Specialist Task', 'Test')
    RETURNING task_id INTO c;

    INSERT INTO tasks.dependencies
        (project_id, task_id, prerequisite_task_id)
    VALUES (p, b, a);

    BEGIN
        INSERT INTO tasks.dependencies
            (project_id, task_id, prerequisite_task_id)
        VALUES (p, a, b);

        RAISE EXCEPTION 'TEST 01 FAILED';
    EXCEPTION WHEN check_violation THEN
        IF SQLERRM <> 'DEPENDENCY_CYCLE' THEN
            RAISE;
        END IF;

        RAISE NOTICE 'TEST 01 PASSED: Dependency cycle rejected';
    END;

    BEGIN
        INSERT INTO tasks.dependencies
            (project_id, task_id, prerequisite_task_id)
        VALUES (p, c, b);

        RAISE EXCEPTION 'TEST 02 FAILED';
    EXCEPTION WHEN check_violation THEN
        IF SQLERRM <> 'DEPENDENCY_CYCLE' THEN
            RAISE;
        END IF;

        RAISE NOTICE 'TEST 02 PASSED: Parent-specialist cycle rejected';
    END;

    UPDATE tasks.tasks
    SET status = 'PENDING'
    WHERE task_id = b;

    RAISE NOTICE 'TEST 03 PASSED: Valid state transition';

    BEGIN
        UPDATE tasks.tasks
        SET status = 'COMPLETED'
        WHERE task_id = b;

        RAISE EXCEPTION 'TEST 04 FAILED';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM NOT LIKE 'INVALID_TASK_TRANSITION:%' THEN
            RAISE;
        END IF;

        RAISE NOTICE 'TEST 04 PASSED: Invalid state transition rejected';
    END;

    IF (
        SELECT COUNT(*)
        FROM tasks.state_history
        WHERE task_id = b
    ) <> 2 THEN
        RAISE EXCEPTION 'TEST 05 FAILED';
    END IF;

    RAISE NOTICE 'TEST 05 PASSED: State history recorded';

    IF NOT EXISTS (
        SELECT 1
        FROM tasks.queue_preview
        WHERE task_id = b
            AND NOT dependencies_ready
    ) THEN
        RAISE EXCEPTION 'TEST 06 FAILED';
    END IF;

    RAISE NOTICE 'TEST 06 PASSED: Unfinished dependency detected';

    FOR i IN 1..99 LOOP
        INSERT INTO tasks.tasks(
            project_id, title, instruction
        )
        VALUES (p, 'Queue Test', 'Test')
        RETURNING task_id INTO extra_task;

        UPDATE tasks.tasks
        SET status = 'PENDING'
        WHERE task_id = extra_task;
    END LOOP;

    INSERT INTO tasks.tasks(
        project_id, title, instruction
    )
    VALUES (p, 'Overflow Test', 'Test')
    RETURNING task_id INTO extra_task;

    BEGIN
        UPDATE tasks.tasks
        SET status = 'PENDING'
        WHERE task_id = extra_task;

        RAISE EXCEPTION 'TEST 07 FAILED';
    EXCEPTION WHEN check_violation THEN
        IF SQLERRM <> 'PROJECT_QUEUE_LIMIT_REACHED' THEN
            RAISE;
        END IF;

        RAISE NOTICE 'TEST 07 PASSED: Project queue limit enforced';
    END;

    RAISE NOTICE 'ALL 7 TESTS PASSED';
END;
$$;

ROLLBACK;
