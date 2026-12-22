from __future__ import annotations

import json
import mmap
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from ....exceptions import ValidationError
from ..contracts import (
    ApplyTaskRequest,
    ApplyTaskResult,
    EvaluateTaskRequest,
    EvaluateTaskResult,
    FitTaskRequest,
    FitTaskResult,
    HyperparameterTuningTaskRequest,
    HyperparameterTuningTaskResult,
    TaskLogEntry,
)

type WorkerRequest = FitTaskRequest | HyperparameterTuningTaskRequest | EvaluateTaskRequest | ApplyTaskRequest
type WorkerResult = FitTaskResult | HyperparameterTuningTaskResult | EvaluateTaskResult | ApplyTaskResult

REQUEST_FILE = "request.json"
RESULT_FILE = "result.json"
LOG_FILE = "logs.jsonl"
REQUEST_PATH_KEYS = frozenset({"dataset_source_path", "trained_model_artifact_path", "holdout_artifact_path", "absolute_path"})
OPTIONAL_HOLDOUT = "input/holdout.pkl"
OUTPUT_DIRECTORIES = ("output", "models")


def _read_payload[Payload: BaseModel](model: type[Payload], path: Path) -> Payload:
    return model.model_validate_json(path.read_bytes())


@dataclass(frozen=True)
class WorkerOperation[Request: WorkerRequest, Result: WorkerResult]:
    """本机 spawn 和 SSH 共享的文件协议。wire_name 是已部署远端接受的稳定命令名。

    每次从 request.json 读取请求。SSH 只上传 REQUEST_PATH_KEYS 指向的本地文件。
    成功必须带回 result.json，另回收 output/、models/、可选留出集及日志。退出码不代表已发布。
    """

    wire_name: str
    label: str
    request_type: type[Request]
    result_type: type[Result]
    execute: Callable[[Request, Path], Result]

    def __call__(self, task_dir_str: str) -> None:
        task_dir = Path(task_dir_str)
        request = _read_payload(self.request_type, task_dir / REQUEST_FILE)
        logger = TaskFileLogger(task_dir)
        logger.info(f"Starting {self.label} for model '{request.model_key}'.")
        try:
            result = self.execute(request, task_dir)
            write_result(task_dir, result.model_dump(mode="json"))
            logger.info(f"{self.label.capitalize()} completed successfully.")
        except Exception as exc:
            logger.error(f"{self.label.capitalize()} failed: {exc}")
            failure: dict[str, object] = {
                "task_id": request.task_id, "error_summary": str(exc), "traceback": traceback.format_exc(),
            }
            if isinstance(request, ApplyTaskRequest):
                failure.update(trained_model_id=request.apply_model.trained_model_id, model_key=request.model_key)
            else:
                failure.update(
                    evaluation_kind=request.evaluation_kind.value,
                    evaluation_policy=request.evaluation_policy.model_dump(mode="json"),
                )
            write_result(task_dir, failure)
            raise

    def read_result(self, path: Path, *, task_id: int) -> Result:
        """本地按操作类型解码，拒绝其他任务或携带失败摘要的结果。产物存在性由 MLResultPreparer 检查。"""
        result = _read_payload(self.result_type, path)
        if result.task_id != task_id:
            raise ValidationError(f"Expected ML task '{task_id}', received result for '{result.task_id}'.")
        if result.error_summary:
            raise ValidationError(result.error_summary)
        return result


def run_fit_task(request: FitTaskRequest, task_dir: Path) -> FitTaskResult:
    from ..registry import get_model_service

    return get_model_service(request.model_key).fit(request, task_dir)


def run_hyperparameter_tuning_task(
    request: HyperparameterTuningTaskRequest, task_dir: Path,
) -> HyperparameterTuningTaskResult:
    from ..registry import get_model_service

    return get_model_service(request.model_key).tune(request, task_dir)


def _needs_legacy_arrow(path: Path) -> bool:
    # Protocol 5 stores the ArrowStringArray class name followed by MEMOIZE
    # and STACK_GLOBAL. Matching just "pyarrow.lib" also hits ordinary text.
    if not path.is_file() or not path.stat().st_size:
        return False
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        return data.find(b"ArrowStringArray\x94\x93") >= 0 and data.find(b"pyarrow.lib") >= 0


def run_evaluate_task(request: EvaluateTaskRequest, task_dir: Path) -> EvaluateTaskResult:
    # The registry loads pandas. Legacy Arrow-backed samples need the component first.
    if getattr(sys, "frozen", False) and _needs_legacy_arrow(Path(request.evaluate_model.holdout_artifact_path)):
        from ...vector_runtime import mount_vector_runtime

        mount_vector_runtime()

    from ..registry import get_model_service

    return get_model_service(request.model_key).evaluate(request, task_dir)


def run_apply_task(request: ApplyTaskRequest, task_dir: Path) -> ApplyTaskResult:
    from ..registry import get_model_service

    return get_model_service(request.model_key).apply(request, task_dir)


FIT = WorkerOperation("run_fit_task", "fit", FitTaskRequest, FitTaskResult, run_fit_task)
TUNE = WorkerOperation(
    "run_hyperparameter_tuning_task", "tuning",
    HyperparameterTuningTaskRequest, HyperparameterTuningTaskResult, run_hyperparameter_tuning_task,
)
EVALUATE = WorkerOperation("run_evaluate_task", "evaluation", EvaluateTaskRequest, EvaluateTaskResult, run_evaluate_task)
APPLY = WorkerOperation("run_apply_task", "apply", ApplyTaskRequest, ApplyTaskResult, run_apply_task)
type Operation = (
    WorkerOperation[FitTaskRequest, FitTaskResult]
    | WorkerOperation[HyperparameterTuningTaskRequest, HyperparameterTuningTaskResult]
    | WorkerOperation[EvaluateTaskRequest, EvaluateTaskResult]
    | WorkerOperation[ApplyTaskRequest, ApplyTaskResult]
)
OPERATIONS: tuple[Operation, ...] = (FIT, TUNE, EVALUATE, APPLY)
BY_TASK_TYPE = {op.request_type.task_type: op for op in OPERATIONS}
BY_WIRE_NAME = {op.wire_name: op for op in OPERATIONS}


def write_result(task_dir: Path, payload: dict[str, object]) -> None:
    (task_dir / RESULT_FILE).write_text(
        json.dumps(payload, indent=2, ensure_ascii=True),
        encoding="utf-8",
    )


class TaskFileLogger:
    def __init__(self, task_dir: Path) -> None:
        self._path = task_dir / LOG_FILE
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def info(self, message: str) -> None:
        self._write("INFO", message)

    def error(self, message: str) -> None:
        self._write("ERROR", message)

    def _write(self, level: str, message: str) -> None:
        entry = TaskLogEntry(level=level, message=message)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(entry.model_dump_json())
            handle.write("\n")
