import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
from typing import Mapping
from uuid import UUID

from backend.workspace import BASE_DIR, load_policy, validate_directory


MAX_READ_BYTES = 262_144
MAX_WRITE_BYTES = 262_144
MAX_LIST_ENTRIES = 500
MAX_LIST_DEPTH = 6
MAX_OUTPUT_BYTES = 65_536
MIN_FREE_DISK_PERCENT_DEFAULT = 15

READABLE_SUBDIRS = frozenset({"repository", "docs", "tests", "worktrees", "uploads"})
LISTABLE_SUBDIRS = frozenset({"repository", "docs", "tests", "worktrees", "uploads", "artifacts"})
WRITABLE_SUBDIRS = frozenset({"repository", "docs", "tests", "worktrees"})

_WORKTREE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_RESERVED_WIN_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_DENIED_SEGMENTS = frozenset({".git", "secrets", "credentials"})
_DENIED_SUFFIXES = frozenset({".pem", ".key", ".pfx", ".dump", ".backup"})

_SECRET_PATTERNS = (
    re.compile(r"(?:sk-[A-Za-z0-9_-]{16,}|gsk_[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|cfut_[A-Za-z0-9_-]{20,})"),
    re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY"),
    re.compile(r"postgres(?:ql)?://[^/\s:@]+:[^/\s@]+@", re.I),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]{20,}"),
    re.compile(r"""(?i)["']?(?:password|passwd|api[_-]?key|client[_-]?secret|access[_-]?token|webhook[_-]?secret|x-n8n-api-key|secret)["']?\s*[:=]\s*["'][^"'\s]{8,}["']"""),
)


