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


@router.post("/api/runs/{run_id}/execute", status_code=status.HTTP_202_ACCEPTED)
async def api_execute_plan(
    run_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    run = _get_run_or_404(run_id)

    try:
        parsed = ExecuteRequest.model_validate(body if body is not None else {})
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    worker_name = parsed.worker
    scenario = "clean"
    auto_approve = parsed.auto_approve
    review = parsed.review
    fallback_names = parsed.fallback_workers

    if worker_name in fallback_names:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Fallback worker must not equal the main worker",
        )

    if shutil.which("git") is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Git is not installed or not on PATH",
        )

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

    try:
        plan = get_plan(run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Create a plan first",
        ) from exc

    if run.get("status") == "completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Plan already completed; create a new plan",
        )

    if run.get("status") == "failed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Execution failed; create a new plan",
        )

    if worker_name != "mock":
        spec = get_spec(worker_name)
        if spec is None or find_executable(spec.executable) is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"{worker_name} CLI not found on PATH",
            )

    for fb_name in fallback_names:
        if fb_name != "mock":
            fb_spec = get_spec(fb_name)
            if fb_spec is None or find_executable(fb_spec.executable) is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"{fb_name} CLI not found on PATH",
                )

    if review and not brain.available():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="AI review needs an active AI brain (agent CLI, API key, or Mock brain)",
        )

    if not is_approved(run_id, "plan", plan.version):
        if auto_approve and plan.flags:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Auto-approve refused: the spec or plan was flagged by "
                    "the injection scan; approve manually"
                ),
            )
        if auto_approve:
            grant_approval(run_id, "plan", plan.version, "policy")
        else:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Plan not approved",
            )

    fallback_workers = [get_worker(fb_name, "clean") for fb_name in fallback_names]
    cfg = settings_store.load_settings()
    eff_parallel = (
        parsed.max_parallel
        if parsed.max_parallel is not None
        else int(cfg.get("max_parallel", 1))
    )

    extra_worker_names: set[str] = set()
    if parsed.workers:
        extra_worker_names.update(parsed.workers.values())
    for t in plan.tasks:
        if t.agent:
            extra_worker_names.add(t.agent)

    for w_name in sorted(extra_worker_names):
        if w_name != "mock":
            w_spec = get_spec(w_name)
            if w_spec is None or find_executable(w_spec.executable) is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"{w_name} CLI not found on PATH",
                )

    primary_adapter = get_worker(worker_name, scenario)
    workers_map: dict[str, Any] = {primary_adapter.name: primary_adapter}
    for w_name in sorted(extra_worker_names):
        if w_name not in workers_map:
            workers_map[w_name] = get_worker(w_name, scenario if w_name == "mock" else "clean")

    assignment_map = dict(parsed.workers or {})
    if parsed.auto_assign:
        candidate_list = list(workers_map.keys())
        computed = assign_agents(plan, workers=candidate_list, default_worker=worker_name, settings=cfg)
        for tid, ag in computed.items():
            assignment_map.setdefault(tid, ag)

    task = asyncio.create_task(
        execute_plan(
            run_id,
            primary_adapter,
            scenario,
            review=review,
            fallbacks=fallback_workers,
            workers=workers_map,
            assignment=assignment_map or None,
            max_parallel=eff_parallel,
        )
    )
    register_task(run_id, task)
    # Yield once so the task enters its try/except block before any immediate stop.
    await asyncio.sleep(0)
    return {
        "started": True,
        "worker": worker_name,
        "scenario": scenario,
        "max_parallel": eff_parallel,
    }


