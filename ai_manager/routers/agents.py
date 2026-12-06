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


@router.get("/api/agents")
async def api_agents() -> list[dict[str, Any]]:
    return await detect_agents()


@router.get("/api/agents/scan-path")
def api_scan_path() -> list[dict[str, Any]]:
    return scan_path()


@router.get("/api/agents/{name}/models")
async def api_agent_models(name: str, refresh: int = 0) -> dict[str, Any]:
    try:
        catalog = await list_models(name, refresh=bool(refresh))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return {
        **catalog,
        "name": name,
        "suggestions": suggest_tiers(catalog.get("models") or []),
    }


@router.post("/api/agents/{name}/test")
async def api_test_agent(
    name: str,
    response: Response,
    payload: TestAgentRequest | None = Body(default=None),
) -> dict[str, Any]:
    spec = get_spec(name)
    if spec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown agent: {name}",
        )
    if find_executable(spec.executable) is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{name} CLI not found on PATH",
        )
    req = payload or TestAgentRequest()
    if req.background:
        started = agent_test.run_agent_test_background(
            name,
            use_profile=req.use_profile,
            brain=req.brain,
            timeout=req.timeout,
        )
        if not started:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"{name} test is already running",
            )
        response.status_code = status.HTTP_202_ACCEPTED
        return {"name": name, "started": True, "testing": True}
    return await agent_test.run_agent_test(
        name,
        use_profile=req.use_profile,
        brain=req.brain,
        timeout=req.timeout,
    )


@router.get("/api/agents/{name}/test/status")
def api_agent_test_status(name: str) -> dict[str, Any]:
    if get_spec(name) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown agent: {name}",
        )
    tests = settings_store.load_settings().get("agent_tests") or {}
    return {
        "name": name,
        "testing": name in agent_test.testing,
        "last_test": tests.get(name),
    }


@router.post("/api/agents/custom", status_code=status.HTTP_201_CREATED)
def api_add_custom_agent(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return settings_store.add_custom_agent(body)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.delete("/api/agents/custom/{name}", status_code=status.HTTP_204_NO_CONTENT)
def api_remove_custom_agent(name: str) -> Response:
    try:
        settings_store.remove_custom_agent(name)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)

