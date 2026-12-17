import tempfile
from pathlib import Path
from uuid import uuid4

import pytest

from backend.workspace import (
    BASE_DIR,
    DIRECTORIES,
    _create_workspace,
    load_policy
)


@pytest.fixture
def storage_root():
    with tempfile.TemporaryDirectory(
        dir=BASE_DIR / "temp"
    ) as directory:
        yield Path(directory)


def test_workspace_creation(storage_root):
    result = _create_workspace(uuid4(), storage_root, 15)
    workspace = Path(result["workspace_path"])

    for directory in DIRECTORIES:
        assert (workspace / directory).is_dir()


def test_git_initialization(storage_root):
    result = _create_workspace(uuid4(), storage_root, 15)
    repository = Path(result["repository_path"])

    assert (repository / ".git").is_dir()
    assert (repository / ".git" / "HEAD").read_text().strip() == (
        "ref: refs/heads/main"
    )


def test_duplicate_workspace(storage_root):
    project_id = uuid4()

    _create_workspace(project_id, storage_root, 15)

    with pytest.raises(FileExistsError):
        _create_workspace(project_id, storage_root, 15)


def test_invalid_project_identifier(storage_root):
    with pytest.raises(ValueError):
        _create_workspace("../unauthorized", storage_root, 15)


def test_separate_projects(storage_root):
    first = _create_workspace(uuid4(), storage_root, 15)
    second = _create_workspace(uuid4(), storage_root, 15)

    assert first["workspace_path"] != second["workspace_path"]
    assert first["repository_path"] != second["repository_path"]


def test_storage_policy():
    policy = load_policy()

    assert Path(policy["storage_root"]) == BASE_DIR / "projects"
    assert tuple(policy["directories"]) == DIRECTORIES
    assert policy["project_maximum_gb"] == 10
    assert policy["minimum_free_disk_percent"] == 15
