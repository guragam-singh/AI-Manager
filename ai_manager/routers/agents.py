from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Response, status

import ai_manager.agent_test as agent_test
import ai_manager.settings as settings_store
from ai_manager.adapters import (
    detect_agents,
    find_executable,
    get_spec,
    list_models,
    scan_path,
    suggest_tiers,
)
from ai_manager.schemas import TestAgentRequest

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

