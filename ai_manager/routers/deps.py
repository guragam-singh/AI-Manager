from __future__ import annotations

import os
import signal
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import HTTPException, status

import ai_manager.brain as brain
from ai_manager.brain import BrainFailure, BrainUnavailable
from ai_manager.llm import AllKeysFailed
from ai_manager.planner import PlanRejected, RunBusy
from ai_manager.planner_ai import PlannerBusy, PlannerError, PlannerNotReady
from ai_manager.runs import get_run
from ai_manager.stop import get_stop_state, running_run_ids

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

_desktop_mode: bool = False
_last_heartbeat: float | None = None
_shutdown_callback: Callable[[], None] | None = None


def set_desktop_mode(
    enabled: bool = True,
    on_shutdown: Callable[[], None] | None = None,
) -> None:
    global _desktop_mode, _shutdown_callback
    _desktop_mode = enabled
    _shutdown_callback = on_shutdown


def is_desktop_mode() -> bool:
    return _desktop_mode or os.environ.get("AI_MANAGER_DESKTOP") == "1"


def last_heartbeat() -> float | None:
    return _last_heartbeat


def reset_heartbeat() -> None:
    global _last_heartbeat
    _last_heartbeat = None


def touch_heartbeat() -> None:
    global _last_heartbeat
    _last_heartbeat = time.monotonic()


def trigger_shutdown() -> None:
    if _shutdown_callback is not None:
        threading.Timer(0.15, _shutdown_callback).start()
    elif os.environ.get("AI_MANAGER_TESTING") != "1":
        threading.Timer(0.15, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()


def _get_run_or_404(run_id: str) -> dict[str, Any]:
    try:
        return get_run(run_id)
    except (ValueError, LookupError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found",
        ) from exc



def _ensure_planner_can_run(run_id: str) -> None:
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


def _handle_planner_exception(exc: Exception) -> HTTPException:
    if isinstance(exc, PlannerBusy):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Planner is busy",
        )
    if isinstance(exc, RunBusy):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Run is already running",
        )
    if isinstance(exc, PlannerNotReady):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": "Planner is not ready", "unknown": exc.unknown},
        )
    if isinstance(exc, PlanRejected):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Plan rejected", "errors": exc.errors},
        )
    if isinstance(exc, BrainUnavailable):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )
    if isinstance(exc, BrainFailure):
        detail_msg = str(exc)
        if exc.attempts:
            parts = [
                f"{a.get('backend', '?')} ({a.get('error', '?')})"
                for a in exc.attempts[:4]
            ]
            detail_msg = f"{detail_msg}: {'; '.join(parts)}"
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=detail_msg,
        )
    if isinstance(exc, AllKeysFailed):
        if not exc.attempts:
            return HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="No usable API key. Add one in the API keys panel.",
            )
        kinds = ", ".join(str(a.get("kind", "error")) for a in exc.attempts)
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"All API keys failed: {kinds}",
        )
    if isinstance(exc, PlannerError):
        msg = str(exc)
        if (
            msg in ("No plan to extend", "Run is running", "Execution failed; create a new plan")
            or msg.startswith("Cannot extend plan")
        ):
            return HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=msg,
            )
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=msg,
        )
    if isinstance(exc, ValueError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="Planner failed",
    )

