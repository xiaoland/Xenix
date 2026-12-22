"""HTTP transport for one local Xenix workspace."""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from .application_lifetime import ApplicationLifetime
from .application_services import Workspace
from .config import AppPaths, default_app_home, ensure_app_dirs, get_app_paths
from .exceptions import InvalidStateTransitionError, NotFoundError, ValidationError
from .observability import LLM_USAGE_JOURNAL_FILE_NAME, LocalLLMUsageObservability
from .runtime_composition import build_runtime_services
from .runtime_profile import workspace_mutex_name
from .services.agent.contracts import SubmitUserTurnInput
from .services.dataset_contracts import (
    RegisterDatasetInput,
    RegisteredDatasetAttachmentItem,
)
from .services.job_service import JobItem
from .services.llm.conversation_models import ConversationSnapshot
from .services.storage.bootstrap import StorageBootstrapService
from .services.storage.models import (
    ConversationThreadRow,
    DatasetSourceFormat,
    ProjectRow,
)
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
    """用上传结果中的 dataset_id 引用工作表。同一会话重试原请求时复用 submission_id。"""

    text: str = Field(default="", max_length=100_000)
    dataset_ids: list[int] = Field(default_factory=list, max_length=32)
    submission_id: str = Field(min_length=1, max_length=128)


def _workspace(request: Request) -> Workspace:
    workspace: Workspace = request.app.state.workspace
    return workspace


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


@dataclass(frozen=True)
class DatasetListing:
    """数据目录只公开登记信息，文件路径留在工作区内。"""

    id: int
    project_id: int
    name: str
    source_format: DatasetSourceFormat
    sheet_name: str | None
    created_at: datetime


@dataclass(frozen=True)
class DatasetUpload:
    """按工作簿原顺序返回每张非空表。每项的 dataset_id 可独立用于 TurnInput.dataset_ids。"""

    datasets: list[RegisteredDatasetAttachmentItem]


def create_app(*, paths: AppPaths, token: str) -> FastAPI:
    """每个应用独占一个工作区。/healthz 公开，/v1 要求 Bearer 令牌并同步返回领域结果。"""
    if len(token.encode("utf-8")) < 24:
        raise ValueError("XENIX_HEADLESS_TOKEN must contain at least 24 bytes.")
    token_bytes = token.encode("utf-8")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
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
            app.state.workspace = runtime.workspace
            runtime.start()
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

    def domain_error(status: int) -> Callable[[Request, Exception], Awaitable[JSONResponse]]:
        async def handler(_request: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=status)

        return handler

    app.add_exception_handler(NotFoundError, domain_error(404))
    app.add_exception_handler(ValidationError, domain_error(422))
    app.add_exception_handler(InvalidStateTransitionError, domain_error(409))

    _register_dataset_routes(api, paths)
    _register_conversation_routes(api)
    _register_output_routes(api)
    app.include_router(api)
    return app


def _register_dataset_routes(api: APIRouter, paths: AppPaths) -> None:
    @api.get("/projects")
    def list_projects(workspace: CurrentWorkspace) -> list[ProjectRow]:
        return workspace.projects.list_projects()

    @api.post("/projects", status_code=201)
    def create_project(body: ProjectInput, workspace: CurrentWorkspace) -> ProjectRow:
        return workspace.projects.create_project(body.name)

    @api.get("/datasets")
    def list_datasets(
        workspace: CurrentWorkspace,
        project_id: Annotated[int | None, Query(gt=0)] = None,
    ) -> list[DatasetListing]:
        return [
            DatasetListing(
                id=row.id,
                project_id=row.project_id,
                name=row.name,
                source_format=row.source_format,
                sheet_name=row.sheet_name,
                created_at=row.created_at,
            )
            for row in workspace.datasets.list_datasets(project_id)
        ]

    @api.post(
        "/datasets",
        status_code=201,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/octet-stream": {"schema": {"type": "string", "format": "binary"}},
                },
            }
        },
    )
    async def upload_dataset(
        request: Request,
        workspace: CurrentWorkspace,
        filename: Annotated[str, Query(min_length=1, max_length=200)],
        project_id: Annotated[int | None, Query(gt=0)] = None,
    ) -> DatasetUpload:
        """请求体直接发送 CSV、Parquet 或 Excel 文件字节，通过 filename 指定文件名。"""
        if any(char in filename for char in "/\\:\x00") or Path(filename).suffix.lower() not in {
            ".csv",
            ".parquet",
            ".xlsx",
            ".xls",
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
                workspace.datasets.register_dataset_attachment,
                RegisterDatasetInput(source_path=str(destination), project_id=project_id),
            )
        return DatasetUpload(datasets=result.datasets)


def _register_conversation_routes(api: APIRouter) -> None:
    @api.get("/conversations")
    def list_conversations(workspace: CurrentWorkspace) -> list[ConversationThreadRow]:
        return workspace.conversations.list_threads()

    @api.post("/conversations", status_code=201)
    def create_conversation(body: ConversationInput, workspace: CurrentWorkspace) -> ConversationSnapshot:
        return workspace.conversations.create_thread(title=body.title, project_id=body.project_id)

    @api.get("/conversations/{thread_id}")
    def get_conversation(thread_id: PositiveID, workspace: CurrentWorkspace) -> ConversationSnapshot:
        return workspace.conversations.get_thread_snapshot(thread_id)

    @api.post("/conversations/{thread_id}/turns")
    def submit_turn(thread_id: PositiveID, body: TurnInput, workspace: CurrentWorkspace) -> ConversationSnapshot:
        """等待本轮结束，返回含工具记录的完整会话快照。已追加的提交重试只读取当前历史。"""
        attachments = [workspace.datasets.dataset_attachment(dataset_id) for dataset_id in body.dataset_ids]
        return workspace.conversations.submit_user_turn(
            SubmitUserTurnInput(
                thread_id=thread_id,
                text=body.text,
                dataset_attachments=attachments,
                client_submission_id=body.submission_id,
            )
        )


def _register_output_routes(api: APIRouter) -> None:
    @api.get("/jobs")
    def list_jobs(workspace: CurrentWorkspace, limit: Annotated[int, Query(ge=1, le=200)] = 100) -> list[JobItem]:
        return workspace.jobs.list_jobs(limit=limit)

    @api.get(
        "/artifacts/{artifact_id}/content",
        response_class=FileResponse,
        responses={200: {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}},
    )
    def download_artifact(artifact_id: PositiveID, workspace: CurrentWorkspace) -> FileResponse:
        """使用 artifact_id 下载已发布的原文件，响应采用登记的媒体类型。"""
        artifact = workspace.artifacts.resolve_uri(f"artifact://{artifact_id}")
        if not artifact.exists or not artifact.ready_to_open:
            raise HTTPException(404, "Artifact content is unavailable.")
        path = Path(artifact.absolute_path)
        return FileResponse(path, filename=path.name, media_type=artifact.mime_type or "application/octet-stream")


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
