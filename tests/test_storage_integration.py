import tempfile

from getpass import getpass
from pathlib import Path
from uuid import uuid4

import psycopg

from backend.workspace import BASE_DIR, _create_workspace

from backend.artifact_storage import (
    _store_artifact,
    _verify_artifact
)

from backend.storage_metadata import (
    register_workspace,
    register_artifact
)


def test_storage_database_integration():
    password = getpass("Enter agency_user password: ")

    with tempfile.TemporaryDirectory(
        dir=BASE_DIR / "temp"
    ) as directory:

        root = Path(directory)
        project_id = uuid4()
        artifact_id = uuid4()

        workspace = _create_workspace(
            project_id, root, 15
        )

        metadata = _store_artifact(
            root,
            project_id,
            artifact_id,
            b"Database integration test"
        )

        assert _verify_artifact(
            root,
            project_id,
            artifact_id,
            metadata["content_hash"]
        )

        conn = psycopg.connect(
            host="127.0.0.1",
            port=5432,
            dbname="agency_db",
            user="agency_user",
            password=password,
            connect_timeout=5
        )

        try:
            registered_project = register_workspace(
                conn,
                workspace,
                "Storage Integration Test"
            )

            assert registered_project == project_id
            print("PASS: Project metadata registered")

            registered_artifact = register_artifact(
                conn,
                metadata,
                "integration-test.txt",
                "DOCUMENT",
                "INTEGRATION_TEST"
            )

            assert registered_artifact == artifact_id
            print("PASS: Artifact metadata registered")

            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT workspace_path, repository_path
                    FROM projects.projects
                    WHERE project_id = %s
                    """,
                    (project_id,)
                )

                record = cursor.fetchone()

                assert record[0] == workspace["workspace_path"]
                assert record[1] == workspace["repository_path"]

                print("PASS: Workspace references verified")

                cursor.execute(
                    """
                    SELECT relative_path, content_hash,
                           file_size_bytes, validation_status
                    FROM artifacts.artifacts
                    WHERE artifact_id = %s
                    AND project_id = %s
                    """,
                    (artifact_id, project_id)
                )

                record = cursor.fetchone()

                assert record[0] == metadata["relative_path"]
                assert record[1] == metadata["content_hash"]
                assert record[2] == metadata["file_size_bytes"]
                assert record[3] == "PENDING"

                print("PASS: Artifact metadata verified")

        finally:
            conn.rollback()
            conn.close()

            print("PASS: Test transaction rolled back")
