from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import traceback
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

import ai_manager.app_runner as app_runner
import ai_manager.diagnostics as diagnostics
from ai_manager import __version__
from ai_manager.events import record_event
from ai_manager.planner import get_plan, save_plan
from ai_manager.routers import agents, execution, runs, system
from ai_manager.routers.deps import (
    WEB_DIR,
    is_desktop_mode,
    last_heartbeat,
    reset_heartbeat,
    set_desktop_mode,
)
from ai_manager.runs import list_runs, update_status
from ai_manager.sandbox import repo_dir, restore_integration, sandbox_json_path
from ai_manager.schemas import ExecuteRequest
from ai_manager.stop import cancel_all, get_running_tasks
from ai_manager.tasks import TaskState, transition


@asynccontextmanager
async def lifespan(_app: FastAPI):
    for run in list_runs():
        if run.get("status") == "running":
            run_id = run["id"]
            update_status(run_id, "stopped")
            record_event(
                run_id,
                "run_interrupted",
                "system",
                {"reason": "server restarted"},
            )
            try:
                plan = get_plan(run_id)
            except LookupError:
                plan = None
            if plan is not None:
                changed = False
                for task in plan.tasks:
                    if task.status in (TaskState.RUNNING, TaskState.REVIEW):
                        old_state = transition(
                            task, TaskState.PLANNED, "server restarted"
                        )
                        task.attempts = max(0, task.attempts - 1)
                        record_event(
                            run_id,
                            "task_state_changed",
                            "system",
                            {
                                "task_id": task.id,
                                "from": old_state.value,
                                "to": TaskState.PLANNED.value,
                                "reason": "server restarted",
                                "simulated": False,
                            },
                        )
                        changed = True
                if changed:
                    save_plan(run_id, plan)
            if (repo_dir(run_id) / ".git").exists() and sandbox_json_path(
                run_id
            ).is_file():
                try:
                    await restore_integration(run_id)
                except Exception:
                    pass
    yield
    tasks = get_running_tasks()
    if tasks:
        cancel_all()
        await asyncio.gather(*tasks, return_exceptions=True)
    app_runner.stop_all_project_apps()


app = FastAPI(title="AI-Manager", version=__version__, lifespan=lifespan)
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")

_MAX_BODY_BYTES = 1_000_000
_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_BODY_METHODS = {"POST", "PUT", "PATCH"}
_ALLOWED_ORIGINS = {"127.0.0.1", "localhost", "::1"}
_SECURITY_HEADERS: list[tuple[bytes, bytes]] = [
    (
        b"content-security-policy",
        b"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'",
    ),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
]


def _extract_hostname(host_header: str) -> str | None:
    host = host_header.strip().lower()
    if not host:
        return None
    if host.startswith("["):
        if "]" not in host:
            return None
        end = host.index("]")
        bracketed = host[: end + 1]
        rest = host[end + 1 :]
        if rest and (not rest.startswith(":") or not rest[1:].isdigit()):
            return None
        return bracketed
    if ":" in host:
        name, port = host.split(":", 1)
        if not port.isdigit():
            return None
        return name
    return host


def _extra_allowed_hosts() -> set[str]:
    extras: set[str] = set()
    raw_hosts = os.environ.get("AI_MANAGER_ALLOWED_HOSTS", "")
    render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "")
    for item in [*raw_hosts.split(","), render_host]:
        cleaned = item.strip().lower()
        if not cleaned:
            continue
        if "://" in cleaned:
            cleaned = (urlparse(cleaned).hostname or "").lower()
        else:
            cleaned = _extract_hostname(cleaned) or ""
        if cleaned:
            extras.add(cleaned)
    return extras


def _is_allowed_origin(raw_url: str) -> bool:
    value = raw_url.strip()
    if not value or value.lower() == "null":
        return False
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https"):
        return False
    hostname = (parsed.hostname or "").lower()
    return hostname in (_ALLOWED_ORIGINS | _extra_allowed_hosts())


async def _send_json_error(
    send: Any, status_code: int, detail: str
) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        *_SECURITY_HEADERS,
    ]
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": headers,
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


