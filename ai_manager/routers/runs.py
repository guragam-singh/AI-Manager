from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, StreamingResponse

import ai_manager.agent_test as agent_test
import ai_manager.app_runner as app_runner
import ai_manager.brain as brain
import ai_manager.diagnostics as diagnostics
import ai_manager.keys as keys
import ai_manager.llm as llm
import ai_manager.planner_ai as planner_ai
import ai_manager.settings as settings_store
import ai_manager.setup_auto as setup_auto
import ai_manager.usage as usage_store
import ai_manager.workspace as workspace
from ai_manager import __version__
from ai_manager.adapters import (
    detect_agents,
    find_executable,
    get_spec,
    get_worker,
    list_models,
    scan_path,
    suggest_tiers,
)
from ai_manager.assign import assign_agents, eligible_agents
from ai_manager.engine import execute_plan
from ai_manager.events import record_event, subscribe, unsubscribe
from ai_manager.gitops import ensure_inside, git
from ai_manager.planner import PlanRejected, RunBusy, create_plan, get_plan, save_plan
from ai_manager.policy import PolicyViolation, grant_approval, is_approved
from ai_manager.report import get_report
from ai_manager.routers.deps import (
    WEB_DIR,
    _ensure_planner_can_run,
    _get_run_or_404,
    _handle_planner_exception,
    is_desktop_mode,
    touch_heartbeat,
    trigger_shutdown,
)
from ai_manager.runs import create_run, get_run, list_runs
from ai_manager.sandbox import (
    AlreadyReleased,
    ReleaseFailed,
    release_to_main,
    repo_dir,
)
from ai_manager.schemas import (
    AddKeyRequest,
    ApproveRequest,
    AskBrainRequest,
    AssignAgentRequest,
    AssignmentPreviewRequest,
    ChatMessageRequest,
    ClientErrorRequest,
    CreateRunRequest,
    ExecuteRequest,
    ExtendPlanRequest,
    GeneratePlanRequest,
    ResearchRequest,
    SetRunWorkspaceRequest,
    StopRequest,
    TestAgentRequest,
    ValidateWorkspaceRequest,
)
from ai_manager.stop import (
    cancel_all,
    clear_stop,
    get_running_tasks,
    get_stop_state,
    register_task,
    request_stop,
    running_run_ids,
)
from ai_manager.system_check import run_checks
from ai_manager.trace import read_records, verify_trace
from ai_manager.unattended import ExportBlockedError, TraceIntegrityError, export_trace
from ai_manager.workspace import WorkspaceError

router = APIRouter()


@router.post("/api/runs", status_code=status.HTTP_201_CREATED)
def api_create_run(payload: CreateRunRequest) -> dict[str, Any]:
    try:
        return create_run(payload.title, payload.spec, parent_dir=payload.parent_dir)
    except (ValueError, WorkspaceError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.post("/api/runs/{run_id}/workspace")
def api_set_run_workspace(
    run_id: str,
    payload: SetRunWorkspaceRequest,
) -> dict[str, Any]:
    _get_run_or_404(run_id)
    try:
        return workspace.set_workspace(
            run_id,
            payload.parent_dir,
            title=payload.title,
        )
    except WorkspaceError as exc:
        msg = str(exc)
        code = (
            status.HTTP_409_CONFLICT
            if "before the first execution" in msg
            else status.HTTP_422_UNPROCESSABLE_ENTITY
        )
        raise HTTPException(status_code=code, detail=msg) from exc


@router.get("/api/runs")
def api_list_runs() -> list[dict[str, Any]]:
    return [
        {k: v for k, v in run.items() if k != "spec"}
        for run in list_runs()
    ]


@router.get("/api/runs/{run_id}")
def api_get_run(run_id: str) -> dict[str, Any]:
    return _get_run_or_404(run_id)


@router.post("/api/runs/{run_id}/plan", status_code=status.HTTP_201_CREATED)
def api_create_plan(
    run_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    run = _get_run_or_404(run_id)

    if get_stop_state()["stop_requested"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Stop is active; resume first",
        )

    if run.get("status") == "running" or run_id in running_run_ids():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Run is already running",
        )

    raw_plan: dict[str, Any] | None = None
    if body is not None:
        extra_keys = sorted(set(body.keys()) - {"plan"})
        if extra_keys:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "message": "Plan rejected",
                    "errors": [f"Unexpected field: {key}" for key in extra_keys],
                },
            )
        plan_val = body.get("plan")
        if plan_val is not None:
            if not isinstance(plan_val, dict):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail={
                        "message": "Plan rejected",
                        "errors": ["plan must be an object"],
                    },
                )
            raw_plan = plan_val

    try:
        plan = create_plan(run_id, raw_plan)
    except PlanRejected as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Plan rejected", "errors": exc.errors},
        ) from exc
    except RunBusy as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return plan.model_dump(mode="json")


