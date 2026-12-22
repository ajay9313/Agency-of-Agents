import hashlib
import hmac
import os
import re
import stat
from uuid import UUID

from pydantic import ValidationError

from backend.artifact_storage import (
    _artifact_path,
    storage_root
)


MAX_CACHE_BYTES = 2097152


def validate_file_info(info):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0) & 0x400
    ):
        raise ValueError("CACHE_ARTIFACT_INVALID")


def file_identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns
    )


def _read_verified_result(
    root,
    metadata,
    expected_project_id,
    response_model
):
    try:
        project_id = UUID(str(metadata["project_id"]))
        artifact_id = UUID(str(metadata["artifact_id"]))
        expected_project = UUID(str(expected_project_id))
        expected_hash = metadata["content_hash"]
        expected_size = metadata["file_size_bytes"]
        relative_path = metadata["relative_path"]
    except (KeyError, TypeError, ValueError):
        raise ValueError("CACHE_METADATA_INVALID") from None

    if project_id != expected_project:
        raise ValueError("CACHE_PROJECT_MISMATCH")

    if relative_path != f"artifacts/{artifact_id}.bin":
        raise ValueError("CACHE_PATH_INVALID")

    if (
        not isinstance(expected_hash, str)
        or not re.fullmatch(r"[a-f0-9]{64}", expected_hash)
        or type(expected_size) is not int
        or not 1 <= expected_size <= MAX_CACHE_BYTES
    ):
        raise ValueError("CACHE_METADATA_INVALID")

    try:
        path = _artifact_path(root, project_id, artifact_id)

        before = path.lstat()
        validate_file_info(before)

        if before.st_size != expected_size:
            raise ValueError("CACHE_FILE_SIZE_MISMATCH")

        flags = (
            os.O_RDONLY
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )

        with os.fdopen(os.open(path, flags), "rb") as file:
            opened = os.fstat(file.fileno())
            validate_file_info(opened)

            if file_identity(before) != file_identity(opened):
                raise ValueError("CACHE_FILE_CHANGED")

            content = file.read(MAX_CACHE_BYTES + 1)

            after = os.fstat(file.fileno())
            validate_file_info(after)

            if file_identity(opened) != file_identity(after):
                raise ValueError("CACHE_FILE_CHANGED")

        current = path.lstat()
        validate_file_info(current)

        if file_identity(after) != file_identity(current):
            raise ValueError("CACHE_FILE_CHANGED")

    except OSError:
        raise ValueError("CACHE_FILE_UNAVAILABLE") from None

    if len(content) != expected_size:
        raise ValueError("CACHE_FILE_SIZE_MISMATCH")

    actual_hash = hashlib.sha256(content).hexdigest()

    if not hmac.compare_digest(actual_hash, expected_hash):
        raise ValueError("CACHE_CHECKSUM_MISMATCH")

    try:
        result = response_model.model_validate_json(
            content,
            strict=True
        )
    except ValidationError:
        raise ValueError("CACHE_RESPONSE_SCHEMA_INVALID") from None

    return {
        "artifact_id": str(artifact_id),
        "verified_hash": actual_hash,
        "output": result.model_dump(mode="json")
    }


def read_verified_result(
    metadata,
    expected_project_id,
    response_model
):
    return _read_verified_result(
        storage_root(),
        metadata,
        expected_project_id,
        response_model
    )
