"""HTTP transport for one local Xenix workspace."""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path as PathParam, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
import uvicorn

from .application_lifetime import ApplicationLifetime
from .config import AppPaths, default_app_home, ensure_app_dirs, get_app_paths
from .exceptions import InvalidStateTransitionError, NotFoundError, ValidationError
from .observability import LLM_USAGE_JOURNAL_FILE_NAME, LocalLLMUsageObservability
from .runtime_composition import RuntimeServices, build_runtime_services
from .runtime_profile import workspace_mutex_name
from .services.agent.harness_service import DatasetAttachmentInput, SubmitUserTurnInput
from .services.dataset_service import RegisterDatasetInput
from .services.project_workspace import ProjectWorkspaceService
from .services.storage.bootstrap import StorageBootstrapService
from .services.storage.models import DatasetRow
from .single_instance import SingleInstanceGuard


MAX_DATASET_BYTES = 64 * 1024 * 1024
PositiveID = Annotated[int, PathParam(gt=0)]
BearerCredentials = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


class ProjectInput(BaseModel):
    name: str = Field(min_length=1, max_length=128)


class ConversationInput(BaseModel):
    title: str | None = Field(default=None, max_length=256)
    project_id: int | None = Field(default=None, gt=0)


class TurnInput(BaseModel):
    text: str = Field(default="", max_length=100_000)
    dataset_ids: list[int] = Field(default_factory=list, max_length=32)
    submission_id: str = Field(min_length=1, max_length=128)


@dataclass(frozen=True)
class Workspace:
    runtime: RuntimeServices
    projects: ProjectWorkspaceService

    @property
    def agent(self):
        return self.runtime.application.agent


def _workspace(request: Request) -> Workspace:
    return request.app.state.workspace


CurrentWorkspace = Annotated[Workspace, Depends(_workspace)]


def _lock_workspace(paths: AppPaths, lifetime: ApplicationLifetime) -> None:
    if sys.platform == "win32":
        # The same home-scoped mutex is used when opening a desktop workspace.
        guard = SingleInstanceGuard(workspace_mutex_name(paths.home))
        lifetime.add_cleanup("workspace lock", guard.close)
        return

    import fcntl

    lock = (paths.state / "headless.lock").open("a+b")
    lifetime.add_cleanup("workspace lock", lock.close)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _dataset(row: DatasetRow) -> dict[str, Any]:
    return row.model_dump(include={"id", "project_id", "name", "source_format", "sheet_name", "created_at"})


