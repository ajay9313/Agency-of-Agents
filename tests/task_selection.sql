BEGIN;

DO $$
DECLARE
    p UUID := gen_random_uuid();
    low_task UUID := gen_random_uuid();
    high_task UUID := gen_random_uuid();
    blocked_task UUID := gen_random_uuid();
    future_task UUID := gen_random_uuid();
    expired_task UUID := gen_random_uuid();
    disabled_task UUID := gen_random_uuid();
    parent_task UUID := gen_random_uuid();
    selected_task UUID;
BEGIN
    IF EXISTS (
        SELECT 1 FROM tasks.tasks
        WHERE status = 'PENDING'
    ) OR EXISTS (
        SELECT 1 FROM execution.dispatch_control
        WHERE enabled
    ) THEN
        RAISE EXCEPTION 'TEST_REQUIRES_IDLE_SYSTEM';
    END IF;

    INSERT INTO projects.projects(project_id, name)
    VALUES (p, 'Task Selection Test');

    UPDATE agents.workflows
    SET is_enabled = TRUE,
        n8n_workflow_id = 'TEST-' || p::TEXT
    WHERE workflow_code = 'WF-01';

    UPDATE agents.roles
    SET is_enabled = TRUE
    WHERE role_code = 'PM';

    UPDATE agents.roles
    SET is_enabled = FALSE
    WHERE role_code = 'FE';

    INSERT INTO tasks.tasks (
        task_id, project_id, title, instruction,
        assigned_role_code, priority
    )
    VALUES
        (low_task, p, 'Low Priority', 'Test', 'PM', 25),
        (high_task, p, 'High Priority', 'Test', 'PM', 75),
        (blocked_task, p, 'Dependency Test', 'Test', 'PM', 100),
        (future_task, p, 'Future Task', 'Test', 'PM', 100),
        (expired_task, p, 'Expired Task', 'Test', 'PM', 100),
        (disabled_task, p, 'Disabled Agent', 'Test', 'FE', 100),
        (parent_task, p, 'Parent Task', 'Test', 'PM', 100);

    INSERT INTO tasks.tasks (
        project_id, parent_task_id, title, instruction
    )
    VALUES (p, parent_task, 'Unfinished Subtask', 'Test');

    INSERT INTO tasks.dependencies (
        project_id, task_id, prerequisite_task_id
    )
    VALUES (p, blocked_task, low_task);

    UPDATE tasks.tasks
    SET status = 'PENDING'
    WHERE project_id = p
        AND parent_task_id IS NULL;

    UPDATE tasks.tasks
    SET next_eligible_at = NOW() + INTERVAL '1 hour'
    WHERE task_id = future_task;

    UPDATE tasks.tasks
    SET deadline_at = NOW() - INTERVAL '1 hour'
    WHERE task_id = expired_task;

    IF tasks.refresh_queue_eligibility() <> 2 THEN
        RAISE EXCEPTION 'TEST 01 FAILED';
    END IF;

    IF (
        SELECT COUNT(*)
        FROM tasks.queue_readiness
        WHERE project_id = p AND is_ready
    ) <> 2 THEN
        RAISE EXCEPTION 'TEST 01 FAILED';
    END IF;

    RAISE NOTICE 'TEST 01 PASSED: Eligible tasks identified';

    SELECT task_id INTO selected_task
    FROM tasks.select_next_task();

    IF selected_task IS DISTINCT FROM high_task THEN
        RAISE EXCEPTION 'TEST 02 FAILED';
    END IF;

    RAISE NOTICE 'TEST 02 PASSED: Higher priority selected';

    IF tasks.refresh_queue_eligibility() <> 0 THEN
        RAISE EXCEPTION 'TEST 03 FAILED';
    END IF;

    RAISE NOTICE 'TEST 03 PASSED: Waiting time preserved';

    UPDATE tasks.tasks
    SET eligible_since = NOW() - INTERVAL '60 minutes'
    WHERE task_id = low_task;

    SELECT task_id INTO selected_task
    FROM tasks.select_next_task();

    IF selected_task IS DISTINCT FROM low_task THEN
        RAISE EXCEPTION 'TEST 04 FAILED';
    END IF;

    RAISE NOTICE 'TEST 04 PASSED: Priority aging works';

    UPDATE tasks.tasks
    SET operational_class = 1
    WHERE task_id = high_task;

    SELECT task_id INTO selected_task
    FROM tasks.select_next_task();

    IF selected_task IS DISTINCT FROM high_task THEN
        RAISE EXCEPTION 'TEST 05 FAILED';
    END IF;

    RAISE NOTICE 'TEST 05 PASSED: Operational importance respected';

    IF EXISTS (
        SELECT 1
        FROM tasks.queue_readiness
        WHERE task_id IN (
            blocked_task,
            future_task,
            expired_task,
            disabled_task,
            parent_task
        )
        AND is_ready
    ) THEN
        RAISE EXCEPTION 'TEST 06 FAILED';
    END IF;

    RAISE NOTICE 'TEST 06 PASSED: Ineligible tasks excluded';

    UPDATE agents.roles
    SET is_enabled = FALSE
    WHERE role_code = 'PM';

    PERFORM tasks.refresh_queue_eligibility();

    IF EXISTS (
        SELECT 1 FROM tasks.select_next_task()
    ) THEN
        RAISE EXCEPTION 'TEST 07 FAILED';
    END IF;

    RAISE NOTICE 'TEST 07 PASSED: Disabled agents receive no tasks';

    RAISE NOTICE 'ALL 7 TASK SELECTION TESTS PASSED';
END;
$$;

ROLLBACK;
