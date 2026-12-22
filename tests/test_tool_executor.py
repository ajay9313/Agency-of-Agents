import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.tool_executor.contracts import MVP_ROLE_POLICIES, ToolInvocation
from backend.tool_executor.executor import TrustedToolExecutor
from backend.workspace import _create_workspace


def _make_project(tmp_path: Path):
    storage_root = tmp_path / "projects"
    storage_root.mkdir(exist_ok=True)
    project_id = uuid4()
    ws = _create_workspace(project_id, storage_root, 1.0)
    return storage_root, project_id, Path(ws["workspace_path"])


def _invoke(
    executor: TrustedToolExecutor,
    project_id,
    role_code: str,
    tool_code: str,
    arguments: dict,
):
    return executor.execute(
        ToolInvocation(
            project_id=project_id,
            task_id=uuid4(),
            execution_id=uuid4(),
            lease_epoch=1,
            role_code=role_code,
            tool_code=tool_code,
            arguments=arguments,
        )
    )


def test_default_executor_fails_closed(tmp_path: Path):
    storage_root, project_id, _ = _make_project(tmp_path)
    executor = TrustedToolExecutor(storage_root=storage_root, min_free_disk_percent=1.0)
    res = _invoke(executor, project_id, "BE", "workspace.list_files", {"subdir": "repository"})
    assert res.status == "DENIED"
    assert res.error_code == "TOOL_NOT_AUTHORIZED"


def test_write_read_list_roundtrip_and_role_boundaries(tmp_path: Path):
    storage_root, project_id, _ = _make_project(tmp_path)
    executor = TrustedToolExecutor(
        storage_root=storage_root,
        role_policies=MVP_ROLE_POLICIES,
        min_free_disk_percent=1.0,
    )

    content = "def add(a: int, b: int) -> int:\n    return a + b\n"
    w = _invoke(
        executor,
        project_id,
        "BE",
        "workspace.write_file",
        {"subdir": "repository", "relative_path": "src/calc.py", "content": content},
    )
    assert w.status == "SUCCESS"
    assert w.output["sha256"] == hashlib.sha256(content.encode("utf-8")).hexdigest()

    r = _invoke(
        executor,
        project_id,
        "SE",
        "workspace.read_file",
        {"subdir": "repository", "relative_path": "src/calc.py"},
    )
    assert r.status == "SUCCESS"
    assert r.output["content"] == content

    # SE is read-only; QA cannot write repository/ but can write tests/
    assert _invoke(
        executor, project_id, "SE", "workspace.write_file",
        {"subdir": "docs", "relative_path": "note.md", "content": "nope"},
    ).status == "DENIED"
    assert _invoke(
        executor, project_id, "QA", "workspace.write_file",
        {"subdir": "repository", "relative_path": "src/bad.py", "content": "x = 1"},
    ).status == "DENIED"
    assert _invoke(
        executor, project_id, "QA", "workspace.write_file",
        {"subdir": "tests", "relative_path": "plan.md", "content": "# QA Plan\n"},
    ).status == "SUCCESS"

    listing = _invoke(executor, project_id, "PM", "workspace.list_files", {"subdir": "repository"})
    assert listing.status == "SUCCESS"
    paths = {e["path"] for e in listing.output["entries"]}
    assert "src" in paths and "src/calc.py" in paths

    # Artifacts directory is listable by PM, never writable via write_file
    art_write = _invoke(
        executor, project_id, "BE", "workspace.write_file",
        {"subdir": "artifacts", "relative_path": "fake.bin", "content": "bad"},
    )
    assert art_write.status == "INVALID_INPUT"


@pytest.mark.parametrize(
    "bad_path",
    [
        "../outside.txt",
        "src/../../outside.txt",
        "src\\calc.py",
        "C:/Windows/win.ini",
        "/etc/passwd",
        ".git/config",
        ".env",
        ".env.production",
        "certs/server.pem",
        "secrets/key.txt",
        "CON.txt",
        "bad.txt ",
        "-rf",
        "a\x00b.txt",
    ],
)
def test_path_policy_blocks_unsafe_paths(tmp_path: Path, bad_path: str):
    storage_root, project_id, _ = _make_project(tmp_path)
    executor = TrustedToolExecutor(
        storage_root=storage_root,
        role_policies=MVP_ROLE_POLICIES,
        min_free_disk_percent=1.0,
    )
    res = _invoke(
        executor,
        project_id,
        "BE",
        "workspace.write_file",
        {"subdir": "repository", "relative_path": bad_path, "content": "x"},
    )
    assert res.status in ("DENIED", "FAILED")


def test_cross_project_isolation_and_hard_link_rejected(tmp_path: Path):
    storage_root, proj_a, ws_a = _make_project(tmp_path)
    proj_b = uuid4()
    ws_b = Path(_create_workspace(proj_b, storage_root, 1.0)["workspace_path"])
    executor = TrustedToolExecutor(
        storage_root=storage_root,
        role_policies=MVP_ROLE_POLICIES,
        min_free_disk_percent=1.0,
    )

    secret_b = ws_b / "repository" / "b.txt"
    secret_b.write_text("project b only", encoding="utf-8")

    # Project A cannot traverse into project B
    cross = _invoke(
        executor, proj_a, "BE", "workspace.read_file",
        {"subdir": "repository", "relative_path": f"../../{proj_b}/repository/b.txt"},
    )
    assert cross.status == "DENIED"

    # Hard-linked file inside project A must be rejected
    linked = ws_a / "repository" / "linked.txt"
    os.link(secret_b, linked)
    hl = _invoke(
        executor, proj_a, "BE", "workspace.read_file",
        {"subdir": "repository", "relative_path": "linked.txt"},
    )
    assert hl.status == "DENIED"
    assert hl.error_code == "HARD_LINK_BLOCKED"