def create_app(*, paths: AppPaths, token: str) -> FastAPI:
    if len(token.encode("utf-8")) < 24:
        raise ValueError("XENIX_HEADLESS_TOKEN must contain at least 24 bytes.")
    token_bytes = token.encode("utf-8")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        lifetime = ApplicationLifetime()
        try:
            ensure_app_dirs(paths)
            _lock_workspace(paths, lifetime)
            storage = StorageBootstrapService().initialize(paths)
            lifetime.add_cleanup("database", storage.engine.dispose)
            runtime = build_runtime_services(
                paths=paths,
                context=storage,
                lifetime=lifetime,
                usage_observability=LocalLLMUsageObservability(paths.logs / LLM_USAGE_JOURNAL_FILE_NAME),
            )
            runtime.application.agent.scheduler.start()
            app.state.workspace = Workspace(runtime, ProjectWorkspaceService(storage.session_factory))
            yield
        finally:
            lifetime.close()

    app = FastAPI(title="Xenix Headless", version="1.0.0", lifespan=lifespan)
    def authorize(credentials: BearerCredentials) -> None:
        if credentials is None or not secrets.compare_digest(credentials.credentials.encode("utf-8"), token_bytes):
            raise HTTPException(401, "Valid bearer token required.", headers={"WWW-Authenticate": "Bearer"})

    api = APIRouter(prefix="/v1", dependencies=[Depends(authorize)])

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    def domain_error(status: int):
        async def handler(_request: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=status)
        return handler

    app.add_exception_handler(NotFoundError, domain_error(404))
    app.add_exception_handler(ValidationError, domain_error(422))
    app.add_exception_handler(InvalidStateTransitionError, domain_error(409))

    @api.get("/projects")
    def list_projects(workspace: CurrentWorkspace):
        return workspace.projects.list_projects()

    @api.post("/projects", status_code=201)
    def create_project(body: ProjectInput, workspace: CurrentWorkspace):
        return workspace.projects.create_project(body.name)

    @api.get("/datasets")
    def list_datasets(workspace: CurrentWorkspace, project_id: Annotated[int | None, Query(gt=0)] = None):
        return [_dataset(row) for row in workspace.agent.datasets.list_datasets(project_id)]

    @api.post("/datasets", status_code=201)
    async def upload_dataset(
        request: Request,
        workspace: CurrentWorkspace,
        filename: Annotated[str, Query(min_length=1, max_length=200)],
        project_id: Annotated[int | None, Query(gt=0)] = None,
    ):
        if any(char in filename for char in "/\\:\x00") or Path(filename).suffix.lower() not in {
            ".csv", ".parquet", ".xlsx", ".xls",
        }:
            raise HTTPException(422, "Specify a CSV, Parquet or Excel filename.")
        with TemporaryDirectory(dir=paths.temp) as temporary:
            destination = Path(temporary) / filename
            size = 0
            with destination.open("wb") as upload:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_DATASET_BYTES:
                        raise HTTPException(413, "Dataset must be at most 64 MiB.")
                    upload.write(chunk)
            result = await run_in_threadpool(
                workspace.agent.datasets.register_dataset_attachment,
                RegisterDatasetInput(source_path=str(destination), project_id=project_id),
            )
        return {"datasets": result.datasets}

    @api.get("/conversations")
    def list_conversations(workspace: CurrentWorkspace):
        return workspace.agent.harness.list_threads()

    @api.post("/conversations", status_code=201)
    def create_conversation(body: ConversationInput, workspace: CurrentWorkspace):
        return workspace.agent.harness.create_thread(title=body.title, project_id=body.project_id)

    @api.get("/conversations/{thread_id}")
    def get_conversation(thread_id: PositiveID, workspace: CurrentWorkspace):
        return workspace.agent.harness.get_thread_snapshot(thread_id)

    @api.post("/conversations/{thread_id}/turns")
    def submit_turn(thread_id: PositiveID, body: TurnInput, workspace: CurrentWorkspace):
        attachments = []
        for dataset_id in body.dataset_ids:
            dataset = workspace.agent.datasets.get_dataset(dataset_id)
            rows, columns = workspace.agent.datasets.registered_dataset_shape(dataset_id)
            attachments.append(DatasetAttachmentInput(
                dataset_id=dataset_id, name=dataset.name, row_count=rows, column_count=columns,
            ))
        return workspace.agent.harness.submit_user_turn(SubmitUserTurnInput(
            thread_id=thread_id, text=body.text, dataset_attachments=attachments,
            client_submission_id=body.submission_id,
        ))

    @api.get("/jobs")
    def list_jobs(workspace: CurrentWorkspace, limit: Annotated[int, Query(ge=1, le=200)] = 100):
        return workspace.runtime.jobs.list_jobs(limit=limit)

    @api.get("/artifacts/{artifact_id}/content")
    def download_artifact(artifact_id: PositiveID, workspace: CurrentWorkspace):
        artifact = workspace.agent.artifacts.resolve_uri(f"artifact://{artifact_id}")
        if not artifact.exists or not artifact.ready_to_open:
            raise HTTPException(404, "Artifact content is unavailable.")
        path = Path(artifact.absolute_path)
        return FileResponse(path, filename=path.name, media_type=artifact.mime_type or "application/octet-stream")

    app.include_router(api)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Xenix Headless HTTP service.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    home = default_app_home("XenixHeadless").resolve()
    os.environ["XENIX_APP_HOME"] = str(home)
    token = os.environ.get("XENIX_HEADLESS_TOKEN", "")
    uvicorn.run(create_app(paths=get_app_paths(home=home), token=token), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