@router.get("/api/runs/{run_id}/plan")
def api_get_plan(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    try:
        plan = get_plan(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No plan yet",
        ) from exc
    return plan.model_dump(mode="json")



@router.get("/api/runs/{run_id}/chat")
def api_get_chat(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    return planner_ai.get_chat(run_id)


@router.post("/api/runs/{run_id}/chat")
async def api_post_chat(
    run_id: str,
    payload: ChatMessageRequest,
) -> dict[str, Any]:
    _ensure_planner_can_run(run_id)
    try:
        return await planner_ai.chat_turn(run_id, payload.message)
    except Exception as exc:
        raise _handle_planner_exception(exc) from exc


@router.post("/api/runs/{run_id}/plan/generate", status_code=status.HTTP_201_CREATED)
async def api_generate_plan(
    run_id: str,
    payload: GeneratePlanRequest | None = Body(default=None),
) -> dict[str, Any]:
    _ensure_planner_can_run(run_id)
    force = payload.force if payload is not None else False
    try:
        plan = await planner_ai.generate_plan(run_id, force=force)
    except Exception as exc:
        raise _handle_planner_exception(exc) from exc
    return plan.model_dump(mode="json")


@router.post("/api/runs/{run_id}/plan/extend", status_code=status.HTTP_201_CREATED)
async def api_extend_plan(
    run_id: str,
    payload: ExtendPlanRequest,
) -> dict[str, Any]:
    _ensure_planner_can_run(run_id)
    try:
        plan = await planner_ai.extend_plan(run_id, payload.request)
    except Exception as exc:
        raise _handle_planner_exception(exc) from exc
    return plan.model_dump(mode="json")


@router.post("/api/runs/{run_id}/research")
async def api_research(
    run_id: str,
    payload: ResearchRequest,
) -> dict[str, Any]:
    _get_run_or_404(run_id)
    try:
        return await planner_ai.research(run_id, payload.question)
    except Exception as exc:
        raise _handle_planner_exception(exc) from exc




@router.post("/api/runs/{run_id}/assignment-preview")
def api_assignment_preview(
    run_id: str,
    payload: AssignmentPreviewRequest | None = Body(default=None),
) -> dict[str, Any]:
    _get_run_or_404(run_id)
    try:
        plan = get_plan(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Create a plan first",
        ) from exc
    cfg = settings_store.load_settings()
    req = payload or AssignmentPreviewRequest()
    return {
        "assignment": assign_agents(
            plan,
            workers=req.workers,
            default_worker=req.default_worker,
            settings=cfg,
        ),
        "eligible": eligible_agents(cfg, candidates=req.workers),
    }


@router.put("/api/runs/{run_id}/tasks/{task_id}/agent")
def api_set_task_agent(
    run_id: str,
    task_id: str,
    payload: AssignAgentRequest,
) -> dict[str, Any]:
    run = _get_run_or_404(run_id)
    if run.get("status") == "running" or run_id in running_run_ids():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot edit task agent while run is running",
        )
    try:
        plan = get_plan(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Create a plan first",
        ) from exc
    target_task = next((t for t in plan.tasks if t.id == task_id), None)
    if target_task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task not found: {task_id}",
        )
    target_task.agent = payload.agent
    save_plan(run_id, plan)
    return target_task.model_dump(mode="json")



@router.post("/api/runs/{run_id}/approve")
def api_approve(
    run_id: str,
    payload: ApproveRequest,
) -> dict[str, Any]:
    run = _get_run_or_404(run_id)
    try:
        plan = get_plan(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Nothing to approve"
                if payload.gate == "plan"
                else "Run is not completed"
            ),
        ) from exc

    if payload.gate == "plan":
        if run.get("status") not in ("planned", "stopped"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Nothing to approve",
            )
    else:
        if run.get("status") != "completed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Run is not completed",
            )

    grant_approval(run_id, payload.gate, plan.version, "user")
    return {
        "approved": True,
        "gate": payload.gate,
        "version": plan.version,
    }


