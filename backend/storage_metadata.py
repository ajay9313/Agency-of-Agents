from uuid import UUID


def register_workspace(conn, workspace, name, description=None):
    project_id = UUID(workspace["project_id"])

    with conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO projects.projects (
                project_id, name, description,
                workspace_path, repository_path
            )
            VALUES (%s, %s, %s, %s, %s)
            RETURNING project_id
            """,
            (
                project_id,
                name,
                description,
                workspace["workspace_path"],
                workspace["repository_path"]
            )
        )

        return cursor.fetchone()[0]


def register_artifact(
    conn,
    metadata,
    name,
    artifact_type,
    created_by,
    task_id=None
):
    artifact_id = UUID(metadata["artifact_id"])
    project_id = UUID(metadata["project_id"])

    expected_path = f"artifacts/{artifact_id}.bin"

    if metadata["relative_path"] != expected_path:
        raise ValueError("Invalid artifact path")

    with conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO artifacts.artifacts (
                artifact_id,
                project_id,
                task_id,
                artifact_type,
                name,
                relative_path,
                content_hash,
                file_size_bytes,
                created_by
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING artifact_id
            """,
            (
                artifact_id,
                project_id,
                task_id,
                artifact_type,
                name,
                metadata["relative_path"],
                metadata["content_hash"],
                metadata["file_size_bytes"],
                created_by
            )
        )

        return cursor.fetchone()[0]
