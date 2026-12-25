-- Migration 051: Seed Mobile (MA) and DevOps (DO) Specialist Tool Grants and WF-07/WF-08 Principals

BEGIN;

INSERT INTO agents.role_tools (role_code, tool_code, is_allowed, restrictions)
VALUES
('MA',    'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('MA',    'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('MA',    'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('MA',    'git.status',           TRUE, '{}'::jsonb),
('MA',    'git.diff',             TRUE, '{}'::jsonb),
('MA',    'git.commit',           TRUE, '{}'::jsonb),
('MA',    'pytest.run',           TRUE, '{}'::jsonb),
('MA-01', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('MA-01', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('MA-01', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('MA-01', 'git.status',           TRUE, '{}'::jsonb),
('MA-01', 'git.diff',             TRUE, '{}'::jsonb),
('MA-01', 'git.commit',           TRUE, '{}'::jsonb),
('MA-01', 'pytest.run',           TRUE, '{}'::jsonb),
('MA-02', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('MA-02', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('MA-02', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('MA-02', 'git.status',           TRUE, '{}'::jsonb),
('MA-02', 'git.diff',             TRUE, '{}'::jsonb),
('MA-02', 'git.commit',           TRUE, '{}'::jsonb),
('MA-02', 'pytest.run',           TRUE, '{}'::jsonb),
('DO-01', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DO-01', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DO-01', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","worktrees"]}'::jsonb),
('DO-01', 'git.status',           TRUE, '{}'::jsonb),
('DO-01', 'git.diff',             TRUE, '{}'::jsonb),
('DO-01', 'git.commit',           TRUE, '{}'::jsonb),
('DO-01', 'pytest.run',           TRUE, '{}'::jsonb),
('DO-02', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DO-02', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DO-02', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","worktrees"]}'::jsonb),
('DO-02', 'git.status',           TRUE, '{}'::jsonb),
('DO-02', 'git.diff',             TRUE, '{}'::jsonb),
('DO-02', 'git.commit',           TRUE, '{}'::jsonb),
('DO-02', 'pytest.run',           TRUE, '{}'::jsonb)
ON CONFLICT (role_code, tool_code) DO UPDATE
SET is_allowed = EXCLUDED.is_allowed,
    restrictions = EXCLUDED.restrictions,
    updated_at = now();

INSERT INTO agents.workflow_principals (database_role, workflow_code)
VALUES
    ('agency_agent_wf07', 'WF-07'),
    ('agency_agent_wf08', 'WF-08')
ON CONFLICT (database_role) DO NOTHING;

DO $$
DECLARE
    v_role TEXT;
BEGIN
    FOREACH v_role IN ARRAY ARRAY[
        'agency_agent_wf07',
        'agency_agent_wf08'
    ]
    LOOP
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_role) THEN
            EXECUTE format('GRANT USAGE ON SCHEMA execution TO %I', v_role);
            EXECUTE format(
                'GRANT EXECUTE ON FUNCTION execution.authorize_agent_start(JSONB, TEXT, TEXT) TO %I',
                v_role
            );
            EXECUTE format(
                'GRANT EXECUTE ON FUNCTION execution.renew_agent_workflow_lease(UUID, BIGINT, TEXT, TEXT) TO %I',
                v_role
            );
        END IF;
    END LOOP;
END;
$$;

UPDATE agents.roles
SET is_enabled = TRUE
WHERE role_code IN ('MA', 'MA-01', 'MA-02', 'DO', 'DO-01', 'DO-02');

COMMIT;
