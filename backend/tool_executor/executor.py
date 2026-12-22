import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time
from typing import Mapping
from uuid import uuid4

from pydantic import ValidationError

from backend.tool_executor.contracts import (
    GitCommitInput,
    GitDiffInput,
    GitStatusInput,
    ListFilesInput,
    PytestRunInput,
    ReadFileInput,
    RoleToolGrant,
    TOOL_REGISTRY_SPECS,
    ToolInvocation,
    ToolResult,
    WriteFileInput,
)
from backend.tool_executor.policy import (
    LISTABLE_SUBDIRS,
    MAX_OUTPUT_BYTES,
    PolicyError,
    READABLE_SUBDIRS,
    WRITABLE_SUBDIRS,
    atomic_write_utf8_safe,
    build_git_env,
    build_pytest_env,
    contains_secret_pattern,
    default_storage_root,
    is_reparse_or_symlink,
    load_min_free_disk_percent,
    normalize_relative_path,
    read_utf8_file_safe,
    resolve_safe_path,
    truncate_utf8,
    validate_regular_file,
    validate_repo_root,
    validate_subdir_root,
    validate_workspace_root,
)


def _elapsed_ms(started: float) -> int:
    return max(0, round((time.perf_counter() - started) * 1000))


def _check_allowed_subdir(subdir: str, grant: RoleToolGrant, base_allowed: frozenset[str]) -> None:
    if subdir not in base_allowed:
        raise PolicyError("SUBDIR_NOT_ALLOWED")
    configured = grant.restrictions.get("allowed_subdirs")
    if configured is not None:
        if not isinstance(configured, list) or subdir not in configured:
            raise PolicyError("SUBDIR_NOT_GRANTED")


