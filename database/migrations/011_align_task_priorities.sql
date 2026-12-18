ALTER TABLE tasks.tasks
DROP CONSTRAINT tasks_priority_check;

ALTER TABLE tasks.tasks
ALTER COLUMN priority DROP DEFAULT;

UPDATE tasks.tasks
SET priority = CASE priority
    WHEN 1 THEN 100
    WHEN 2 THEN 75
    WHEN 3 THEN 50
    WHEN 4 THEN 25
    WHEN 5 THEN 25
END;

ALTER TABLE tasks.tasks
ALTER COLUMN priority SET DEFAULT 50;

ALTER TABLE tasks.tasks
ADD CONSTRAINT tasks_priority_check
CHECK (priority IN (25, 50, 75, 100));

DROP INDEX tasks.idx_tasks_priority_queue;

CREATE INDEX idx_tasks_priority_queue
ON tasks.tasks(
    priority DESC,
    next_eligible_at,
    created_at
)
WHERE status = 'PENDING';
