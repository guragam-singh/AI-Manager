from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from ai_manager.config import OUTPUT_TAIL_CHARS, TEST_TIMEOUT_SECONDS
from ai_manager.gitops import ensure_inside, git
from ai_manager.proc import run_command, safe_env
from ai_manager.redact import redact
from ai_manager.sandbox import run_dir
from ai_manager.trace import validate_run_id
from ai_manager.workspace import get_workspace


def _normalize_rel_path(path: str) -> str:
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def check_zone(changed_paths: list[str], zone: list[str]) -> list[str]:
    violations: list[str] = []
    for raw in changed_paths:
        norm = _normalize_rel_path(raw)
        if not norm:
            violations.append(norm)
            continue
        if norm.startswith("/") or ".." in norm.split("/"):
            violations.append(norm)
            continue
        if norm.startswith(".hub/") or norm == ".hub" or norm.startswith(".git"):
            violations.append(norm)
            continue
        if not any(norm.startswith(entry) for entry in zone):
            violations.append(norm)
    return violations


async def changed_files(run_id: str, worktree: Path, base_sha: str) -> list[str]:
    res = await git(
        run_id,
        ["diff", "--name-only", "-z", base_sha, "HEAD"],
        cwd=worktree,
    )
    if res.timed_out or res.returncode != 0:
        raise RuntimeError(
            f"git diff failed ({res.returncode}): {res.output.strip()}"
        )
    return [entry for entry in res.stdout.split("\0") if entry]


async def symlinks(run_id: str, worktree: Path) -> list[str]:
    res = await git(run_id, ["ls-files", "-s", "-z"], cwd=worktree)
    if res.timed_out or res.returncode != 0:
        raise RuntimeError(
            f"git ls-files failed ({res.returncode}): {res.output.strip()}"
        )
    found: list[str] = []
    for entry in res.stdout.split("\0"):
        if not entry or "\t" not in entry:
            continue
        meta, path = entry.split("\t", 1)
        mode = meta.split(" ", 1)[0]
        if mode == "120000":
            found.append(path)
    return found


async def current_branch(run_id: str, worktree: Path) -> str:
    res = await git(
        run_id,
        ["rev-parse", "--abbrev-ref", "HEAD"],
        cwd=worktree,
    )
    if res.timed_out or res.returncode != 0:
        raise RuntimeError(
            f"git rev-parse failed ({res.returncode}): {res.output.strip()}"
        )
    return res.stdout.strip()


@dataclass
class TestResult:
    passed: bool
    exit_code: int
    output_tail: str
    summary: str


async def _test_python_for_worktree(run_id: str, worktree: Path) -> str:
    req_files = [
        p
        for rel in ("requirements.txt", "api/requirements.txt", "backend/requirements.txt")
        if (p := worktree / rel).is_file()
    ]
    if not req_files:
        return sys.executable

    venv_dir = run_dir(run_id) / "test_venv"
    venv_py = (
        venv_dir / "Scripts" / "python.exe"
        if os.name == "nt"
        else venv_dir / "bin" / "python"
    )
    if not venv_py.is_file():
        base_py = getattr(sys, "_base_executable", None)
        base_exe = str(base_py) if base_py and Path(base_py).is_file() else sys.executable
        mk = await run_command(
            [base_exe, "-m", "venv", str(venv_dir)],
            cwd=worktree,
            timeout=120.0,
            env=safe_env(),
        )
        if mk.returncode != 0 or not venv_py.is_file():
            return sys.executable

    install_cmd = [str(venv_py), "-m", "pip", "install", "-q", "pytest"]
    for req in req_files:
        install_cmd.extend(["-r", str(req)])
    await run_command(
        install_cmd,
        cwd=worktree,
        timeout=TEST_TIMEOUT_SECONDS,
        env=safe_env(),
    )
    return str(venv_py)


async def run_tests(run_id: str, worktree: Path) -> TestResult:
    validate_run_id(run_id)
    ensure_inside(worktree, get_workspace(run_id))

    test_python = await _test_python_for_worktree(run_id, worktree)

    res = await run_command(
        [
            test_python,
            "-m",
            "pytest",
            "-q",
            "-c",
            "pytest.ini",
            "-p",
            "no:cacheprovider",
        ],
        cwd=worktree,
        timeout=TEST_TIMEOUT_SECONDS,
        env=safe_env(),
    )

    combined = res.output
    output_tail = str(redact(combined[-OUTPUT_TAIL_CHARS:]))

    if res.timed_out:
        return TestResult(
            passed=False,
            exit_code=-1,
            output_tail=output_tail,
            summary="timeout",
        )

    passed = res.returncode in (0, 5)
    lines = [line.strip() for line in combined.splitlines() if line.strip()]
    summary = (
        str(redact(lines[-1]))[:200]
        if lines
        else f"exit code {res.returncode}"
    )
    return TestResult(
        passed=passed,
        exit_code=res.returncode,
        output_tail=output_tail,
        summary=summary,
    )
