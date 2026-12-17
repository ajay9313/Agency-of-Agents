import json
import os
import shutil
import stat
import subprocess

from pathlib import Path
from uuid import UUID

BASE_DIR = Path(__file__).resolve().parents[1]
POLICY_PATH = BASE_DIR / "config" / "storage-policy.json"

DIRECTORIES = (
    "repository", "uploads", "artifacts", "docs",
    "worktrees", "tests", "logs", "temp"
)


def load_policy():
    return json.loads(POLICY_PATH.read_text(encoding="utf-8"))


def validate_directory(path):
    for directory in (*reversed(path.parents), path):
        info = directory.lstat()

        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Invalid storage directory")

        attributes = getattr(info, "st_file_attributes", 0)

        if directory.is_symlink() or attributes & 0x400:
            raise ValueError("Linked directories are not allowed")


def _create_workspace(project_id, root, minimum_free_percent):
    project_id = str(UUID(str(project_id)))
    root = Path(root).absolute()

    validate_directory(root)

    usage = shutil.disk_usage(root)
    free_percent = usage.free / usage.total * 100

    if free_percent < minimum_free_percent:
        raise RuntimeError("Insufficient disk space")

    workspace = root / project_id
    workspace.mkdir(exist_ok=False)

    for directory in DIRECTORIES:
        (workspace / directory).mkdir()

    repository = workspace / "repository"

    git_env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith("GIT_")
    }

    git_env["GIT_CONFIG_NOSYSTEM"] = "1"
    git_env["GIT_CONFIG_GLOBAL"] = os.devnull

    subprocess.run(
        ["git", "init", "--initial-branch=main", "--template="],
        cwd=repository,
        env=git_env,
        check=True,
        capture_output=True,
        text=True,
        timeout=30
    )

    return {
        "project_id": project_id,
        "workspace_path": str(workspace),
        "repository_path": str(repository)
    }


def create_workspace(project_id):
    policy = load_policy()

    root = Path(policy["storage_root"])

    if root != BASE_DIR / "projects":
        raise ValueError("Unauthorized storage root")

    return _create_workspace(
        project_id,
        root,
        policy["minimum_free_disk_percent"]
    )
