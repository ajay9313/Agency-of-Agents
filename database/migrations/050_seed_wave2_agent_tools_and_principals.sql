-- Migration 050: Seed Wave-2 Core Engineering (FE, BE, DB, QA) Tool Grants and WF-05/WF-06/WF-09/WF-10 Principals

BEGIN;

-- 1. Seed Wave-2 specialist and DBA tool grants (least-privilege)
INSERT INTO agents.role_tools (role_code, tool_code, is_allowed, restrictions)
VALUES
-- FE specialists (WF-05; FE main already seeded in 048)
('FE-01', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('FE-01', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('FE-01', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('FE-01', 'git.status',           TRUE, '{}'::jsonb),
('FE-01', 'git.diff',             TRUE, '{}'::jsonb),
('FE-01', 'git.commit',           TRUE, '{}'::jsonb),
('FE-01', 'pytest.run',           TRUE, '{}'::jsonb),
('FE-02', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('FE-02', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('FE-02', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('FE-02', 'git.status',           TRUE, '{}'::jsonb),
('FE-02', 'git.diff',             TRUE, '{}'::jsonb),
('FE-02', 'git.commit',           TRUE, '{}'::jsonb),
('FE-02', 'pytest.run',           TRUE, '{}'::jsonb),
('FE-03', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('FE-03', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('FE-03', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('FE-03', 'git.status',           TRUE, '{}'::jsonb),
('FE-03', 'git.diff',             TRUE, '{}'::jsonb),
('FE-03', 'git.commit',           TRUE, '{}'::jsonb),
('FE-03', 'pytest.run',           TRUE, '{}'::jsonb),
-- BE specialists (WF-06; BE main already seeded in 048)
('BE-01', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('BE-01', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('BE-01', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('BE-01', 'git.status',           TRUE, '{}'::jsonb),
('BE-01', 'git.diff',             TRUE, '{}'::jsonb),
('BE-01', 'git.commit',           TRUE, '{}'::jsonb),
('BE-01', 'pytest.run',           TRUE, '{}'::jsonb),
('BE-02', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('BE-02', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('BE-02', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('BE-02', 'git.status',           TRUE, '{}'::jsonb),
('BE-02', 'git.diff',             TRUE, '{}'::jsonb),
('BE-02', 'git.commit',           TRUE, '{}'::jsonb),
('BE-02', 'pytest.run',           TRUE, '{}'::jsonb),
('BE-03', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('BE-03', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('BE-03', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('BE-03', 'git.status',           TRUE, '{}'::jsonb),
('BE-03', 'git.diff',             TRUE, '{}'::jsonb),
('BE-03', 'git.commit',           TRUE, '{}'::jsonb),
('BE-03', 'pytest.run',           TRUE, '{}'::jsonb),
-- DB main & specialists (WF-09; DB-01 Schema Design writes docs only)
('DB',    'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DB',    'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DB',    'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DB',    'git.status',           TRUE, '{}'::jsonb),
('DB',    'git.diff',             TRUE, '{}'::jsonb),
('DB',    'git.commit',           TRUE, '{}'::jsonb),
('DB',    'pytest.run',           TRUE, '{}'::jsonb),
('DB-01', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DB-01', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DB-01', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('DB-01', 'git.status',           TRUE, '{}'::jsonb),
('DB-01', 'git.diff',             TRUE, '{}'::jsonb),
('DB-02', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DB-02', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DB-02', 'workspace.write_file', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('DB-02', 'git.status',           TRUE, '{}'::jsonb),
('DB-02', 'git.diff',             TRUE, '{}'::jsonb),
('DB-02', 'git.commit',           TRUE, '{}'::jsonb),
('DB-02', 'pytest.run',           TRUE, '{}'::jsonb),
-- QA specialists (WF-10; QA main already seeded in 048; writes tests & docs only)
('QA-01', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees","uploads"]}'::jsonb),
('QA-01', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees","uploads"]}'::jsonb),
('QA-01', 'workspace.write_file', TRUE, '{"allowed_subdirs":["tests","docs"]}'::jsonb),
('QA-01', 'git.status',           TRUE, '{}'::jsonb),
('QA-01', 'git.diff',             TRUE, '{}'::jsonb),
('QA-01', 'pytest.run',           TRUE, '{}'::jsonb),
('QA-02', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees","uploads"]}'::jsonb),
('QA-02', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees","uploads"]}'::jsonb),
('QA-02', 'workspace.write_file', TRUE, '{"allowed_subdirs":["tests","docs"]}'::jsonb),
('QA-02', 'git.status',           TRUE, '{}'::jsonb),
('QA-02', 'git.diff',             TRUE, '{}'::jsonb),
('QA-02', 'pytest.run',           TRUE, '{}'::jsonb)
ON CONFLICT (role_code, tool_code) DO UPDATE
SET is_allowed = EXCLUDED.is_allowed,
    restrictions = EXCLUDED.restrictions,
    updated_at = now();

-- 2. Register WF-05, WF-06, WF-09, and WF-10 workflow principals
INSERT INTO agents.workflow_principals (database_role, workflow_code)
VALUES
    ('agency_agent_wf05', 'WF-05'),
    ('agency_agent_wf06', 'WF-06'),
    ('agency_agent_wf09', 'WF-09'),
    ('agency_agent_wf10', 'WF-10')
ON CONFLICT (database_role) DO NOTHING;

-- 3. Grant identical least-privilege execution function rights if roles exist
DO $$
DECLARE
    v_role TEXT;
BEGIN
    FOREACH v_role IN ARRAY ARRAY[
        'agency_agent_wf05',
        'agency_agent_wf06',
        'agency_agent_wf09',
        'agency_agent_wf10'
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

COMMIT;
