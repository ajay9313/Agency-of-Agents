-- Migration 052: Seed Security (SE) and RCA (RC) Specialist Tool Grants, WF-11/WF-12 Principals, and Role Enablement

BEGIN;

INSERT INTO agents.role_tools (role_code, tool_code, is_allowed, restrictions)
VALUES
('SE',    'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('SE',    'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('SE',    'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('SE',    'git.status',           TRUE, '{}'::jsonb),
('SE',    'git.diff',             TRUE, '{}'::jsonb),
('SE-01', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('SE-01', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('SE-01', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('SE-01', 'git.status',           TRUE, '{}'::jsonb),
('SE-01', 'git.diff',             TRUE, '{}'::jsonb),
('SE-02', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('SE-02', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('SE-02', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('SE-02', 'git.status',           TRUE, '{}'::jsonb),
('SE-02', 'git.diff',             TRUE, '{}'::jsonb),
('RC',    'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('RC',    'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('RC',    'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('RC',    'git.status',           TRUE, '{}'::jsonb),
('RC',    'git.diff',             TRUE, '{}'::jsonb),
('RC',    'pytest.run',           TRUE, '{}'::jsonb),
('RC-01', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('RC-01', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('RC-01', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('RC-01', 'git.status',           TRUE, '{}'::jsonb),
('RC-01', 'git.diff',             TRUE, '{}'::jsonb),
('RC-01', 'pytest.run',           TRUE, '{}'::jsonb),
('RC-02', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('RC-02', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('RC-02', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('RC-02', 'git.status',           TRUE, '{}'::jsonb),
('RC-02', 'git.diff',             TRUE, '{}'::jsonb)
ON CONFLICT (role_code, tool_code) DO UPDATE
SET is_allowed = EXCLUDED.is_allowed,
    restrictions = EXCLUDED.restrictions,
    updated_at = now();

INSERT INTO agents.workflow_principals (database_role, workflow_code)
VALUES
    ('agency_agent_wf11', 'WF-11'),
    ('agency_agent_wf12', 'WF-12')
ON CONFLICT (database_role) DO NOTHING;

DO $$
DECLARE
    v_role TEXT;
BEGIN
    FOREACH v_role IN ARRAY ARRAY[
        'agency_agent_wf11',
        'agency_agent_wf12'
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
WHERE role_code IN ('SE', 'SE-01', 'SE-02', 'RC', 'RC-01', 'RC-02');

COMMIT;
