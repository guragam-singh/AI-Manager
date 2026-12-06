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


@router.get("/api/diagnostics")
async def api_diagnostics() -> dict[str, Any]:
    return await diagnostics.collect_diagnostics()


@router.post("/api/client-error", status_code=status.HTTP_204_NO_CONTENT)
def api_client_error(payload: ClientErrorRequest) -> Response:
    diagnostics.record_error(
        kind="client",
        message=payload.message,
        source=payload.source,
        line=payload.line,
        traceback_text=payload.stack,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)



@router.get("/")
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@router.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@router.get("/api/status")
def api_status() -> dict[str, Any]:
    return {**get_stop_state(), "desktop": is_desktop_mode()}



@router.get("/api/system-check")
async def api_system_check() -> dict[str, Any]:
    res = await run_checks()
    res["brain"] = brain.describe(res.get("settings"))
    return res


@router.post("/api/setup/auto", status_code=status.HTTP_202_ACCEPTED)
async def api_start_auto_setup() -> dict[str, Any]:
    started = setup_auto.start_auto_setup()
    if not started:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Already running",
        )
    await asyncio.sleep(0)
    return setup_auto.get_auto_setup_state()


@router.get("/api/setup/auto")
def api_get_auto_setup() -> dict[str, Any]:
    return setup_auto.get_auto_setup_state()


@router.get("/api/settings")
def api_get_settings() -> dict[str, Any]:
    return settings_store.load_settings()


@router.patch("/api/settings")
@router.put("/api/settings")
def api_update_settings(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return settings_store.update_settings(body)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.get("/api/brain")
def api_get_brain() -> dict[str, Any]:
    return brain.describe()


@router.post("/api/brain/ask")
async def api_brain_ask(payload: AskBrainRequest) -> dict[str, Any]:
    if payload.run_id:
        _get_run_or_404(payload.run_id)
    try:
        return await planner_ai.ask_messages(payload.question, run_id=payload.run_id)
    except Exception as exc:
        raise _handle_planner_exception(exc) from exc


@router.post("/api/workspace/pick-folder")
async def api_pick_workspace_folder() -> dict[str, Any]:
    try:
        chosen = await workspace.pick_folder()
    except WorkspaceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return {"folder": chosen}


@router.post("/api/workspace/validate")
def api_validate_workspace(payload: ValidateWorkspaceRequest) -> dict[str, Any]:
    try:
        resolved = workspace.validate_parent(payload.parent_dir)
    except WorkspaceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return {"ok": True, "path": str(resolved)}


@router.get("/api/keys")
def api_list_keys() -> list[dict[str, Any]]:
    return [keys.public_view(entry) for entry in keys.load_entries()]


@router.post("/api/keys", status_code=status.HTTP_201_CREATED)
def api_add_key(payload: AddKeyRequest) -> dict[str, Any]:
    try:
        entry = keys.add_key(
            payload.provider,
            payload.key,
            payload.label,
            payload.model,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return keys.public_view(entry)


@router.post("/api/keys/{key_id}/test")
async def api_test_key(key_id: str) -> dict[str, Any]:
    try:
        keys.get_entry(key_id)
    except (ValueError, LookupError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Key not found",
        ) from exc
    return await llm.test_key(key_id)


@router.delete("/api/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
def api_delete_key(key_id: str) -> Response:
    try:
        entry = keys.get_entry(key_id)
    except (ValueError, LookupError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Key not found",
        ) from exc

    if entry.source == "env":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Key comes from the environment",
        )

    try:
        keys.delete_key(key_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Key not found",
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)



@router.get("/api/usage")
def api_usage(days: int = 14) -> dict[str, Any]:
    return usage_store.load_usage(days=days)



@router.post("/api/stop")
async def api_stop(
    body: StopRequest | None = Body(default=None),
) -> dict[str, Any]:
    reason = "Stop button"
    if body is not None and body.reason.strip():
        reason = body.reason.strip()

    request_stop(reason)
    active_ids = running_run_ids()
    tasks = get_running_tasks()

    for active_id in active_ids:
        record_event(
            active_id,
            "stop_requested",
            "user",
            {"reason": reason},
        )

    cancelled_runs = cancel_all()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)

    return {
        "stop_requested": True,
        "cancelled_runs": cancelled_runs,
    }


@router.post("/api/resume")
def api_resume() -> dict[str, Any]:
    return clear_stop()



@router.get("/api/heartbeat")
def api_heartbeat() -> dict[str, Any]:
    touch_heartbeat()
    return {"ok": True, "desktop": is_desktop_mode()}


@router.post("/api/shutdown")
def api_shutdown() -> dict[str, Any]:
    if not is_desktop_mode():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Shutdown is only enabled in desktop mode",
        )
    trigger_shutdown()
    return {"shutting_down": True}
