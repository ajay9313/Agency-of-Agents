-- Migration 049: Seed Wave-1 Specialist & Client Services Tool Grants and WF-02..WF-04 Principals

BEGIN;

-- 1. Seed Wave-1 specialist and Client Services tool grants (least-privilege)
INSERT INTO agents.role_tools (role_code, tool_code, is_allowed, restrictions)
VALUES
-- PM specialists (WF-01)
('PM-01', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","uploads","artifacts"]}'::jsonb),
('PM-01', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","uploads"]}'::jsonb),
('PM-01', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('PM-02', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","uploads","artifacts"]}'::jsonb),
('PM-02', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","uploads"]}'::jsonb),
('PM-02', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
-- TL specialists (WF-02)
('TL-01', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('TL-01', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('TL-01', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('TL-01', 'git.status',           TRUE, '{}'::jsonb),
('TL-01', 'git.diff',             TRUE, '{}'::jsonb),
('TL-02', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('TL-02', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests","worktrees"]}'::jsonb),
('TL-02', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('TL-02', 'git.status',           TRUE, '{}'::jsonb),
('TL-02', 'git.diff',             TRUE, '{}'::jsonb),
-- SA specialists (WF-03; SA-02 reviewer is read-only)
('SA-01', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests"]}'::jsonb),
('SA-01', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests"]}'::jsonb),
('SA-01', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('SA-01', 'git.status',           TRUE, '{}'::jsonb),
('SA-01', 'git.diff',             TRUE, '{}'::jsonb),
('SA-02', 'workspace.list_files', TRUE, '{"allowed_subdirs":["repository","docs","tests"]}'::jsonb),
('SA-02', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["repository","docs","tests"]}'::jsonb),
('SA-02', 'git.status',           TRUE, '{}'::jsonb),
('SA-02', 'git.diff',             TRUE, '{}'::jsonb),
-- CS main & specialists (WF-04; isolated from repository/ source code)
('CS',    'workspace.list_files', TRUE, '{"allowed_subdirs":["docs","uploads","artifacts"]}'::jsonb),
('CS',    'workspace.read_file',  TRUE, '{"allowed_subdirs":["docs","uploads"]}'::jsonb),
('CS',    'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('CS-01', 'workspace.list_files', TRUE, '{"allowed_subdirs":["docs","uploads"]}'::jsonb),
('CS-01', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["docs","uploads"]}'::jsonb),
('CS-01', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb),
('CS-02', 'workspace.list_files', TRUE, '{"allowed_subdirs":["docs","uploads"]}'::jsonb),
('CS-02', 'workspace.read_file',  TRUE, '{"allowed_subdirs":["docs","uploads"]}'::jsonb),
('CS-02', 'workspace.write_file', TRUE, '{"allowed_subdirs":["docs"]}'::jsonb)
ON CONFLICT (role_code, tool_code) DO UPDATE
SET is_allowed = EXCLUDED.is_allowed,
    restrictions = EXCLUDED.restrictions,
    updated_at = now();

-- 2. Register WF-02, WF-03, and WF-04 workflow principals
INSERT INTO agents.workflow_principals (database_role, workflow_code)
VALUES
    ('agency_agent_wf02', 'WF-02'),
    ('agency_agent_wf03', 'WF-03'),
    ('agency_agent_wf04', 'WF-04')
ON CONFLICT (database_role) DO NOTHING;

-- 3. Grant identical least-privilege execution function rights if roles exist
DO $$
DECLARE
    v_role TEXT;
BEGIN
    FOREACH v_role IN ARRAY ARRAY['agency_agent_wf02', 'agency_agent_wf03', 'agency_agent_wf04']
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