@router.post("/api/runs/{run_id}/release")
async def api_release(run_id: str) -> dict[str, Any]:
    run = _get_run_or_404(run_id)
    if run.get("status") != "completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Run is not completed",
        )
    if shutil.which("git") is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Git is not installed or not on PATH",
        )
    try:
        short_sha = await release_to_main(run_id)
    except PolicyViolation as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Release not approved"
            if exc.rule == "release_approval"
            else str(exc),
        ) from exc
    except AlreadyReleased as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Already released",
        ) from exc
    except (ReleaseFailed, LookupError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return {"released": True, "commit": short_sha}


@router.get("/api/runs/{run_id}/app-status")
def api_app_status(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    return app_runner.get_project_app_status(run_id)


@router.post("/api/runs/{run_id}/launch")
async def api_launch_app(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    try:
        return await app_runner.launch_project_app(run_id, open_browser=True)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


@router.post("/api/runs/{run_id}/stop-app")
def api_stop_app(run_id: str) -> dict[str, bool]:
    _get_run_or_404(run_id)
    return {"stopped": app_runner.stop_project_app(run_id)}


@router.get("/api/runs/{run_id}/report")
def api_get_report(run_id: str) -> dict[str, str]:
    _get_run_or_404(run_id)
    try:
        markdown = get_report(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No report yet",
        ) from exc
    return {"markdown": markdown}


@router.get("/api/runs/{run_id}/events")
async def api_run_events(run_id: str, request: Request) -> StreamingResponse:
    _get_run_or_404(run_id)

    async def event_stream():
        queue = subscribe(run_id)
        try:
            last_seq = 0
            for record in read_records(run_id):
                yield f"data: {json.dumps(record, ensure_ascii=False)}\n\n"
                last_seq = max(last_seq, int(record.get("seq", 0)))

            while not await request.is_disconnected():
                try:
                    record = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                seq = int(record.get("seq", 0))
                if seq > last_seq:
                    last_seq = seq
                    yield f"data: {json.dumps(record, ensure_ascii=False)}\n\n"
        finally:
            unsubscribe(run_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )


@router.get("/api/runs/{run_id}/trace/verify")
def api_verify_trace(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    return verify_trace(run_id)


@router.get("/api/runs/{run_id}/tasks/{task_id}")
async def api_get_task_detail(run_id: str, task_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    if not TASK_ID_PATTERN.match(task_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Invalid task ID: {task_id}",
        )
    try:
        plan = get_plan(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Plan not created yet",
        ) from exc
    task = next((t for t in plan.tasks if t.id == task_id), None)
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task not found: {task_id}",
        )

    records = read_records(run_id)
    task_events = [
        r
        for r in records
        if isinstance(r.get("data"), dict) and r["data"].get("task_id") == task_id
    ]

    diff_files: list[str] = []
    repo = repo_dir(run_id)
    if (repo / ".git").exists():
        branch_res = await git(run_id, ["diff", "--name-only", f"main..agent/{task_id}"], cwd=repo)
        if branch_res.returncode == 0:
            diff_files = [ln.strip() for ln in branch_res.stdout.splitlines() if ln.strip()]

    log_tail = ""
    logs_dir = repo.parent / "logs"
    if logs_dir.is_dir():
        matched_logs = sorted(logs_dir.glob(f"{task_id}*.log"), key=lambda p: p.stat().st_mtime)
        if matched_logs:
            try:
                log_tail = matched_logs[-1].read_text(encoding="utf-8", errors="replace")[-4000:]
            except OSError:
                log_tail = ""

    return {
        "run_id": run_id,
        "task": task.model_dump(mode="json"),
        "events": task_events,
        "diff_files": diff_files,
        "log_tail": log_tail,
    }


@router.get("/api/runs/{run_id}/files")
async def api_get_run_files(run_id: str) -> dict[str, Any]:
    run = _get_run_or_404(run_id)
    repo = repo_dir(run_id)
    files: list[str] = []
    commits: list[str] = []
    branch = "integration"

    if (repo / ".git").exists():
        rev_integ = await git(run_id, ["rev-parse", "--verify", "integration"], cwd=repo)
        if rev_integ.returncode != 0:
            branch = "main"
        tree_res = await git(run_id, ["ls-tree", "-r", "--name-only", branch], cwd=repo)
        if tree_res.returncode == 0:
            files = [
                ln.strip()
                for ln in tree_res.stdout.splitlines()
                if ln.strip() and not ln.strip().startswith(".hub/") and ln.strip() != ".hub"
            ]
        log_res = await git(run_id, ["log", "--oneline", "-n", "20", branch], cwd=repo)
        if log_res.returncode == 0:
            commits = [ln.strip() for ln in log_res.stdout.splitlines() if ln.strip()]

    return {
        "run_id": run_id,
        "project_dir": run.get("project_dir") or str(repo),
        "branch": branch,
        "files": files,
        "commits": commits,
    }


@router.post("/api/runs/{run_id}/open-folder")
def api_open_run_folder(run_id: str) -> dict[str, Any]:
    run = _get_run_or_404(run_id)
    raw_target = run.get("project_dir")
    target = Path(raw_target) if raw_target else repo_dir(run_id)
    if not target.is_dir():
        target = repo_dir(run_id).parent
    if not target.is_dir():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project folder not found on disk",
        )
    resolved = target.resolve()
    if os.environ.get("AI_MANAGER_TESTING") != "1":
        if sys.platform == "win32":
            os.startfile(str(resolved))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(resolved)])
        else:
            subprocess.Popen(["xdg-open", str(resolved)])
    return {"opened": True, "path": str(resolved)}


@router.get("/api/runs/{run_id}/trace")
def api_get_trace(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    records = read_records(run_id)
    verification = verify_trace(run_id)
    return {
        "run_id": run_id,
        "valid": bool(verification.get("valid")),
        "records": records,
        "verification": verification,
    }


@router.post("/api/runs/{run_id}/export-trace")
def api_export_trace(run_id: str) -> dict[str, Any]:
    _get_run_or_404(run_id)
    try:
        return export_trace(run_id)
    except TraceIntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except ExportBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

