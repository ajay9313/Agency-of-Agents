INSERT INTO agents.workflows (workflow_code, name)
VALUES
    ('WF-00', 'Central Orchestrator'),
    ('WF-01', 'Project Manager'),
    ('WF-02', 'Team Lead'),
    ('WF-03', 'Software Architect'),
    ('WF-04', 'Client Services'),
    ('WF-05', 'Frontend'),
    ('WF-06', 'Backend'),
    ('WF-07', 'Mobile Application'),
    ('WF-08', 'DevOps'),
    ('WF-09', 'DBA'),
    ('WF-10', 'QA and Testing'),
    ('WF-11', 'Security'),
    ('WF-12', 'RCA'),
    ('WF-13', 'Global Error Handler');

INSERT INTO agents.roles
    (role_code, workflow_code, name, role_type)
VALUES
    ('PM', 'WF-01', 'Project Manager', 'MAIN'),
    ('TL', 'WF-02', 'Team Lead', 'MAIN'),
    ('SA', 'WF-03', 'Software Architect', 'MAIN'),
    ('CS', 'WF-04', 'Client Services', 'MAIN'),
    ('FE', 'WF-05', 'Frontend', 'MAIN'),
    ('BE', 'WF-06', 'Backend', 'MAIN'),
    ('MA', 'WF-07', 'Mobile Application', 'MAIN'),
    ('DO', 'WF-08', 'DevOps', 'MAIN'),
    ('DB', 'WF-09', 'DBA', 'MAIN'),
    ('QA', 'WF-10', 'QA and Testing', 'MAIN'),
    ('SE', 'WF-11', 'Security', 'MAIN'),
    ('RC', 'WF-12', 'RCA', 'MAIN');

INSERT INTO agents.roles
    (role_code, workflow_code, parent_role_code, name, role_type)
VALUES
    ('PM-01', 'WF-01', 'PM', 'Planning', 'SPECIALIST'),
    ('PM-02', 'WF-01', 'PM', 'Progress Tracking', 'SPECIALIST'),

    ('TL-01', 'WF-02', 'TL', 'Task Breakdown', 'SPECIALIST'),
    ('TL-02', 'WF-02', 'TL', 'Dependency Management', 'SPECIALIST'),

    ('SA-01', 'WF-03', 'SA', 'System Design', 'SPECIALIST'),
    ('SA-02', 'WF-03', 'SA', 'Design Review', 'SPECIALIST'),

    ('CS-01', 'WF-04', 'CS', 'Requirements', 'SPECIALIST'),
    ('CS-02', 'WF-04', 'CS', 'Clarification', 'SPECIALIST'),

    ('FE-01', 'WF-05', 'FE', 'UI and Components', 'SPECIALIST'),
    ('FE-02', 'WF-05', 'FE', 'Client Logic', 'SPECIALIST'),
    ('FE-03', 'WF-05', 'FE', 'API Integration', 'SPECIALIST'),

    ('BE-01', 'WF-06', 'BE', 'API Development', 'SPECIALIST'),
    ('BE-02', 'WF-06', 'BE', 'Business Logic', 'SPECIALIST'),
    ('BE-03', 'WF-06', 'BE', 'Data Access', 'SPECIALIST'),

    ('MA-01', 'WF-07', 'MA', 'Responsive Layout', 'SPECIALIST'),
    ('MA-02', 'WF-07', 'MA', 'Mobile Usability', 'SPECIALIST'),

    ('DO-01', 'WF-08', 'DO', 'Build and Configuration', 'SPECIALIST'),
    ('DO-02', 'WF-08', 'DO', 'Local Release', 'SPECIALIST'),

    ('DB-01', 'WF-09', 'DB', 'Schema Design', 'SPECIALIST'),
    ('DB-02', 'WF-09', 'DB', 'Migration and Persistence', 'SPECIALIST'),

    ('QA-01', 'WF-10', 'QA', 'Test Design', 'SPECIALIST'),
    ('QA-02', 'WF-10', 'QA', 'Test Execution', 'SPECIALIST'),

    ('SE-01', 'WF-11', 'SE', 'Code and Secret Scanning', 'SPECIALIST'),
    ('SE-02', 'WF-11', 'SE', 'Security Review', 'SPECIALIST'),

    ('RC-01', 'WF-12', 'RC', 'Failure Investigation', 'SPECIALIST'),
    ('RC-02', 'WF-12', 'RC', 'Security Findings Review', 'SPECIALIST');