class SecurityMiddleware:
    """Enforce loopback Host, Origin/CSRF checks, size/JSON limits, and security headers."""

    def __init__(self, asgi_app: Any) -> None:
        self.asgi_app = asgi_app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.asgi_app(scope, receive, send)
            return

        headers: dict[str, str] = {}
        for raw_k, raw_v in scope.get("headers", ()):
            headers[raw_k.decode("latin-1").lower()] = raw_v.decode("latin-1")

        hostname = _extract_hostname(headers.get("host", ""))
        allowed_hosts = {"127.0.0.1", "localhost", "[::1]"} | _extra_allowed_hosts()
        if os.environ.get("AI_MANAGER_TESTING") == "1":
            allowed_hosts.add("testserver")
        if hostname not in allowed_hosts:
            await _send_json_error(send, 403, "Forbidden Host header")
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", "/"))

        if method in _MUTATING_METHODS:
            origin = headers.get("origin")
            referer = headers.get("referer")
            if origin is not None:
                if not _is_allowed_origin(origin):
                    await _send_json_error(send, 403, "Forbidden Origin header")
                    return
            elif referer is not None:
                if not _is_allowed_origin(referer):
                    await _send_json_error(send, 403, "Forbidden Referer header")
                    return

            if path.startswith("/api") and headers.get("x-ai-manager") != "1":
                await _send_json_error(send, 403, "Missing or invalid X-AI-Manager header")
                return

        app_receive = receive
        if method in _BODY_METHODS:
            raw_cl = headers.get("content-length")
            if raw_cl is not None:
                try:
                    cl_val = int(raw_cl)
                except ValueError:
                    await _send_json_error(send, 400, "Invalid Content-Length header")
                    return
                if cl_val > _MAX_BODY_BYTES:
                    await _send_json_error(send, 413, "Request body too large")
                    return

            chunks: list[bytes] = []
            total = 0
            more_body = True
            disconnected = False
            while more_body:
                message = await receive()
                msg_type = message.get("type")
                if msg_type == "http.disconnect":
                    disconnected = True
                    break
                chunk = message.get("body", b"")
                total += len(chunk)
                if total > _MAX_BODY_BYTES:
                    await _send_json_error(send, 413, "Request body too large")
                    return
                chunks.append(chunk)
                more_body = bool(message.get("more_body", False))

            full_body = b"".join(chunks)
            if len(full_body) > 0:
                ctype = headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if ctype != "application/json":
                    await _send_json_error(send, 415, "Content-Type must be application/json")
                    return

            sent_cached = False

            async def _buffered_receive() -> dict[str, Any]:
                nonlocal sent_cached
                if not sent_cached:
                    sent_cached = True
                    if disconnected and not full_body:
                        return {"type": "http.disconnect"}
                    return {
                        "type": "http.request",
                        "body": full_body,
                        "more_body": False,
                    }
                return await receive()

            app_receive = _buffered_receive

        async def _send_with_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                resp_headers = list(message.get("headers", []))
                existing = {k.lower() for k, _ in resp_headers}
                for key, val in _SECURITY_HEADERS:
                    if key not in existing:
                        resp_headers.append((key, val))
                if path.startswith("/static/") and b"cache-control" not in existing:
                    resp_headers.append((b"cache-control", b"no-cache"))
                message = {**message, "headers": resp_headers}
            await send(message)

        await self.asgi_app(scope, app_receive, _send_with_headers)


app.add_middleware(SecurityMiddleware)
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.exception_handler(Exception)
async def _unhandled_exception_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    entry = diagnostics.record_error(
        kind="server",
        method=request.method,
        path=request.url.path,
        exc_type=type(exc).__name__,
        message=str(exc),
        traceback_text=traceback.format_exc(),
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": f"Internal error ({entry['id']})"},
    )



app.include_router(system.router)
app.include_router(agents.router)
app.include_router(runs.router)
app.include_router(execution.router)

__all__ = [
    "ExecuteRequest",
    "app",
    "is_desktop_mode",
    "last_heartbeat",
    "reset_heartbeat",
    "set_desktop_mode",
]
