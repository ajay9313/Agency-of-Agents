CREATE TABLE tasks.dependency_graph_guard (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE
        CHECK (singleton),
    revision BIGINT NOT NULL DEFAULT 0
);

INSERT INTO tasks.dependency_graph_guard(singleton)
VALUES (TRUE);

CREATE FUNCTION tasks.enforce_acyclic_graph()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_project UUID;
    v_source UUID;
    v_target UUID;
    has_cycle BOOLEAN;
BEGIN
    v_project := NEW.project_id;

    IF TG_TABLE_NAME = 'tasks' THEN
        IF NEW.parent_task_id IS NULL THEN
            RETURN NEW;
        END IF;

        v_source := NEW.parent_task_id;
        v_target := NEW.task_id;
    ELSE
        v_source := NEW.task_id;
        v_target := NEW.prerequisite_task_id;
    END IF;

    UPDATE tasks.dependency_graph_guard
    SET revision = revision + 1
    WHERE singleton = TRUE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'DEPENDENCY_GUARD_MISSING';
    END IF;

    WITH RECURSIVE edges(src, dst) AS (
        SELECT task_id, prerequisite_task_id
        FROM tasks.dependencies
        WHERE project_id = v_project

        UNION ALL

        SELECT parent_task_id, task_id
        FROM tasks.tasks
        WHERE project_id = v_project
            AND parent_task_id IS NOT NULL
    ),
    reachable(id) AS (
        SELECT v_target

        UNION

        SELECT e.dst
        FROM edges e
        JOIN reachable r ON e.src = r.id
    )
    SELECT EXISTS (
        SELECT 1
        FROM reachable
        WHERE id = v_source
    )
    INTO has_cycle;

    IF has_cycle THEN
        RAISE EXCEPTION 'DEPENDENCY_CYCLE'
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_validate_dependency_graph
AFTER INSERT OR UPDATE OF
    project_id, task_id, prerequisite_task_id
ON tasks.dependencies
FOR EACH ROW
EXECUTE FUNCTION tasks.enforce_acyclic_graph();

CREATE TRIGGER trg_validate_parent_graph
AFTER INSERT OR UPDATE OF
    project_id, task_id, parent_task_id
ON tasks.tasks
FOR EACH ROW
EXECUTE FUNCTION tasks.enforce_acyclic_graph();
