import hashlib
import shutil
import stat

from pathlib import Path
from uuid import UUID

from backend.workspace import (
    BASE_DIR,
    load_policy,
    validate_directory
)


def calculate_checksum(content):
    return hashlib.sha256(content).hexdigest()


def _artifact_path(root, project_id, artifact_id):
    project_id = str(UUID(str(project_id)))
    artifact_id = str(UUID(str(artifact_id)))

    root = Path(root).absolute()
    validate_directory(root)

    directory = root / project_id / "artifacts"
    validate_directory(directory)

    return directory / (artifact_id + ".bin")


def _store_artifact(root, project_id, artifact_id, content):
    if not isinstance(content, bytes):
        raise TypeError("Artifact content must be bytes")

    path = _artifact_path(root, project_id, artifact_id)

    usage = shutil.disk_usage(path.parent)
    minimum_free = usage.total * 0.15

    if usage.free - len(content) < minimum_free:
        raise RuntimeError("Insufficient disk space")

    checksum = calculate_checksum(content)

    with path.open("xb") as file:
        file.write(content)

    return {
        "artifact_id": str(UUID(str(artifact_id))),
        "project_id": str(UUID(str(project_id))),
        "relative_path": "artifacts/" + path.name,
        "content_hash": checksum,
        "file_size_bytes": len(content)
    }


def _verify_artifact(root, project_id, artifact_id, expected_hash):
    path = _artifact_path(root, project_id, artifact_id)

    info = path.lstat()

    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Invalid artifact file")

    attributes = getattr(info, "st_file_attributes", 0)

    if path.is_symlink() or attributes & 0x400:
        raise ValueError("Linked files are prohibited")

    if info.st_nlink != 1:
        raise ValueError("Hard-linked files are prohibited")

    checksum = hashlib.sha256()

    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(65536), b""):
            checksum.update(chunk)

    return checksum.hexdigest() == expected_hash


def storage_root():
    root = Path(load_policy()["storage_root"])

    if root != BASE_DIR / "projects":
        raise ValueError("Unauthorized storage root")

    return root


def store_artifact(project_id, artifact_id, content):
    return _store_artifact(
        storage_root(), project_id, artifact_id, content
    )


def verify_artifact(project_id, artifact_id, expected_hash):
    return _verify_artifact(
        storage_root(), project_id, artifact_id, expected_hash
    )
