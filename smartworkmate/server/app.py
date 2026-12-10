from __future__ import annotations

import asyncio
import json
import time
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from smartworkmate.backends import BackendRegistry
from smartworkmate.verification.models import (
    ProofResponse, RequestModel, TaskCreate, TaskDetail, TaskPatch, TaskSummary,
)
from smartworkmate.verification.service import TaskService
from smartworkmate.verification.spec import digest, lint_asl
from smartworkmate.verification.store import TaskConflict, TaskNotFound

from .studio import DraftRequest, DraftResponse, LintRequest, LintResponse, draft_from_goal

VERSION = version("asl-translator")
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class ProjectRequest(RequestModel):
    repo_root: str


class FreezeRequest(RequestModel):
    freeze: bool


class TaskList(BaseModel):
    tasks: list[TaskSummary]


def create_app(
    repo_root: Path | str = ".", *, registry: BackendRegistry | None = None,
    static_dir: Path | None = None,
) -> FastAPI:
    app = FastAPI(title="SmartWorkmate", version=VERSION)
    app.state.tasks = TaskService(repo_root, registry)

    def current() -> TaskService:
        return app.state.tasks

    @app.middleware("http")
    async def local_browser_only(request: Request, call_next):
        host = request.headers.get("host", "")
        try:
            host_name = urlsplit(f"//{host}").hostname
        except ValueError:
            host_name = None
        if host_name not in LOOPBACK_HOSTS:
            return JSONResponse({"detail": "SmartWorkmate accepts loopback requests only"}, status_code=400)
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{host}":
            return JSONResponse({"detail": "Use the local SmartWorkmate origin"}, status_code=403)
        if request.method not in {"GET", "HEAD", "OPTIONS"} and (
            request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
        ):
            return JSONResponse({"detail": "Use the local SmartWorkmate origin"}, status_code=403)
        return await call_next(request)

    @app.exception_handler(TaskNotFound)
    async def missing_task(_request: Request, exc: TaskNotFound):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(TaskConflict)
    async def conflicting_task(_request: Request, exc: TaskConflict):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(ValueError)
    async def invalid_input(_request: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.get("/api/health")
    def health():
        service = current()
        return {
            "status": "ok", "version": VERSION, "repo_root": str(service.repo_root),
            "head_sha": service.worktrees.head(service.repo_root),
        }

    @app.get("/api/doctor")
    def doctor():
        service = current()
        return service.registry.doctor(service.repo_root)

    @app.get("/api/project")
    def get_project():
        return current().project()

    @app.post("/api/project")
    def select_project(request: ProjectRequest):
        try:
            service = TaskService(request.repo_root, current().registry)
        except OSError as exc:
            raise ValueError(f"Cannot open repository: {exc}") from exc
        project = service.project()
        app.state.tasks = service
        return project

    @app.get("/api/tasks", response_model=TaskList)
    def list_tasks():
        return {"tasks": current().list()}

    @app.post("/api/tasks", response_model=TaskDetail, status_code=201)
    def create_task(request: TaskCreate):
        return current().create(request)

    @app.post("/api/asl/lint", response_model=LintResponse)
    def lint(request: LintRequest):
        return lint_asl(request.title or "", request.asl_spec, request.suite_checks or [])

    @app.post("/api/tasks/draft-from-goal", response_model=DraftResponse)
    def draft(request: DraftRequest):
        return draft_from_goal(request, current())

    @app.get("/api/tasks/{task_id}", response_model=TaskDetail)
    def get_task(task_id: str):
        return current().get(task_id)

    @app.patch("/api/tasks/{task_id}", response_model=TaskDetail)
    def patch_task(task_id: str, request: TaskPatch):
        return current().patch(task_id, request)

    @app.post("/api/tasks/{task_id}/freeze", response_model=TaskDetail)
    def freeze_task(task_id: str, request: FreezeRequest):
        return current().freeze(task_id, freeze=request.freeze)

    @app.post("/api/tasks/{task_id}/run", response_model=TaskDetail)
    def run_task(task_id: str):
        return current().run(task_id)

    @app.post("/api/tasks/{task_id}/verify", response_model=TaskDetail)
    def verify_task(task_id: str):
        return current().run(task_id, only_verify=True)

    @app.get("/api/tasks/{task_id}/proof", response_model=ProofResponse)
    def task_proof(task_id: str):
        return current().proof(task_id)

    @app.post("/api/demo/fail-rework-pass", response_model=TaskDetail)
    def demo():
        return current().demo()

    @app.get("/api/worktrees")
    def list_worktrees():
        return {"worktrees": current().list_worktrees()}

    @app.delete("/api/worktrees/{task_id}")
    @app.post("/api/worktrees/{task_id}/cleanup")
    def clean_worktree(task_id: str):
        return current().cleanup(task_id)

    @app.get(
        "/api/events", response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}}},
    )
    async def events(
        request: Request, last_event_id: str | None = Header(default=None),
    ):
        service = current()
        key = digest(str(service.store.root))[:12]
        latest = await run_in_threadpool(service.store.latest_event)
        prefix, _, sequence = (last_event_id or "").partition(":")
        after = min(int(sequence), latest) if (
            prefix == key and sequence.isascii() and sequence.isdigit() and len(sequence) <= 19
        ) else latest

        async def stream():
            nonlocal after
            yield ": connected\n\n"
            heartbeat = time.monotonic()
            while current().store.root == service.store.root and not await request.is_disconnected():
                rows = await run_in_threadpool(service.store.events_after, after)
                for after, payload in rows:
                    identifier = f"{key}:{after}"
                    payload["id"] = identifier
                    yield f"id: {identifier}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                if time.monotonic() - heartbeat >= 10:
                    yield ": heartbeat\n\n"
                    heartbeat = time.monotonic()
                if not rows:
                    await asyncio.sleep(0.2)

        return StreamingResponse(
            stream(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.api_route("/api/{unmatched:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def unknown_api(unmatched: str):
        return JSONResponse({"detail": "API route not found"}, status_code=404)

    directory = static_dir if static_dir is not None else Path(__file__).resolve().parents[1] / "web_dist"
    if (directory / "index.html").is_file():
        app.mount("/", StaticFiles(directory=directory, html=True), name="web")
    else:
        @app.get("/", response_class=HTMLResponse, include_in_schema=False)
        def missing_frontend():
            return (
                "<!doctype html><html lang='en'><meta charset='utf-8'>"
                "<title>SmartWorkmate</title><h1>SmartWorkmate</h1>"
                "<p>The local API is running. Install the packaged web assets to open the console.</p>"
                "<p><a href='/docs'>API documentation</a></p></html>"
            )

    return app
