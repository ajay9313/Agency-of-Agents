import tempfile
from pathlib import Path
from uuid import uuid4

import pytest

from backend.workspace import BASE_DIR, _create_workspace

from backend.artifact_storage import (
    calculate_checksum,
    _store_artifact,
    _verify_artifact
)


@pytest.fixture
def storage():
    with tempfile.TemporaryDirectory(
        dir=BASE_DIR / "temp"
    ) as directory:
        root = Path(directory)
        project_id = uuid4()
        _create_workspace(project_id, root, 15)
        yield root, project_id


def test_checksum():
    assert calculate_checksum(b"hello") == (
        "2cf24dba5fb0a30e26e83b2ac5b9e29e"
        "1b161e5c1fa7425e73043362938b9824"
    )


def test_artifact_creation(storage):
    root, project_id = storage
    artifact_id = uuid4()

    result = _store_artifact(
        root, project_id, artifact_id, b"Test artifact"
    )

    path = root / str(project_id) / result["relative_path"]

    assert path.exists()
    assert result["file_size_bytes"] == 13


def test_integrity_verification(storage):
    root, project_id = storage
    artifact_id = uuid4()

    result = _store_artifact(
        root, project_id, artifact_id, b"Original content"
    )

    assert _verify_artifact(
        root, project_id, artifact_id, result["content_hash"]
    )


def test_tampering_detection(storage):
    root, project_id = storage
    artifact_id = uuid4()

    result = _store_artifact(
        root, project_id, artifact_id, b"Original content"
    )

    path = root / str(project_id) / result["relative_path"]
    path.write_bytes(b"Modified content")

    assert not _verify_artifact(
        root, project_id, artifact_id, result["content_hash"]
    )


def test_duplicate_artifact(storage):
    root, project_id = storage
    artifact_id = uuid4()

    _store_artifact(root, project_id, artifact_id, b"Original")

    with pytest.raises(FileExistsError):
        _store_artifact(
            root, project_id, artifact_id, b"Replacement"
        )


def test_invalid_artifact_identifier(storage):
    root, project_id = storage

    with pytest.raises(ValueError):
        _store_artifact(
            root, project_id, "../unauthorized", b"Invalid"
        )


def test_separate_project_artifacts(storage):
    root, project_id = storage
    second_project = uuid4()
    artifact_id = uuid4()

    _create_workspace(second_project, root, 15)

    result = _store_artifact(
        root, project_id, artifact_id, b"Private artifact"
    )

    with pytest.raises(FileNotFoundError):
        _verify_artifact(
            root, second_project, artifact_id,
            result["content_hash"]
        )
