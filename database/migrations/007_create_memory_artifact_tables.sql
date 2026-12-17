CREATE TABLE artifacts.artifacts (
    artifact_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    artifact_key UUID NOT NULL DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL
        REFERENCES projects.projects(project_id),
    task_id UUID,
    artifact_type VARCHAR(50) NOT NULL,
    name VARCHAR(255) NOT NULL,
    relative_path TEXT NOT NULL,
    content_hash VARCHAR(64) NOT NULL
        CHECK (content_hash ~ '^[a-f0-9]{64}$'),
    file_size_bytes BIGINT NOT NULL
        CHECK (file_size_bytes >= 0),
    git_commit TEXT,
    version INTEGER NOT NULL DEFAULT 1
        CHECK (version > 0),
    validation_status VARCHAR(30) NOT NULL DEFAULT 'PENDING'
        CHECK (validation_status IN (
            'PENDING', 'VALIDATED', 'REJECTED', 'INVALIDATED'
        )),
    created_by VARCHAR(100) NOT NULL,
    change_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    validated_at TIMESTAMPTZ,
    UNIQUE (project_id, artifact_id),
    UNIQUE (project_id, artifact_key, version),
    FOREIGN KEY (project_id, task_id)
        REFERENCES tasks.tasks(project_id, task_id),
    CHECK (length(trim(relative_path)) > 0)
);

CREATE TABLE memory.records (
    memory_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    memory_key UUID NOT NULL DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL
        REFERENCES projects.projects(project_id),
    task_id UUID,
    role_code VARCHAR(50)
        REFERENCES agents.roles(role_code),
    source_artifact_id UUID,
    source_ref TEXT NOT NULL,
    memory_type VARCHAR(30) NOT NULL
        CHECK (memory_type IN (
            'WORKING', 'LONG_TERM', 'EPISODIC',
            'SEMANTIC', 'PROCEDURAL', 'SHARED'
        )),
    title VARCHAR(255) NOT NULL,
    content TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1
        CHECK (version > 0),
    verification_status VARCHAR(30) NOT NULL DEFAULT 'UNVERIFIED'
        CHECK (verification_status IN (
            'UNVERIFIED', 'VERIFIED',
            'APPROVED', 'REJECTED', 'INVALIDATED'
        )),
    created_by VARCHAR(100) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    verified_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,
    search_vector TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('simple'::regconfig, title || ' ' || content)
    ) STORED,
    UNIQUE (project_id, memory_key, version),
    FOREIGN KEY (project_id, task_id)
        REFERENCES tasks.tasks(project_id, task_id),
    FOREIGN KEY (project_id, source_artifact_id)
        REFERENCES artifacts.artifacts(project_id, artifact_id),
    CHECK (expires_at IS NULL OR expires_at > created_at)
);

CREATE INDEX idx_memory_fulltext
ON memory.records USING GIN(search_vector);

CREATE INDEX idx_memory_project_type
ON memory.records(project_id, memory_type, verification_status);

CREATE INDEX idx_memory_task
ON memory.records(project_id, task_id);

CREATE INDEX idx_artifacts_project_type
ON artifacts.artifacts(project_id, artifact_type);

CREATE INDEX idx_artifacts_task
ON artifacts.artifacts(project_id, task_id);

ALTER TABLE llm.result_cache
ADD CONSTRAINT fk_cache_artifact
FOREIGN KEY (project_id, validated_artifact_id)
REFERENCES artifacts.artifacts(project_id, artifact_id);
