from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ListFilesInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    subdir: Literal["repository", "docs", "tests", "worktrees", "uploads", "artifacts"] = "repository"
    relative_path: str = Field(default="", max_length=512)
    max_depth: int = Field(default=3, ge=1, le=6)
    max_entries: int = Field(default=200, ge=1, le=500)


class ReadFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    subdir: Literal["repository", "docs", "tests", "worktrees", "uploads"] = "repository"
    relative_path: str = Field(min_length=1, max_length=512)
    max_bytes: int = Field(default=262_144, ge=1, le=262_144)


class WriteFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    subdir: Literal["repository", "docs", "tests", "worktrees"] = "repository"
    relative_path: str = Field(min_length=1, max_length=512)
    content: str = Field(max_length=262_144)
    overwrite: bool = True


class GitStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    worktree_name: str | None = Field(default=None, max_length=64)


class GitDiffInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    worktree_name: str | None = Field(default=None, max_length=64)
    staged: bool = False
    paths: list[str] = Field(default_factory=list, max_length=50)


class GitCommitInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    worktree_name: str | None = Field(default=None, max_length=64)
    paths: list[str] = Field(min_length=1, max_length=50)
    message: str = Field(min_length=3, max_length=200)


class PytestRunInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    worktree_name: str | None = Field(default=None, max_length=64)
    target_paths: list[str] = Field(default_factory=list, max_length=20)
    max_fail: int = Field(default=5, ge=1, le=50)
    timeout_seconds: int = Field(default=60, ge=5, le=120)


class ToolInvocation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: UUID
    task_id: UUID
    execution_id: UUID
    lease_epoch: int = Field(strict=True, ge=1)
    role_code: str = Field(pattern=r"^[A-Z][A-Z0-9-]{0,49}$")
    tool_code: str = Field(min_length=3, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)
    approval_ref: str | None = Field(default=None, min_length=1, max_length=200)


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["SUCCESS", "DENIED", "INVALID_INPUT", "FAILED", "TIMEOUT"]
    tool_code: str
    role_code: str
    project_id: UUID
    duration_ms: int = Field(strict=True, ge=0)
    output: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    truncated: bool = False


@dataclass(frozen=True)
class ToolSpec:
    tool_code: str
    name: str
    description: str
    input_model: type[BaseModel]
    timeout_seconds: int
    requires_approval: bool = False
    version: int = 1


@dataclass(frozen=True)
class RoleToolGrant:
    is_allowed: bool
    restrictions: dict[str, Any]


TOOL_REGISTRY_SPECS: dict[str, ToolSpec] = {
    "workspace.list_files": ToolSpec(
        tool_code="workspace.list_files",
        name="Workspace List Files",
        description="List non-linked files inside permitted project workspace subdirectories.",
        input_model=ListFilesInput,
        timeout_seconds=15,
    ),
    "workspace.read_file": ToolSpec(
        tool_code="workspace.read_file",
        name="Workspace Read File",
        description="Read a bounded UTF-8 file from permitted project workspace subdirectories.",
        input_model=ReadFileInput,
        timeout_seconds=15,
    ),
    "workspace.write_file": ToolSpec(
        tool_code="workspace.write_file",
        name="Workspace Write File",
        description="Atomically write a bounded UTF-8 file inside permitted writable subdirectories.",
        input_model=WriteFileInput,
        timeout_seconds=15,
    ),
    "git.status": ToolSpec(
        tool_code="git.status",
        name="Git Status",
        description="Inspect porcelain status in the project repository or an isolated worktree.",
        input_model=GitStatusInput,
        timeout_seconds=20,
    ),
    "git.diff": ToolSpec(
        tool_code="git.diff",
        name="Git Diff",
        description="Inspect unified diffs in the project repository or an isolated worktree.",
        input_model=GitDiffInput,
        timeout_seconds=20,
    ),
    "git.commit": ToolSpec(
        tool_code="git.commit",
        name="Git Commit",
        description="Stage explicit paths, secret-scan staged additions, and commit to the project repo.",
        input_model=GitCommitInput,
        timeout_seconds=30,
    ),
    "pytest.run": ToolSpec(
        tool_code="pytest.run",
        name="Pytest Runner",
        description="Execute pytest inside the project repository/worktree with a scrubbed environment.",
        input_model=PytestRunInput,
        timeout_seconds=120,
    ),
}


MVP_ROLE_POLICIES: dict[str, dict[str, RoleToolGrant]] = {
    "PM": {
        "workspace.list_files": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "uploads", "artifacts"]}),
        "workspace.read_file": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "uploads"]}),
        "workspace.write_file": RoleToolGrant(True, {"allowed_subdirs": ["docs"]}),
    },
    "TL": {
        "workspace.list_files": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]}),
        "workspace.read_file": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]}),
        "workspace.write_file": RoleToolGrant(True, {"allowed_subdirs": ["docs", "tests"]}),
        "git.status": RoleToolGrant(True, {}),
        "git.diff": RoleToolGrant(True, {}),
    },
    "SA": {
        "workspace.list_files": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests"]}),
        "workspace.read_file": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests"]}),
        "workspace.write_file": RoleToolGrant(True, {"allowed_subdirs": ["docs"]}),
        "git.status": RoleToolGrant(True, {}),
        "git.diff": RoleToolGrant(True, {}),
    },
    "FE": {
        "workspace.list_files": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]}),
        "workspace.read_file": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]}),
        "workspace.write_file": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]}),
        "git.status": RoleToolGrant(True, {}),
        "git.diff": RoleToolGrant(True, {}),
        "git.commit": RoleToolGrant(True, {}),
        "pytest.run": RoleToolGrant(True, {}),
    },
    "BE": {
        "workspace.list_files": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]}),
        "workspace.read_file": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]}),
        "workspace.write_file": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]}),
        "git.status": RoleToolGrant(True, {}),
        "git.diff": RoleToolGrant(True, {}),
        "git.commit": RoleToolGrant(True, {}),
        "pytest.run": RoleToolGrant(True, {}),
    },
    "QA": {
        "workspace.list_files": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees", "uploads"]}),
        "workspace.read_file": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees", "uploads"]}),
        "workspace.write_file": RoleToolGrant(True, {"allowed_subdirs": ["tests", "docs"]}),
        "git.status": RoleToolGrant(True, {}),
        "git.diff": RoleToolGrant(True, {}),
        "pytest.run": RoleToolGrant(True, {}),
    },
    "SE": {
        "workspace.list_files": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]}),
        "workspace.read_file": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]}),
        "git.status": RoleToolGrant(True, {}),
        "git.diff": RoleToolGrant(True, {}),
    },
    "DO": {
        "workspace.list_files": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]}),
        "workspace.read_file": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "tests", "worktrees"]}),
        "workspace.write_file": RoleToolGrant(True, {"allowed_subdirs": ["repository", "docs", "worktrees"]}),
        "git.status": RoleToolGrant(True, {}),
        "git.diff": RoleToolGrant(True, {}),
        "git.commit": RoleToolGrant(True, {}),
        "pytest.run": RoleToolGrant(True, {}),
    },
}