class TrustedToolExecutor:
    """Fail-closed executor for workspace, git, and pytest tools inside a project workspace."""

    def __init__(
        self,
        *,
        storage_root: Path | None = None,
        role_policies: Mapping[str, Mapping[str, RoleToolGrant]] | None = None,
        enabled_tools: frozenset[str] | None = None,
        min_free_disk_percent: float | None = None,
        environ: Mapping[str, str] | None = None,
    ):
        self._storage_root = Path(storage_root) if storage_root is not None else default_storage_root()
        self._role_policies = role_policies if role_policies is not None else {}
        self._enabled_tools = enabled_tools if enabled_tools is not None else frozenset(TOOL_REGISTRY_SPECS.keys())
        self._min_free_disk_percent = (
            float(min_free_disk_percent) if min_free_disk_percent is not None else load_min_free_disk_percent()
        )
        self._environ = environ

    def _result(
        self,
        inv: ToolInvocation,
        status: str,
        started: float,
        *,
        output: dict | None = None,
        error_code: str | None = None,
        truncated: bool = False,
    ) -> ToolResult:
        return ToolResult(
            status=status,
            tool_code=inv.tool_code,
            role_code=inv.role_code,
            project_id=inv.project_id,
            duration_ms=_elapsed_ms(started),
            output=output or {},
            error_code=error_code,
            truncated=truncated,
        )

    def execute(self, invocation: ToolInvocation) -> ToolResult:
        started = time.perf_counter()

        spec = TOOL_REGISTRY_SPECS.get(invocation.tool_code)
        if spec is None or invocation.tool_code not in self._enabled_tools:
            return self._result(invocation, "DENIED", started, error_code="TOOL_NOT_ENABLED")

        role_grants = self._role_policies.get(invocation.role_code) or {}
        grant = role_grants.get(invocation.tool_code)
        if grant is None or not grant.is_allowed:
            return self._result(invocation, "DENIED", started, error_code="TOOL_NOT_AUTHORIZED")

        if spec.requires_approval and not invocation.approval_ref:
            return self._result(invocation, "DENIED", started, error_code="TOOL_APPROVAL_REQUIRED")

        try:
            args = spec.input_model.model_validate(invocation.arguments)
        except ValidationError:
            return self._result(invocation, "INVALID_INPUT", started, error_code="INVALID_TOOL_ARGUMENTS")

        try:
            workspace = validate_workspace_root(self._storage_root, invocation.project_id)
            if invocation.tool_code == "workspace.list_files":
                out, trunc = self._list_files(workspace, grant, args)
            elif invocation.tool_code == "workspace.read_file":
                out, trunc = self._read_file(workspace, grant, args)
            elif invocation.tool_code == "workspace.write_file":
                out, trunc = self._write_file(workspace, grant, args)
            elif invocation.tool_code == "git.status":
                out, trunc = self._git_status(workspace, args, spec.timeout_seconds)
            elif invocation.tool_code == "git.diff":
                out, trunc = self._git_diff(workspace, args, spec.timeout_seconds)
            elif invocation.tool_code == "git.commit":
                out, trunc = self._git_commit(workspace, invocation.role_code, args, spec.timeout_seconds)
            elif invocation.tool_code == "pytest.run":
                out, trunc = self._pytest_run(workspace, args, min(args.timeout_seconds, spec.timeout_seconds))
            else:
                return self._result(invocation, "DENIED", started, error_code="TOOL_NOT_ENABLED")
        except PolicyError as exc:
            status = "DENIED" if exc.code in (
                "SUBDIR_NOT_ALLOWED",
                "SUBDIR_NOT_GRANTED",
                "RESTRICTED_PATH",
                "PATH_TRAVERSAL_BLOCKED",
                "SYMLINK_BLOCKED",
                "HARD_LINK_BLOCKED",
                "SECRET_DETECTED_IN_STAGED_CONTENT",
            ) else "FAILED"
            return self._result(invocation, status, started, error_code=exc.code)
        except subprocess.TimeoutExpired:
            return self._result(invocation, "TIMEOUT", started, error_code="TOOL_TIMEOUT")
        except Exception:
            return self._result(invocation, "FAILED", started, error_code="TOOL_EXECUTION_ERROR")

        return self._result(invocation, "SUCCESS", started, output=out, truncated=trunc)

    def _list_files(
        self,
        workspace: Path,
        grant: RoleToolGrant,
        args: ListFilesInput,
    ) -> tuple[dict, bool]:
        _check_allowed_subdir(args.subdir, grant, LISTABLE_SUBDIRS)
        subdir_root = validate_subdir_root(workspace, args.subdir, LISTABLE_SUBDIRS)
        start_dir = resolve_safe_path(subdir_root, args.relative_path, must_exist=True)
        info = start_dir.lstat()
        if not stat.S_ISDIR(info.st_mode) or is_reparse_or_symlink(start_dir, info):
            raise PolicyError("PATH_NOT_DIRECTORY")

        entries: list[dict] = []
        truncated = False
        stack: list[tuple[Path, int]] = [(start_dir, 0)]

        while stack and not truncated:
            cur_dir, depth = stack.pop()
            try:
                children = sorted(os.scandir(cur_dir), key=lambda e: e.name)
            except OSError:
                continue
            for entry in children:
                name = entry.name
                low = name.lower()
                if low == ".git" or low in ("secrets", "credentials"):
                    continue
                if low == ".env" or (low.startswith(".env.") and low != ".env.example"):
                    continue
                entry_path = Path(entry.path)
                try:
                    e_info = entry_path.lstat()
                except OSError:
                    continue
                if is_reparse_or_symlink(entry_path, e_info):
                    continue
                rel = entry_path.relative_to(subdir_root).as_posix()
                if stat.S_ISDIR(e_info.st_mode):
                    if depth + 1 < args.max_depth:
                        stack.append((entry_path, depth + 1))
                    entries.append({"path": rel, "kind": "dir", "size_bytes": 0})
                elif stat.S_ISREG(e_info.st_mode) and e_info.st_nlink == 1:
                    entries.append({"path": rel, "kind": "file", "size_bytes": e_info.st_size})
                if len(entries) >= args.max_entries:
                    truncated = True
                    break

        return {"subdir": args.subdir, "entries": entries, "count": len(entries)}, truncated

    def _read_file(
        self,
        workspace: Path,
        grant: RoleToolGrant,
        args: ReadFileInput,
    ) -> tuple[dict, bool]:
        _check_allowed_subdir(args.subdir, grant, READABLE_SUBDIRS)
        subdir_root = validate_subdir_root(workspace, args.subdir, READABLE_SUBDIRS)
        target = resolve_safe_path(subdir_root, args.relative_path, must_exist=True)
        limit = min(args.max_bytes, int(grant.restrictions.get("max_read_bytes", args.max_bytes)))
        text, sha256, size_bytes = read_utf8_file_safe(target, limit)
        rel = target.relative_to(subdir_root).as_posix()
        return {
            "subdir": args.subdir,
            "relative_path": rel,
            "content": text,
            "sha256": sha256,
            "size_bytes": size_bytes,
        }, False

    def _write_file(
        self,
        workspace: Path,
        grant: RoleToolGrant,
        args: WriteFileInput,
    ) -> tuple[dict, bool]:
        _check_allowed_subdir(args.subdir, grant, WRITABLE_SUBDIRS)
        subdir_root = validate_subdir_root(workspace, args.subdir, WRITABLE_SUBDIRS)
        rel = normalize_relative_path(args.relative_path, allow_empty=False)
        limit = int(grant.restrictions.get("max_write_bytes", 262_144))
        target, sha256, size_bytes = atomic_write_utf8_safe(
            subdir_root,
            rel,
            args.content,
            max_bytes=limit,
            min_free_percent=self._min_free_disk_percent,
            overwrite=args.overwrite,
        )
        return {
            "subdir": args.subdir,
            "relative_path": target.relative_to(subdir_root).as_posix(),
            "sha256": sha256,
            "size_bytes": size_bytes,
        }, False

    def _run_git(
        self,
        repo_root: Path,
        temp_dir: Path,
        git_args: list[str],
        timeout_seconds: int,
        *,
        author_role: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        git_exe = shutil.which("git")
        if not git_exe:
            raise PolicyError("GIT_UNAVAILABLE")
        env = build_git_env(temp_dir, author_role=author_role, environ=self._environ)
        return subprocess.run(
            [git_exe, *git_args],
            cwd=str(repo_root),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            timeout=timeout_seconds,
        )

    def _git_status(
        self,
        workspace: Path,
        args: GitStatusInput,
        timeout_seconds: int,
    ) -> tuple[dict, bool]:
        repo_root = validate_repo_root(workspace, args.worktree_name)
        temp_dir = validate_subdir_root(workspace, "temp", frozenset({"temp"}))
        proc = self._run_git(repo_root, temp_dir, ["status", "--porcelain=v1", "-uall"], timeout_seconds)
        if proc.returncode != 0:
            raise PolicyError("GIT_STATUS_FAILED")
        out_text, trunc = truncate_utf8(proc.stdout, MAX_OUTPUT_BYTES)
        lines = [line for line in out_text.splitlines() if line]
        return {"clean": len(lines) == 0, "porcelain": out_text, "entries": lines}, trunc

    def _git_diff(
        self,
        workspace: Path,
        args: GitDiffInput,
        timeout_seconds: int,
    ) -> tuple[dict, bool]:
        repo_root = validate_repo_root(workspace, args.worktree_name)
        temp_dir = validate_subdir_root(workspace, "temp", frozenset({"temp"}))
        safe_paths = [normalize_relative_path(p, allow_empty=False) for p in args.paths]
        cmd = ["diff", "--no-ext-diff", "--no-textconv", "--no-color"]
        if args.staged:
            cmd.append("--staged")
        if safe_paths:
            cmd.extend(["--", *safe_paths])
        proc = self._run_git(repo_root, temp_dir, cmd, timeout_seconds)
        if proc.returncode != 0:
            raise PolicyError("GIT_DIFF_FAILED")
        diff_text, trunc = truncate_utf8(proc.stdout, MAX_OUTPUT_BYTES)
        return {"staged": args.staged, "diff": diff_text}, trunc

    def _git_commit(
        self,
        workspace: Path,
        role_code: str,
        args: GitCommitInput,
        timeout_seconds: int,
    ) -> tuple[dict, bool]:
        message = args.message.strip()
        if not message or "\x00" in message:
            raise PolicyError("INVALID_COMMIT_MESSAGE")
        repo_root = validate_repo_root(workspace, args.worktree_name)
        temp_dir = validate_subdir_root(workspace, "temp", frozenset({"temp"}))

        safe_paths = [normalize_relative_path(p, allow_empty=False) for p in args.paths]
        for rel in safe_paths:
            candidate = resolve_safe_path(repo_root, rel, must_exist=False)
            if candidate.exists() or candidate.is_symlink():
                info = candidate.lstat()
                validate_regular_file(candidate, info)
                text, _, _ = read_utf8_file_safe(candidate, 1_048_576)
                if contains_secret_pattern(text):
                    raise PolicyError("SECRET_DETECTED_IN_STAGED_CONTENT")

        has_head = self._run_git(
            repo_root, temp_dir, ["rev-parse", "--verify", "HEAD"], timeout_seconds
        ).returncode == 0

        add_proc = self._run_git(repo_root, temp_dir, ["add", "--", *safe_paths], timeout_seconds)
        if add_proc.returncode != 0:
            raise PolicyError("GIT_ADD_FAILED")

        staged_diff = self._run_git(
            repo_root,
            temp_dir,
            ["diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-color", "--unified=0", "--", *safe_paths],
            timeout_seconds,
        )
        if staged_diff.returncode != 0:
            raise PolicyError("GIT_DIFF_FAILED")

        added_lines = "\n".join(
            line[1:]
            for line in staged_diff.stdout.splitlines()
            if line.startswith("+") and not line.startswith("+++ ")
        )
        if contains_secret_pattern(added_lines):
            rollback_cmd = ["reset", "-q", "HEAD", "--", *safe_paths] if has_head else ["rm", "-q", "--cached", "--", *safe_paths]
            self._run_git(repo_root, temp_dir, rollback_cmd, timeout_seconds)
            raise PolicyError("SECRET_DETECTED_IN_STAGED_CONTENT")

        quiet_check = self._run_git(
            repo_root, temp_dir, ["diff", "--cached", "--quiet", "--", *safe_paths], timeout_seconds
        )
        if quiet_check.returncode == 0:
            raise PolicyError("NOTHING_TO_COMMIT")

        commit_proc = self._run_git(
            repo_root,
            temp_dir,
            ["commit", "-m", message, "--", *safe_paths],
            timeout_seconds,
            author_role=role_code,
        )
        if commit_proc.returncode != 0:
            raise PolicyError("GIT_COMMIT_FAILED")

        sha_proc = self._run_git(repo_root, temp_dir, ["rev-parse", "HEAD"], timeout_seconds)
        commit_sha = sha_proc.stdout.strip() if sha_proc.returncode == 0 else ""
        return {"commit_sha": commit_sha, "paths": safe_paths, "message": message}, False

    def _pytest_run(
        self,
        workspace: Path,
        args: PytestRunInput,
        timeout_seconds: int,
    ) -> tuple[dict, bool]:
        repo_root = validate_repo_root(workspace, args.worktree_name)
        temp_dir = validate_subdir_root(workspace, "temp", frozenset({"temp"}))

        resolved_targets: list[str] = []
        for raw_target in args.target_paths:
            rel = normalize_relative_path(raw_target, allow_empty=False)
            target = resolve_safe_path(repo_root, rel, must_exist=True)
            t_info = target.lstat()
            if stat.S_ISREG(t_info.st_mode):
                validate_regular_file(target, t_info)
            elif not stat.S_ISDIR(t_info.st_mode) or is_reparse_or_symlink(target, t_info):
                raise PolicyError("INVALID_PYTEST_TARGET")
            resolved_targets.append(rel)

        basetemp = temp_dir / f"pytest-{uuid4().hex}"
        env = build_pytest_env(repo_root, temp_dir, environ=self._environ)
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--no-header",
            "-p",
            "no:cacheprovider",
            f"--maxfail={args.max_fail}",
            f"--basetemp={basetemp}",
            *resolved_targets,
        ]
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(repo_root),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                timeout=timeout_seconds,
            )
        finally:
            shutil.rmtree(basetemp, ignore_errors=True)

        stdout_text, trunc_out = truncate_utf8(proc.stdout, MAX_OUTPUT_BYTES)
        stderr_text, trunc_err = truncate_utf8(proc.stderr, MAX_OUTPUT_BYTES // 2)
        return {
            "exit_code": proc.returncode,
            "passed": proc.returncode == 0,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "targets": resolved_targets,
        }, (trunc_out or trunc_err)