class PolicyError(ValueError):
    """Sanitized policy violation raised during tool validation."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def default_storage_root() -> Path:
    root = Path(load_policy()["storage_root"])
    if root != BASE_DIR / "projects":
        raise PolicyError("UNAUTHORIZED_STORAGE_ROOT")
    return root


def load_min_free_disk_percent() -> float:
    try:
        value = float(load_policy().get("minimum_free_disk_percent", MIN_FREE_DISK_PERCENT_DEFAULT))
    except Exception:
        return float(MIN_FREE_DISK_PERCENT_DEFAULT)
    return max(1.0, min(value, 90.0))


def is_reparse_or_symlink(path: Path, info: os.stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    return path.is_symlink() or bool(attributes & 0x400)


def validate_workspace_root(storage_root: Path, project_id: UUID) -> Path:
    root = Path(storage_root).absolute()
    try:
        validate_directory(root)
    except (OSError, ValueError):
        raise PolicyError("STORAGE_ROOT_INVALID") from None

    workspace = root / str(UUID(str(project_id)))
    if not workspace.exists():
        raise PolicyError("PROJECT_WORKSPACE_NOT_FOUND")
    try:
        validate_directory(workspace)
    except (OSError, ValueError):
        raise PolicyError("PROJECT_WORKSPACE_INVALID") from None
    return workspace


def validate_subdir_root(workspace: Path, subdir: str, allowed_set: frozenset[str]) -> Path:
    if subdir not in allowed_set:
        raise PolicyError("SUBDIR_NOT_ALLOWED")
    target = workspace / subdir
    try:
        validate_directory(target)
    except (OSError, ValueError):
        raise PolicyError("SUBDIR_INVALID") from None
    return target


def validate_repo_root(workspace: Path, worktree_name: str | None = None) -> Path:
    if worktree_name is None:
        return validate_subdir_root(workspace, "repository", frozenset({"repository"}))
    if not isinstance(worktree_name, str) or not _WORKTREE_NAME_RE.fullmatch(worktree_name):
        raise PolicyError("INVALID_WORKTREE_NAME")
    worktrees = validate_subdir_root(workspace, "worktrees", frozenset({"worktrees"}))
    target = worktrees / worktree_name
    try:
        validate_directory(target)
    except (OSError, ValueError):
        raise PolicyError("WORKTREE_NOT_FOUND") from None
    return target


def normalize_relative_path(raw: str, *, allow_empty: bool = False) -> str:
    if not isinstance(raw, str):
        raise PolicyError("INVALID_PATH")
    if "\x00" in raw or "\\" in raw or ":" in raw:
        raise PolicyError("INVALID_PATH")
    if raw.startswith("/") or raw.startswith("-"):
        raise PolicyError("INVALID_PATH")
    if raw == "":
        if allow_empty:
            return ""
        raise PolicyError("INVALID_PATH")
    if raw.endswith("/"):
        raw = raw[:-1]
        if not raw:
            raise PolicyError("INVALID_PATH")

    parts = raw.split("/")
    for seg in parts:
        if not seg or seg in (".", ".."):
            raise PolicyError("PATH_TRAVERSAL_BLOCKED")
        if seg.endswith((" ", ".")):
            raise PolicyError("INVALID_PATH")
        stem = seg.split(".", 1)[0].upper()
        if stem in _RESERVED_WIN_NAMES:
            raise PolicyError("INVALID_PATH")
        low = seg.lower()
        if low in _DENIED_SEGMENTS:
            raise PolicyError("RESTRICTED_PATH")
        if low == ".env" or (low.startswith(".env.") and low != ".env.example"):
            raise PolicyError("RESTRICTED_PATH")
        for suffix in _DENIED_SUFFIXES:
            if low.endswith(suffix):
                raise PolicyError("RESTRICTED_PATH")
    return "/".join(parts)


def resolve_safe_path(base_dir: Path, rel_path: str, *, must_exist: bool = False) -> Path:
    normalized = normalize_relative_path(rel_path, allow_empty=True)
    if normalized == "":
        return base_dir

    current = base_dir
    parts = normalized.split("/")
    for idx, seg in enumerate(parts):
        current = current / seg
        is_last = idx == len(parts) - 1
        try:
            info = current.lstat()
        except FileNotFoundError:
            if must_exist:
                raise PolicyError("PATH_NOT_FOUND") from None
            continue
        if is_reparse_or_symlink(current, info):
            raise PolicyError("SYMLINK_BLOCKED")
        if not is_last and not stat.S_ISDIR(info.st_mode):
            raise PolicyError("PATH_COMPONENT_NOT_DIR")

    # Verify lexical resolution remains strictly within base_dir.
    try:
        current.relative_to(base_dir)
    except ValueError:
        raise PolicyError("PATH_TRAVERSAL_BLOCKED") from None
    return current


def ensure_safe_parent_dirs(base_dir: Path, rel_path: str) -> Path:
    normalized = normalize_relative_path(rel_path, allow_empty=False)
    parts = normalized.split("/")
    current = base_dir
    for seg in parts[:-1]:
        current = current / seg
        if current.exists() or current.is_symlink():
            info = current.lstat()
            if not stat.S_ISDIR(info.st_mode) or is_reparse_or_symlink(current, info):
                raise PolicyError("INVALID_PARENT_DIR")
        else:
            current.mkdir()
            info = current.lstat()
            if not stat.S_ISDIR(info.st_mode) or is_reparse_or_symlink(current, info):
                raise PolicyError("INVALID_PARENT_DIR")
    return current / parts[-1]


def file_identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def validate_regular_file(path: Path, info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode) or is_reparse_or_symlink(path, info):
        raise PolicyError("INVALID_FILE")
    if info.st_nlink != 1:
        raise PolicyError("HARD_LINK_BLOCKED")


def read_utf8_file_safe(path: Path, max_bytes: int) -> tuple[str, str, int]:
    try:
        before = path.lstat()
        validate_regular_file(path, before)
        if before.st_size > max_bytes:
            raise PolicyError("FILE_TOO_LARGE")

        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as fh:
            opened = os.fstat(fh.fileno())
            validate_regular_file(path, opened)
            if file_identity(before) != file_identity(opened):
                raise PolicyError("FILE_CHANGED_DURING_READ")
            raw = fh.read(max_bytes + 1)
            after = os.fstat(fh.fileno())
            validate_regular_file(path, after)
            if file_identity(opened) != file_identity(after):
                raise PolicyError("FILE_CHANGED_DURING_READ")

        current = path.lstat()
        validate_regular_file(path, current)
        if file_identity(after) != file_identity(current):
            raise PolicyError("FILE_CHANGED_DURING_READ")
    except PolicyError:
        raise
    except FileNotFoundError:
        raise PolicyError("PATH_NOT_FOUND") from None
    except OSError:
        raise PolicyError("FILE_READ_FAILED") from None

    if len(raw) > max_bytes:
        raise PolicyError("FILE_TOO_LARGE")
    if b"\x00" in raw:
        raise PolicyError("BINARY_FILE_NOT_ALLOWED")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise PolicyError("INVALID_UTF8_FILE") from None
    return text, hashlib.sha256(raw).hexdigest(), len(raw)


def atomic_write_utf8_safe(
    base_dir: Path,
    rel_path: str,
    content: str,
    *,
    max_bytes: int,
    min_free_percent: float,
    overwrite: bool,
) -> tuple[Path, str, int]:
    data = content.encode("utf-8")
    if len(data) > max_bytes:
        raise PolicyError("FILE_TOO_LARGE")
    if b"\x00" in data:
        raise PolicyError("BINARY_CONTENT_NOT_ALLOWED")

    target = ensure_safe_parent_dirs(base_dir, rel_path)
    existed = False
    if target.exists() or target.is_symlink():
        info = target.lstat()
        validate_regular_file(target, info)
        if not overwrite:
            raise PolicyError("FILE_ALREADY_EXISTS")
        existed = True

    usage = shutil.disk_usage(target.parent)
    free_after = usage.free - len(data)
    if usage.total <= 0 or (free_after / usage.total * 100.0) < min_free_percent:
        raise PolicyError("INSUFFICIENT_DISK_SPACE")

    tmp_name = f".agency-tmp-{os.urandom(8).hex()}.tmp"
    tmp_path = target.parent / tmp_name
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(tmp_path, flags, 0o600), "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if existed:
            cur_info = target.lstat()
            validate_regular_file(target, cur_info)
        os.replace(tmp_path, target)
    except PolicyError:
        tmp_path.unlink(missing_ok=True)
        raise
    except OSError:
        tmp_path.unlink(missing_ok=True)
        raise PolicyError("FILE_WRITE_FAILED") from None

    return target, hashlib.sha256(data).hexdigest(), len(data)


def contains_secret_pattern(text: str) -> bool:
    for rx in _SECRET_PATTERNS:
        if rx.search(text):
            return True
    return False


def truncate_utf8(text: str, max_bytes: int = MAX_OUTPUT_BYTES) -> tuple[str, bool]:
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return text, False
    return encoded[:max_bytes].decode("utf-8", errors="ignore"), True


def _base_sanitized_env(temp_dir: Path, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    src = os.environ if environ is None else environ
    keep_keys = ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "SYSTEMDRIVE")
    env: dict[str, str] = {}
    for key in keep_keys:
        for src_key, src_val in src.items():
            if src_key.upper() == key:
                env[key] = src_val
                break
    temp_str = str(temp_dir)
    env["TEMP"] = temp_str
    env["TMP"] = temp_str
    env["TMPDIR"] = temp_str
    env["HOME"] = temp_str
    return env


def build_git_env(
    temp_dir: Path,
    *,
    author_role: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    env = _base_sanitized_env(temp_dir, environ)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_ATTR_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    if author_role is not None:
        env["GIT_AUTHOR_NAME"] = f"Agency Agent {author_role}"
        env["GIT_AUTHOR_EMAIL"] = f"{author_role.lower()}@agency.local.invalid"
        env["GIT_COMMITTER_NAME"] = f"Agency Agent {author_role}"
        env["GIT_COMMITTER_EMAIL"] = f"{author_role.lower()}@agency.local.invalid"
    return env


def build_pytest_env(
    repo_root: Path,
    temp_dir: Path,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    env = _base_sanitized_env(temp_dir, environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTHONPATH"] = str(repo_root)
    return env