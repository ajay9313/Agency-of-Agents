ALTER TABLE agents.roles
ADD COLUMN parent_role_type VARCHAR(20)
GENERATED ALWAYS AS (
    CASE
        WHEN parent_role_code IS NOT NULL THEN 'MAIN'
        ELSE NULL
    END
) STORED;

ALTER TABLE agents.roles
ADD CONSTRAINT uq_role_workflow_type
UNIQUE (workflow_code, role_code, role_type);

ALTER TABLE agents.roles
ADD CONSTRAINT fk_specialist_main_parent
FOREIGN KEY (workflow_code, parent_role_code, parent_role_type)
REFERENCES agents.roles(workflow_code, role_code, role_type);

ALTER TABLE tasks.tasks
ADD COLUMN priority SMALLINT NOT NULL DEFAULT 3
CHECK (priority BETWEEN 1 AND 5);

ALTER TABLE observability.logs
ADD COLUMN execution_id UUID;

ALTER TABLE observability.logs
ADD CONSTRAINT fk_log_execution
FOREIGN KEY (project_id, task_id, execution_id)
REFERENCES execution.leases(project_id, task_id, execution_id);

ALTER TABLE observability.logs
ADD CONSTRAINT chk_log_execution_task
CHECK (execution_id IS NULL OR task_id IS NOT NULL);

CREATE INDEX idx_projects_status
ON projects.projects(status);

CREATE INDEX idx_requests_project_status
ON projects.requests(project_id, status);

CREATE INDEX idx_requirements_project_status
ON projects.requirements(project_id, status);

CREATE INDEX idx_milestones_project
ON projects.milestones(project_id);

CREATE INDEX idx_tasks_project_status
ON tasks.tasks(project_id, status);

CREATE INDEX idx_tasks_parent
ON tasks.tasks(project_id, parent_task_id);

CREATE INDEX idx_tasks_priority_queue
ON tasks.tasks(priority, next_eligible_at, created_at)
WHERE status = 'PENDING';

CREATE INDEX idx_dependencies_prerequisite
ON tasks.dependencies(project_id, prerequisite_task_id);

CREATE INDEX idx_task_state_history
ON tasks.state_history(project_id, task_id, created_at);

CREATE INDEX idx_active_lease_expiry
ON execution.leases(expires_at)
WHERE released_at IS NULL;

CREATE INDEX idx_approvals_task
ON approvals.approvals(project_id, task_id);

CREATE INDEX idx_permissions_project
ON security.project_permissions(project_id, user_id);

CREATE INDEX idx_errors_correlation
ON observability.errors(correlation_id);

CREATE INDEX idx_logs_execution
ON observability.logs(execution_id);
