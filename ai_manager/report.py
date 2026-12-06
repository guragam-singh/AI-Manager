from __future__ import annotations

from pathlib import Path

from ai_manager.events import record_event
from ai_manager.gitops import git
from ai_manager.planner import get_plan
from ai_manager.runs import get_run
from ai_manager.sandbox import repo_dir, run_dir
from ai_manager.trace import read_records, utc_now_iso, validate_run_id


def report_path(run_id: str) -> Path:
    validate_run_id(run_id)
    return run_dir(run_id) / "report.md"


def get_report(run_id: str) -> str:
    path = report_path(run_id)
    if not path.is_file():
        raise LookupError("No report yet")
    return path.read_text(encoding="utf-8")


async def write_report(run_id: str) -> None:
    run = get_run(run_id)
    plan = get_plan(run_id)
    records = read_records(run_id)

    started_events = [r for r in records if r.get("type") == "execution_started"]
    latest_start = started_events[-1] if started_events else {}
    start_data = latest_start.get("data", {})
    worker_name = start_data.get("worker", "mock")
    finished_ts = utc_now_iso()
    result_status = run.get("status", "failed")

    tree_lines: list[str] = []
    repo = repo_dir(run_id)
    if (repo / ".git").exists():
        tree_res = await git(
            run_id,
            ["ls-tree", "-r", "--name-only", "integration"],
            cwd=repo,
        )
        if tree_res.returncode == 0:
            tree_lines = [
                line.strip()
                for line in tree_res.stdout.splitlines()
                if line.strip()
                and not line.strip().startswith(".hub/")
                and line.strip() != ".hub"
            ]

    lines: list[str] = [
        f"# Report: {run['title']}",
        f"- Result: {result_status} | Finished: {finished_ts}",
        f"- Project folder: {repo_dir(run_id)}",
        "",
        "## Tasks",
        "| ID | Title | Role | Agent | Attempts | Status |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for task in plan.tasks:
        lines.append(
            f"| {task.id} | {task.title} | {task.role} | {task.agent or worker_name} | {task.attempts} | {task.status.value} |"
        )

    lines.extend(["", "## Files on integration"])
    if tree_lines:
        lines.append(" • ".join(f"`{entry}`" for entry in tree_lines))
    else:
        lines.append("none")

    report_path(run_id).write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    record_event(
        run_id,
        "report_written",
        "system",
        {"result": result_status},
    )
