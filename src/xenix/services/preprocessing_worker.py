from __future__ import annotations

import json
import shutil
import traceback
from multiprocessing import get_context
from pathlib import Path
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from ..config import AppPaths
from ..exceptions import ValidationError
from .dataset_contracts import PublishDatasetInput, PublishedDataset


if TYPE_CHECKING:
    from .cleaning.contracts import CleanDatasetInput, CleanDatasetResult
    from .data_transform import DataTransformInput, DataTransformResult

type Operation = Literal["data.clean", "data.transform", "data.register_generated_dataset"]


class PreprocessingWorkerRunner(ABC):
    """Typed preprocessing commands. Only this adapter and its child exchange serialized payloads."""

    def clean(self, request: CleanDatasetInput, paths: AppPaths) -> CleanDatasetResult:
        from .cleaning.contracts import CleanDatasetResult

        result = self._exchange("data.clean", request.model_dump(mode="json"), paths)
        return CleanDatasetResult.model_validate(result)

    def transform(self, request: DataTransformInput, paths: AppPaths) -> DataTransformResult:
        from .data_transform import DataTransformResult

        result = self._exchange("data.transform", request.model_dump(mode="json"), paths)
        return DataTransformResult.model_validate(result)

    def publish(self, request: PublishDatasetInput, paths: AppPaths) -> PublishedDataset:
        result = self._exchange("data.register_generated_dataset", request.model_dump(mode="json"), paths)
        return PublishedDataset.model_validate(result)

    @abstractmethod
    def _exchange(self, operation: Operation, payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]: ...


class LocalPreprocessingWorkerRunner(PreprocessingWorkerRunner):
    def _exchange(self, operation: Operation, payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
        task_dir = paths.temp / "preprocessing-worker" / uuid4().hex
        task_dir.mkdir(parents=True, exist_ok=True)
        request_path = task_dir / "request.json"
        result_path = task_dir / "result.json"
        request_path.write_text(
            json.dumps(
                {
                    "operation": operation,
                    "payload": payload,
                    "paths": _app_paths_payload(paths),
                },
                ensure_ascii=False,
                default=str,
            ),
            encoding="utf-8",
        )

        # spawn (not fork) so this path is identical on Windows and inside frozen
        # PyInstaller builds; the child re-imports this module and must reach
        # run_preprocessing_worker_task as a module-level entrypoint.
        context = get_context("spawn")
        process = context.Process(target=run_preprocessing_worker_task, args=(str(task_dir),))
        process.start()
        while process.is_alive():
            process.join(timeout=0.1)

        try:
            if not result_path.exists():
                raise RuntimeError(f"Preprocessing worker exited without a result file. Exit code: {process.exitcode}.")
            result = json.loads(result_path.read_text(encoding="utf-8"))
            if result.get("ok") is True:
                worker_result = result.get("result")
                return worker_result if isinstance(worker_result, dict) else {}
            raise _worker_exception(result)
        finally:
            shutil.rmtree(task_dir, ignore_errors=True)


class InlinePreprocessingWorkerRunner(PreprocessingWorkerRunner):
    def _exchange(self, operation: Operation, payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
        return _execute(operation, payload, paths)


def run_preprocessing_worker_task(task_dir: str) -> None:
    task_path = Path(task_dir)
    result_path = task_path / "result.json"
    try:
        request = json.loads((task_path / "request.json").read_text(encoding="utf-8"))
        paths = _app_paths_from_payload(request["paths"])
        result = _execute(
            str(request["operation"]),
            dict(request.get("payload") or {}),
            paths,
        )
        result_path.write_text(
            json.dumps({"ok": True, "result": result}, ensure_ascii=False),
            encoding="utf-8",
        )
    except BaseException as exc:  # pragma: no cover - subprocess safety net
        result_path.write_text(
            json.dumps(
                {
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                    "error_code": getattr(exc, "error_code", None),
                    "error_details": getattr(exc, "error_details", {}),
                    "repair_hints": getattr(exc, "repair_hints", []),
                    "retryable": getattr(exc, "retryable", None),
                    "traceback": traceback.format_exc(),
                },
                ensure_ascii=False,
                default=str,
            ),
            encoding="utf-8",
        )


def _execute(
    operation: str,
    payload: dict[str, Any],
    paths: AppPaths,
) -> dict[str, Any]:
    if operation == "data.transform":
        from .data_transform import DataQueryTransformService, DataTransformInput

        input_data = DataTransformInput.model_validate(payload)
        result = DataQueryTransformService(
            paths, worker_runner=InlinePreprocessingWorkerRunner()
        )._transform_in_process(input_data)
        return result.model_dump(mode="json")

    if operation == "data.clean":
        from .cleaning.contracts import CleanDatasetInput
        from .cleaning.engine import clean_dataset

        return clean_dataset(CleanDatasetInput.model_validate(payload), paths).model_dump(mode="json")

    if operation == "data.register_generated_dataset":
        from .dataset_publication import publish_dataset

        return publish_dataset(PublishDatasetInput.model_validate(payload), paths).model_dump(mode="json")

    raise ValidationError(f"Unsupported preprocessing worker operation: {operation}.")


def _app_paths_payload(paths: AppPaths) -> dict[str, str]:
    return {
        "home": str(paths.home),
        "config": str(paths.config),
        "logs": str(paths.logs),
        "cache": str(paths.cache),
        "state": str(paths.state),
        "temp": str(paths.temp),
        "artifacts": str(paths.artifacts),
        "resources": str(paths.resources),
    }


def _app_paths_from_payload(payload: dict[str, str]) -> AppPaths:
    return AppPaths(
        home=Path(payload["home"]),
        config=Path(payload["config"]),
        logs=Path(payload["logs"]),
        cache=Path(payload["cache"]),
        state=Path(payload["state"]),
        temp=Path(payload["temp"]),
        artifacts=Path(payload["artifacts"]),
        resources=Path(payload["resources"]),
    )


def _worker_exception(result: dict[str, Any]) -> Exception:
    message = str(result.get("message") or "Preprocessing worker failed.")
    if result.get("error_type") == "ValidationError":
        return ValidationError(
            message,
            error_code=result.get("error_code") if isinstance(result.get("error_code"), str) else None,
            error_details=result.get("error_details") if isinstance(result.get("error_details"), dict) else None,
            repair_hints=result.get("repair_hints") if isinstance(result.get("repair_hints"), list) else None,
            retryable=result.get("retryable") if isinstance(result.get("retryable"), bool) else None,
        )
    details = result.get("traceback")
    error = RuntimeError(message)
    if isinstance(details, str) and details.strip():
        # Preserve the child stack in diagnostics without repeating it in ToolResult text.
        error.add_note(details)
    return error
