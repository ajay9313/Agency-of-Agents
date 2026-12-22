import hashlib
import os
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from backend.llm_gateway.cache_storage import (
    _read_verified_result
)


class Result(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    answer: int


@pytest.fixture
def cached_file(tmp_path):
    project_id = uuid4()
    artifact_id = uuid4()

    directory = tmp_path / str(project_id) / "artifacts"
    directory.mkdir(parents=True)

    path = directory / f"{artifact_id}.bin"
    content = b'{"answer":42}'
    path.write_bytes(content)

    metadata = {
        "project_id": str(project_id),
        "artifact_id": str(artifact_id),
        "relative_path": f"artifacts/{artifact_id}.bin",
        "content_hash": hashlib.sha256(content).hexdigest(),
        "file_size_bytes": len(content)
    }

    return tmp_path, project_id, path, metadata


def test_valid_cached_result(cached_file):
    root, project, path, metadata = cached_file

    result = _read_verified_result(
        root, metadata, project, Result
    )

    assert result["output"]["answer"] == 42


def test_modified_content(cached_file):
    root, project, path, metadata = cached_file
    path.write_bytes(b'{"answer":99}')

    with pytest.raises(
        ValueError, match="CACHE_CHECKSUM_MISMATCH"
    ):
        _read_verified_result(root, metadata, project, Result)


def test_wrong_project(cached_file):
    root, project, path, metadata = cached_file

    with pytest.raises(
        ValueError, match="CACHE_PROJECT_MISMATCH"
    ):
        _read_verified_result(root, metadata, uuid4(), Result)


def test_wrong_path(cached_file):
    root, project, path, metadata = cached_file
    metadata["relative_path"] = "../unauthorized.bin"

    with pytest.raises(
        ValueError, match="CACHE_PATH_INVALID"
    ):
        _read_verified_result(root, metadata, project, Result)


def test_wrong_file_size(cached_file):
    root, project, path, metadata = cached_file
    metadata["file_size_bytes"] += 1

    with pytest.raises(
        ValueError, match="CACHE_FILE_SIZE_MISMATCH"
    ):
        _read_verified_result(root, metadata, project, Result)


def test_invalid_response(cached_file):
    root, project, path, metadata = cached_file

    content = b'{"answer":"incorrect"}'
    path.write_bytes(content)

    metadata["content_hash"] = hashlib.sha256(content).hexdigest()
    metadata["file_size_bytes"] = len(content)

    with pytest.raises(
        ValueError, match="CACHE_RESPONSE_SCHEMA_INVALID"
    ):
        _read_verified_result(root, metadata, project, Result)


def test_missing_file(cached_file):
    root, project, path, metadata = cached_file
    path.unlink()

    with pytest.raises(
        ValueError, match="CACHE_FILE_UNAVAILABLE"
    ):
        _read_verified_result(root, metadata, project, Result)


def test_hard_link_rejected(cached_file):
    root, project, path, metadata = cached_file

    os.link(path, path.with_suffix(".linked"))

    with pytest.raises(
        ValueError, match="CACHE_ARTIFACT_INVALID"
    ):
        _read_verified_result(root, metadata, project, Result)