def test_disk_floor_guard(tmp_path: Path, monkeypatch):
    storage_root, project_id, _ = _make_project(tmp_path)
    executor = TrustedToolExecutor(
        storage_root=storage_root,
        role_policies=MVP_ROLE_POLICIES,
        min_free_disk_percent=15.0,
    )
    monkeypatch.setattr(
        "backend.tool_executor.policy.shutil.disk_usage",
        lambda _: SimpleNamespace(total=1000, used=900, free=100),
    )
    res = _invoke(
        executor, project_id, "BE", "workspace.write_file",
        {"subdir": "repository", "relative_path": "a.txt", "content": "hello"},
    )
    assert res.status == "FAILED"
    assert res.error_code == "INSUFFICIENT_DISK_SPACE"


def test_git_status_diff_commit_and_secret_block(tmp_path: Path):
    storage_root, project_id, _ = _make_project(tmp_path)
    executor = TrustedToolExecutor(
        storage_root=storage_root,
        role_policies=MVP_ROLE_POLICIES,
        min_free_disk_percent=1.0,
    )

    assert _invoke(executor, project_id, "BE", "workspace.write_file", {
        "subdir": "repository", "relative_path": "app.py", "content": "VALUE = 1\n",
    }).status == "SUCCESS"

    st = _invoke(executor, project_id, "BE", "git.status", {})
    assert st.status == "SUCCESS"
    assert st.output["clean"] is False
    assert any("app.py" in line for line in st.output["entries"])

    cm = _invoke(executor, project_id, "BE", "git.commit", {
        "paths": ["app.py"], "message": "feat: add initial app module",
    })
    assert cm.status == "SUCCESS"
    assert len(cm.output["commit_sha"]) == 40

    # Edit and verify git.diff + flag injection blocked
    assert _invoke(executor, project_id, "BE", "workspace.write_file", {
        "subdir": "repository", "relative_path": "app.py", "content": "VALUE = 2\n",
    }).status == "SUCCESS"
    diff = _invoke(executor, project_id, "SE", "git.diff", {"paths": ["app.py"]})
    assert diff.status == "SUCCESS"
    assert "+VALUE = 2" in diff.output["diff"]

    flag_inj = _invoke(executor, project_id, "SE", "git.diff", {"paths": ["--output=pwn"]})
    assert flag_inj.status == "FAILED"

    # Dynamically construct a fake provider token so this test file itself stays clean.
    fake_tok = "sk" + "-" + ("A" * 24)
    assert _invoke(executor, project_id, "BE", "workspace.write_file", {
        "subdir": "repository", "relative_path": "leak.py", "content": f"K = '{fake_tok}'\n",
    }).status == "SUCCESS"
    blocked = _invoke(executor, project_id, "BE", "git.commit", {
        "paths": ["leak.py"], "message": "bad commit",
    })
    assert blocked.status == "DENIED"
    assert blocked.error_code == "SECRET_DETECTED_IN_STAGED_CONTENT"


def test_pytest_runner_pass_fail_env_scrub_and_timeout(tmp_path: Path):
    storage_root, project_id, _ = _make_project(tmp_path)
    fake_env = {
        **os.environ,
        "AGENCY_GW_CRED_PM": "should-never-leak-to-pytest",
        "PGPASSWORD": "should-never-leak-to-pytest",
    }
    executor = TrustedToolExecutor(
        storage_root=storage_root,
        role_policies=MVP_ROLE_POLICIES,
        min_free_disk_percent=1.0,
        environ=fake_env,
    )

    assert _invoke(executor, project_id, "BE", "workspace.write_file", {
        "subdir": "repository",
        "relative_path": "tests/test_sample.py",
        "content": (
            "import os\n"
            "def test_ok_and_env_scrubbed():\n"
            "    assert 2 + 2 == 4\n"
            "    assert 'AGENCY_GW_CRED_PM' not in os.environ\n"
            "    assert 'PGPASSWORD' not in os.environ\n"
        ),
    }).status == "SUCCESS"

    pass_res = _invoke(executor, project_id, "QA", "pytest.run", {"target_paths": ["tests/test_sample.py"]})
    assert pass_res.status == "SUCCESS"
    assert pass_res.output["passed"] is True
    assert pass_res.output["exit_code"] == 0

    assert _invoke(executor, project_id, "BE", "workspace.write_file", {
        "subdir": "repository",
        "relative_path": "tests/test_fail.py",
        "content": "def test_boom():\n    assert 1 == 2\n",
    }).status == "SUCCESS"
    fail_res = _invoke(executor, project_id, "QA", "pytest.run", {"target_paths": ["tests/test_fail.py"]})
    assert fail_res.status == "SUCCESS"
    assert fail_res.output["passed"] is False
    assert fail_res.output["exit_code"] == 1

    # Flag injection in target_paths is blocked
    bad_target = _invoke(executor, project_id, "QA", "pytest.run", {"target_paths": ["-k"]})
    assert bad_target.status == "FAILED"

    # Hanging test hits timeout cleanly
    assert _invoke(executor, project_id, "BE", "workspace.write_file", {
        "subdir": "repository",
        "relative_path": "tests/test_hang.py",
        "content": "import time\ndef test_hang():\n    time.sleep(15)\n",
    }).status == "SUCCESS"
    to_res = _invoke(executor, project_id, "QA", "pytest.run", {
        "target_paths": ["tests/test_hang.py"],
        "timeout_seconds": 5,
    })
    assert to_res.status == "TIMEOUT"
    assert to_res.error_code == "TOOL_TIMEOUT"